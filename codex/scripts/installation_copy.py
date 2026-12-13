"""Validate recovery records and the two inode arrangements after a managed copy interruption."""

import re
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple


class Locations(NamedTuple):
    state: Path
    runtime: Path
    rollback: bool


class Copy(NamedTuple):
    target: Path
    displaced: Path
    original: list | None
    replacement: list | None
    before: dict
    expected: dict

    def conflict(self):
        return ValueError(f'Managed copy conflict preserved in {self.displaced.parent}')


def journal_target(record, before, expected, completed_name):
    fields = {'name', 'staging', 'before_identity', 'staged_identity'}
    if (not isinstance(record, dict) or set(record) not in (fields, fields | {'config_slot'})
            or type(record['name']) is not str or type(record['staging']) is not str):
        raise ValueError('Invalid managed copy journal')
    name = record['name']
    if (Path(name).name != name or name not in before or name not in expected
            or completed_name is not None and name != completed_name):
        raise ValueError('Invalid managed copy recovery target')
    return name


def staging_prefix(rollback, expected):
    if rollback and expected['kind'] == 'absent':
        return 'restore-created'
    allowed = {'file', 'directory', 'symlink'} if rollback else {'file', 'directory'}
    if expected['kind'] not in allowed or type(expected.get('mode')) is not int:
        raise ValueError('Invalid managed copy replacement')
    return 'restore' if rollback else 'copy'


def config_filename(locations, staging, record, before, expected):
    slot = record['config_slot']
    if (not locations.rollback or record['name'] != 'config.toml' or staging.parent != locations.runtime
            or not re.fullmatch(r'\.config\.toml\.recovery-[A-Za-z0-9_-]+', staging.name)
            or type(slot) is not str or not re.fullmatch(r'generation-[A-Za-z0-9_-]+\.toml', slot)
            or before['kind'] != 'file' or expected['kind'] != 'file'):
        raise ValueError('Invalid config rollback recovery slot')
    return slot


def displaced_filename(locations, staging, record, before, expected):
    prefix = staging_prefix(locations.rollback, expected)
    if 'config_slot' in record:
        return config_filename(locations, staging, record, before, expected)
    if (locations.rollback and record['name'] == 'hooks.json' and staging == locations.state / 'publisher-backups'
            and before['kind'] == 'file' and expected['kind'] in {'file', 'absent'}):
        return 'hooks-generation.json'
    if staging.parent != locations.state or not re.fullmatch(rf'\.{prefix}-[A-Za-z0-9_-]+', staging.name):
        raise ValueError('Invalid managed copy recovery path')
    return record['name']


def generation(identity, entry):
    required = entry['kind'] != 'absent'
    if required != (identity is not None) or (required and (
            not isinstance(identity, list) or len(identity) != 2
            or any(type(number) is not int or number < 0 for number in identity))):
        raise ValueError('Invalid managed copy generation')
    return identity


def read_copy(locations, record, before, expected, completed_name, retained_path, physical):
    name = journal_target(record, before, expected, completed_name)
    staging = Path(record['staging'])
    filename = displaced_filename(locations, staging, record, before[name], expected[name])
    original = generation(record['before_identity'], before[name])
    replacement = generation(record['staged_identity'], expected[name])
    physical(staging)
    displaced = staging / filename
    if retained_path is not None and str(displaced) != retained_path:
        raise ValueError(f'Config rollback journal differs from recorded path: {retained_path}')
    return Copy(locations.runtime / name, displaced, original, replacement, before[name], expected[name])


class Verification(NamedTuple):
    identity: Callable
    describe: Callable
    same: Callable

    def require_generation(self, path, expected, copy):
        if self.identity(path) != expected:
            raise copy.conflict()
        record = self.describe(path)
        if self.identity(path) != expected:
            raise copy.conflict()
        return record

    def parked(self, copy, completed_name, rollback, completed_rollback):
        if completed_name is None:
            raise ValueError('Displaced copy validation requires a completed journal')
        if rollback and not completed_rollback:
            if (self.identity(copy.target) != copy.replacement or not self.same(self.describe(copy.target), copy.expected)
                    or self.identity(copy.target) != copy.replacement):
                raise copy.conflict()
        parked = self.require_generation(copy.displaced, copy.original, copy)
        if self.same(parked, copy.before):
            return None
        metadata = {key: value for key, value in copy.before.items() if key not in {'sha256', 'size'}}
        if completed_rollback and completed_name == 'config.toml' and parked['kind'] == 'file' and self.same(parked, metadata):
            return copy.displaced
        raise copy.conflict()

    def snapshot(self, copy):
        observed = self.identity(copy.target), self.identity(copy.displaced)
        return observed, self.describe(copy.target), self.describe(copy.displaced)

    def exchange(self, copy, completed_name):
        observed, current, parked = self.snapshot(copy)
        awaiting = (observed == (copy.original, copy.replacement)
                    and current == copy.before and self.same(parked, copy.expected))
        exchanged = (observed == (copy.replacement, copy.original)
                     and self.same(current, copy.expected) and parked == copy.before)
        # An open writer can still change displaced content after the first read.
        if (not (exchanged or awaiting and completed_name is None)
                or self.snapshot(copy) != (observed, current, parked)):
            raise copy.conflict()
        return exchanged, (observed[0], current)


def validate_directory_pins(plan, directories):
    if 'directory_identities' in plan:
        pins = plan['directory_identities']
        managed = {name for name in directories if plan['before'].get(name, {}).get('kind') == 'directory'}
        if (type(pins) is not dict or set(pins) != managed
                or any(not isinstance(pin, list) or len(pin) != 2
                       or any(type(value) is not int or value < 0 for value in pin) for pin in pins.values())):
            raise ValueError('Invalid prepared directory identities')


def validate_inverse_copies(result, plan):
    if result['status'] == 'restoring' and 'inverse_copies' not in result:
        raise ValueError('Interrupted rollback lacks its copy inventory')
    if 'inverse_copies' in result:
        names = result['inverse_copies']
        if (result['status'] not in {'restoring', 'rolled_back'} or not isinstance(names, list)
                or any(type(name) is not str or name not in plan['before'] for name in names)
                or names != sorted(set(names))):
            raise ValueError('Invalid rollback copy inventory')


def validate_retained_path(raw, parent, directory_pattern, file_pattern):
    if not isinstance(raw, str):
        raise ValueError('Invalid retained generation path')
    path = Path(raw)
    if (not path.is_absolute() or '..' in path.parts or path.parent.parent != parent
            or not re.fullmatch(directory_pattern, path.parent.name)
            or not re.fullmatch(file_pattern, path.name)):
        raise ValueError('Invalid retained generation path')


def validate_retained_slots(result, state, plan):
    for field, parent, directory_pattern, file_pattern in (
        ('retained_generation_path', Path(plan['home']) / '.codex',
         r'\.config\.toml\.recovery-[A-Za-z0-9_-]+', r'generation-[A-Za-z0-9_-]+\.toml'),
        ('rollback_retained_generation_path', state, r'\.restore-[A-Za-z0-9_-]+', r'config\.toml'),
    ):
        if field not in result:
            continue
        raw = result[field]
        if (field == 'rollback_retained_generation_path' and isinstance(raw, str)
                and raw == result.get('retained_generation_path')):
            continue  # Already validated against the forward slot boundary above.
        validate_retained_path(raw, parent, directory_pattern, file_pattern)


def validate_staged_identity(result):
    staged = result.get('staged_config_identity')
    if 'staged_config_identity' in result and ('retained_generation_path' not in result
            or not isinstance(staged, list) or len(staged) != 2
            or any(type(value) is not int or value < 0 for value in staged)):
        raise ValueError('Invalid staged configuration identity')


def validate_result_fields(result):
    fields = {'status', 'after'}
    optional = {'retained_generation_path', 'rollback_retained_generation_path',
                'staged_config_identity', 'recovering_partial_copies', 'inverse_copies'}
    if (not isinstance(result, dict) or not fields <= set(result) or set(result) - fields - optional
            or not isinstance(result['after'], dict)
            or result['status'] not in {'prepared', 'applying', 'failed', 'applied', 'restoring', 'rolled_back'}):
        raise ValueError('Invalid installation result')


def validate_exchange(result, plan, require_config_evidence, same):
    if (require_config_evidence and result['status'] == 'applied'
            and not same(plan['before']['config.toml'], plan['expected']['config.toml'])
            and not {'retained_generation_path', 'staged_config_identity'} <= result.keys()):
        raise ValueError('Applied config exchange lacks its recovery evidence')
    if 'recovering_partial_copies' in result and (
            result['status'] not in {'restoring', 'rolled_back'} or result['recovering_partial_copies'] is not True):
        raise ValueError('Invalid partial copy recovery marker')


def validate_records(result, plan, semantic, same):
    complete = result['status'] in {'applied', 'restoring', 'rolled_back'}
    if set(result['after']) != (set(plan['before']) if complete else set()):
        raise ValueError('Incomplete installation result')
    expected = {name: semantic(record) for name, record in plan['before'].items()} if result['status'] == 'rolled_back' else plan['expected']
    if complete and any(not same(record, expected[name]) and not (
            result['status'] == 'restoring' and semantic(record) == semantic(plan['before'][name]))
            for name, record in result['after'].items()):
        raise ValueError('Recorded result disagrees with the prepared plan')
