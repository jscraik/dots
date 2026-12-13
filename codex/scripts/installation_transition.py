"""Check pinned policy generations, allowing only the selected Desktop and project changes."""

import copy
import functools
import hashlib
import tomllib
from pathlib import Path


def validate_proof(proof):
    fields = {'schema_version', 'previous', 'canonical_sha256', 'bindings_sha256',
              'source_inventory_sha256', 'approved_projects', 'observed_config', 'next_state_dir'}
    previous_fields = {'state_dir', 'plan_digest', 'package_digest', 'marker_sha256',
                       'result_sha256', 'expected_config_sha256', 'observed_config_sha256', 'overlay'}
    if (not isinstance(proof, dict) or set(proof) - {'usage_directory_repair'} != fields or type(proof['schema_version']) is not int
            or proof['schema_version'] != 1 or not isinstance(proof['previous'], dict)
            or set(proof['previous']) != previous_fields or not isinstance(proof['observed_config'], str)
            or not isinstance(proof['approved_projects'], list) or len(proof['approved_projects']) < 4
            or any(not isinstance(path, str) or Path(path).anchor != '/' or '..' in Path(path).parts
                   or str(Path(path)) != path or Path(path).parent == Path(path)
                   for path in proof['approved_projects'])
            or len(set(proof['approved_projects'])) != len(proof['approved_projects'])):
        raise ValueError('Invalid canonical policy transition proof')


def validate_hashes(proof, canonical):
    previous = proof['previous']
    hashes = [proof[name] for name in ('canonical_sha256', 'bindings_sha256', 'source_inventory_sha256')]
    hashes.extend(previous[name] for name in ('plan_digest', 'package_digest', 'marker_sha256',
                                             'result_sha256', 'expected_config_sha256', 'observed_config_sha256'))
    if any(not isinstance(value, str) or len(value) != 64 or
           any(char not in '0123456789abcdef' for char in value) for value in hashes):
        raise ValueError('Canonical policy transition pins must be SHA-256 values')
    if (hashlib.sha256(canonical.encode()).hexdigest() != proof['canonical_sha256']
            or hashlib.sha256(proof['observed_config'].encode()).hexdigest() != previous['observed_config_sha256']):
        raise ValueError('Canonical policy transition configuration pin mismatch')


def applied_result(old, state, previous, home):
    plan = old.load_plan(state, previous['plan_digest'])
    result_raw = old.SCOPE.read_regular(state / 'result.json')
    if hashlib.sha256(result_raw).hexdigest() != previous['result_sha256']:
        raise ValueError('Previous policy result changed')
    result = old.load_result(state, plan)
    if (plan['home'] != str(home) or result['status'] != 'applied'
            or plan['expected']['config.toml']['sha256'] != previous['expected_config_sha256']):
        raise ValueError('Previous policy generation is not the pinned applied state')
    return plan, result, result_raw


def previous_baseline(old, home, state, previous, plan):
    overlay = old.read_json(old.ROOT / 'codex/.previous-desktop-review.json')
    compat = old.module('transition_typed_values', old.ROOT / 'codex/scripts/desktop_compatibility.py')
    if not compat.equal(overlay, previous['overlay']):
        raise ValueError('Previous Desktop overlay identity changed')
    old.load_previous_review(overlay, home)
    original = old.SCOPE.read_regular(state / 'backups/config.toml').decode()
    if hashlib.sha256(original.encode()).hexdigest() != plan['before']['config.toml']['sha256']:
        raise ValueError('Previous policy backup changed')
    baseline = old.update_desktop_text(old.SCOPE.read_regular(old.ROOT / 'codex/config.toml').decode(), original)
    if hasattr(old, 'prepared_desktop_text'):
        baseline = old.prepared_desktop_text(state, baseline)
    if hashlib.sha256(baseline.encode()).hexdigest() != previous['expected_config_sha256']:
        raise ValueError('Previous policy baseline changed')
    return compat, tomllib.loads(baseline)


def previous_string(value, next_state, old):
    prefix = str(next_state / 'payload') + '/'
    if value == str(next_state / 'payload'):
        return str(old.ROOT)
    scope = 'user:' if value.startswith('user:') else ''
    bare = value[len(scope):]
    return scope + str(old.ROOT) + '/' + bare[len(prefix):] if bare.startswith(prefix) else value


def previous_address(value, *, next_state, old):
    if isinstance(value, str):
        return previous_string(value, next_state, old)
    old_address = functools.partial(previous_address, next_state=next_state, old=old)
    if isinstance(value, list):
        return [old_address(item) for item in value]
    if isinstance(value, dict):
        rebased = {old_address(key): old_address(item) for key, item in value.items()}
        if len(rebased) != len(value):
            raise ValueError('Canonical package paths collide')
        return rebased
    return value


def normalize_shell(old_policy, new_policy, target, old_address):
    old_shell = old_policy.get('shell_environment_policy', {})
    new_shell = new_policy.get('shell_environment_policy', {})
    if isinstance(old_shell.get('set', {}).get('PATH'), str) and isinstance(new_shell.get('set', {}).get('PATH'), str):
        new_shell['set']['PATH'] = ':'.join(old_address(part) for part in
                                           target['shell_environment_policy']['set']['PATH'].split(':'))
    dotenv = target.get('shell_environment_policy', {}).get('set', {}).get('DOTENV_CONFIG_FILES')
    if isinstance(dotenv, str):
        new_shell['set']['DOTENV_CONFIG_FILES'] = ','.join(old_address(part) for part in dotenv.split(','))
    return old_shell, new_shell


def compare_policy(old_policy, new_policy, old_shell, new_shell, compat):
    if not compat.equal(old_policy, new_policy):
        changed = sorted(key for key in old_policy.keys() | new_policy.keys()
                         if not compat.equal(old_policy.get(key), new_policy.get(key)))
        if changed == ['shell_environment_policy']:
            changed = ['shell_environment_policy.' + key for key in old_shell.keys() | new_shell.keys()
                       if not compat.equal(old_shell.get(key), new_shell.get(key))]
        raise ValueError('Canonical transition changes unselected policy: ' + ', '.join(changed))


def check_policy(old, next_state, target, compat, selected_paths):
    old_address = functools.partial(previous_address, next_state=next_state, old=old)
    old_policy = tomllib.loads(old.SCOPE.read_regular(old.ROOT / 'codex/config.toml').decode())
    new_policy = old_address(target)
    old_shell, new_shell = normalize_shell(old_policy, new_policy, target, old_address)
    for path in selected_paths:
        compat.put(new_policy, path, compat.get(old_policy, path))
    compare_policy(old_policy, new_policy, old_shell, new_shell, compat)


def rebase_projects(old, next_state, target_projects):
    # Package-local policy references move with every normal generation.
    # Compare the source-derived trust table in the old address space;
    # user-selected project bindings remain literal and must still match.
    new_projects = {}
    for path, value in target_projects.items():
        candidate = Path(path)
        name = str(old.ROOT / candidate.relative_to(next_state / 'payload')) if candidate.is_relative_to(
            next_state / 'payload') else path
        if name in new_projects:
            raise ValueError('Canonical transition project references collide')
        new_projects[name] = value
    return new_projects


def checked_projects(desired, target, old, next_state, proof, compat):
    old_projects = desired.get('projects', {})
    target_projects = target.get('projects', {})
    if not isinstance(old_projects, dict) or not isinstance(target_projects, dict):
        raise ValueError('Canonical transition project trust must be a table')
    new_projects = rebase_projects(old, next_state, target_projects)
    if (not isinstance(old_projects, dict) or not isinstance(new_projects, dict)
            or not set(old_projects).issubset(new_projects)
            or any(not compat.equal(value, new_projects[path]) for path, value in old_projects.items())
            or not (set(new_projects) - set(old_projects)).issubset(proof['approved_projects'])
            or any(not compat.equal(new_projects.get(path), {'trust_level': 'trusted'})
                   for path in proof['approved_projects'])):
        raise ValueError('Canonical transition changes unselected project trust')
    return new_projects


def select_preferences(desired, target, new_projects, compat, themes):
    for key in ('model', 'model_reasoning_effort'):
        desired[key] = copy.deepcopy(target[key])
    desired['projects'] = copy.deepcopy(new_projects)
    for path in themes | {('desktop', 'autoArchiveAfterDays'),
                              ('marketplaces', 'openai-primary-runtime', 'last_updated')}:
        compat.put(desired, path, compat.get(target, path))


def expected_record(record, name, proof):
    previous = proof['previous']
    usage_repair = proof.get('usage_directory_repair')
    expected = dict(record)
    if name == 'config.toml':
        expected.update(sha256=previous['observed_config_sha256'],
                        size=len(proof['observed_config'].encode()))
    if name == 'usage-data' and usage_repair is not None:
        if record != usage_repair['old_link']:
            raise ValueError('Usage repair does not preserve the recorded original link')
        expected = {'kind': 'directory'}
    return expected


def check_runtime_files(home, old, result, proof):
    runtime = home / '.codex'
    if old.SCOPE.read_regular(runtime / '.dots-package.json') != old.SCOPE.read_regular(
            old.ROOT / 'codex/.runtime-source.json'):
        raise ValueError('Previous policy reference changed')
    for name, record in result['after'].items():
        expected = expected_record(record, name, proof)
        if old.semantic(old.describe(runtime / name)) != old.semantic(expected):
            raise ValueError('Managed runtime changed during the canonical transition')
