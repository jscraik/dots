"""Compute bounded Desktop repair candidates from verified configuration inputs."""

import copy
import json
import re
import shlex
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple


class RepairOperations(NamedTuple):
    get: Callable[[dict, tuple], dict]
    equal: Callable[[object, object], bool]
    sha: Callable[[bytes], str]
    overlay: Callable[[str, list], str]
    delta: Callable[[str, str], list]


def _unique_hook_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate hook JSON key')
        result[key] = value
    return result


def _hook_documents(expected_text, observed_text):
    expected = json.loads(expected_text, object_pairs_hook=_unique_hook_keys)
    observed = json.loads(observed_text, object_pairs_hook=_unique_hook_keys)
    if any(type(item) is not dict or type(item.get('hooks')) is not dict
           for item in (expected, observed)):
        raise ValueError('Hook declarations must be objects')
    return expected, observed


def _matched_groups(expected, observed):
    for event, groups in expected['hooks'].items():
        current = observed['hooks'].get(event)
        if type(groups) is not list or type(current) is not list or len(groups) != len(current):
            raise ValueError('Changed hook groups remain blocking')
        for index, (group, current_group) in enumerate(zip(groups, current)):
            yield event, index, group, current_group


def _matched_handlers(group, current_group):
    if type(group) is not dict or type(current_group) is not dict:
        raise ValueError('Hook groups must be objects')
    handlers, current = group.get('hooks'), current_group.get('hooks')
    if type(handlers) is not list or type(current) is not list or len(handlers) != len(current):
        raise ValueError('Changed hook handlers remain blocking')
    return enumerate(zip(handlers, current))


def _braid_arguments(command):
    if type(command) is not str or any(char in command for char in '\n\r\x00'):
        raise ValueError('Command must be one literal line')
    tokens = shlex.split(command)
    if (not tokens or not Path(tokens[0]).is_absolute() or Path(tokens[0]).name != 'braid'
            or any(not re.fullmatch(r'[A-Za-z0-9_./:@=+,-]+', token) for token in tokens)):
        raise ValueError('Nonliteral Braid command remains blocking')
    return tokens


def _verified_command(handler, current):
    if any(type(row) is not dict or row.get('type') != 'command' for row in (handler, current)):
        raise ValueError('Only Braid command quoting may be restored')
    expected_command = handler.get('command')
    if _braid_arguments(expected_command) != _braid_arguments(current.get('command')):
        raise ValueError('Changed Braid arguments remain blocking')
    return expected_command


def _event_name(event):
    return re.sub('[^a-z]', '', event.lower())


def _reduce_hook_quotes(expected, observed, equal):
    reduced, changes = copy.deepcopy(observed), []
    for event, group_index, group, current_group in _matched_groups(expected, observed):
        for handler_index, (handler, current) in _matched_handlers(group, current_group):
            if equal(handler, current):
                continue
            command = _verified_command(handler, current)
            reduced['hooks'][event][group_index]['hooks'][handler_index]['command'] = command
            changes.append((_event_name(event), group_index, handler_index))
    if not equal(expected, reduced) or len(set(changes)) != len(changes):
        raise ValueError('Other hook declaration changes remain blocking')
    return changes


def hook_quote_candidate(expected_text: str, observed_text: str, ops: RepairOperations) -> dict:
    """Restore sealed text only when changed Braid commands have identical literals."""
    expected, observed = _hook_documents(expected_text, observed_text)
    changes = _reduce_hook_quotes(expected, observed, ops.equal)
    return {'status': 'quote_candidate_only', 'candidate': expected_text,
            'candidate_sha256': ops.sha(expected_text.encode()),
            'observed_sha256': ops.sha(observed_text.encode()), 'identities': changes}


def _hook_states(installed, observed, get):
    old = get(tomllib.loads(installed), ('hooks', 'state')).get('value', {})
    new = get(tomllib.loads(observed), ('hooks', 'state')).get('value', {})
    if type(old) is not dict or type(new) is not dict or old.keys() != new.keys():
        raise ValueError('Changed hook consent identities remain blocking')
    return old, new


def _bound_identity(key, old, new, hook_source):
    parts = key.rsplit(':', 3)
    if (len(parts) != 4 or parts[0] not in {hook_source, 'user:' + hook_source}
            or not all(re.fullmatch('[0-9]+', part) for part in parts[-2:])
            or type(old) is not dict or type(new) is not dict):
        raise ValueError('Unbound hook consent change')
    return (_event_name(parts[1]), int(parts[2]), int(parts[3]))


def _hash_only_change(old, new, equal):
    before = {key: value for key, value in old.items() if key != 'trusted_hash'}
    after = {key: value for key, value in new.items() if key != 'trusted_hash'}
    if (not equal(before, after)
            or any(type(row.get('trusted_hash')) is not str
                   or not re.fullmatch('sha256:[0-9a-f]{64}', row['trusted_hash'])
                   for row in (old, new))):
        raise ValueError('Only an existing consent hash may be restored')


def _restored_hashes(old, new, hook_source, equal):
    restored, identities = [], set()
    for key in old:
        if equal(old[key], new[key]):
            continue
        identity = _bound_identity(key, old[key], new[key], hook_source)
        if identity in identities:
            raise ValueError('Ambiguous hook consent identity')
        _hash_only_change(old[key], new[key], equal)
        identities.add(identity)
        restored.append({'path': ['hooks', 'state', key, 'trusted_hash'],
            'before': {'present': True, 'value': new[key]['trusted_hash']},
            'after': {'present': True, 'value': old[key]['trusted_hash']}})
    return restored, identities


def _paired_proposal(installed, observed, hooks, restored, ops):
    proposal = repair_candidate(installed, ops.overlay(observed, restored), ops)
    proposal.update(status='paired_repair_candidate_only',
        observed_sha256=ops.sha(observed.encode()), hooks_candidate=hooks['candidate'],
        hooks_candidate_sha256=hooks['candidate_sha256'],
        observed_hooks_sha256=hooks['observed_sha256'])
    proposal['canonical_restorations'].extend(restored)
    return proposal


def paired_repair_candidate(installed, observed, expected_hooks, observed_hooks, hook_source, ops):
    """Propose a matched sealed pair and leave publication with the caller."""
    source = Path(hook_source)
    if not source.is_absolute() or '..' in source.parts:
        raise ValueError('Hook source must be an absolute admitted path')
    hooks = hook_quote_candidate(expected_hooks, observed_hooks, ops)
    old, new = _hook_states(installed, observed, ops.get)
    restored, identities = _restored_hashes(old, new, hook_source, ops.equal)
    if identities != set(hooks['identities']):
        raise ValueError('Consent changes do not match quote-only declarations')
    return _paired_proposal(installed, observed, hooks, restored, ops)


def _feature_restorations(canonical, current, ops):
    path = ('features', 'multi_agent')
    expected, actual = ops.get(canonical, path), ops.get(current, path)
    if expected['present'] and type(expected['value']) is not bool:
        raise ValueError('Canonical multi_agent must be boolean when present')
    if not expected['present'] or ops.equal(expected, actual):
        return []
    if actual['present']:
        raise ValueError('Explicit multi_agent policy changes remain blocking')
    return [{'path': list(path), 'before': actual, 'after': expected}]


def _verify_aliases(canonical, current, equal):
    selected, permissions = canonical.get('default_permissions'), canonical.get('permissions')
    if type(selected) is not str or type(permissions) is not dict:
        raise ValueError('Canonical named permissions are required')
    profile = permissions.get(selected)
    if (type(profile) is not dict or profile.get('extends') != ':workspace'
            or type(profile.get('network')) is not dict
            or profile['network'].get('enabled') is not True
            or current.get('sandbox_mode') != 'workspace-write'
            or not equal(current.get('sandbox_workspace_write'), {'network_access': True})):
        raise ValueError('Legacy alias shape is outside this bounded repair')


def _alias_restorations(canonical, current, ops):
    aliases = ('sandbox_mode', 'sandbox_workspace_write')
    if any(key in canonical for key in aliases):
        raise ValueError('Canonical policy must use named permissions without legacy aliases')
    if not any(key in current for key in aliases):
        return []
    _verify_aliases(canonical, current, ops.equal)
    return [{'path': [key], 'before': ops.get(current, (key,)), 'after': {'present': False}}
            for key in aliases]


def repair_candidate(installed: str, observed: str, ops: RepairOperations) -> dict:
    """Prepare and revalidate candidate text for installation callers."""
    canonical, current = tomllib.loads(installed), tomllib.loads(observed)
    restorations = _feature_restorations(canonical, current, ops)
    restorations.extend(_alias_restorations(canonical, current, ops))
    normalized = ops.overlay(observed, restorations)
    desktop_changes = ops.delta(installed, normalized)
    candidate = ops.overlay(installed, desktop_changes)
    if not ops.equal(ops.delta(installed, candidate), desktop_changes):
        raise ValueError('Repaired Desktop delta did not roundtrip')
    return {'schema_version': 1, 'status': 'repair_candidate_only',
            'installed_sha256': ops.sha(installed.encode()),
            'observed_sha256': ops.sha(observed.encode()),
            'candidate_sha256': ops.sha(candidate.encode()), 'candidate': candidate,
            'desktop_changes': desktop_changes, 'canonical_restorations': restorations}


def micro_layout() -> dict:
    """Verified bundled default in TOML form; nullable encoder fields are absent."""
    return {'version': 1, 'encoderMode': 'composer-navigation',
        'voiceButtonMode': 'push-to-talk', 'separateMicrophoneKeys': False,
        'slots': {key: {'keycapId': value} for key, value in (
            ('ACT06', 'FAST'), ('ACT07', 'APPR'), ('ACT08', 'REJ'), ('ACT09', 'SPLIT'),
            ('ACT10', 'MIC1'), ('ACT11', 'EMPT1'), ('ACT10_ACT11', 'MIC'), ('ACT12', 'CODEX'))},
        'analogStick': {key: {'type': 'command', 'commandId': value} for key, value in (
            ('up', 'composer.togglePlanMode'), ('right', 'navigateForward'),
            ('down', 'toggleSidebar'), ('left', 'navigateBack'))}, 'encoder': {}}


def _validate_micro_layout(value, equal):
    flag = value.get('separateMicrophoneKeys') if type(value) is dict else None
    expected = micro_layout()
    expected['separateMicrophoneKeys'] = flag
    if type(flag) is not bool or not equal(value, expected):
        raise ValueError('Unreviewed Codex Micro bindings remain blocking')


def validate_display_preference(path, value, equal):
    if path == ('desktop', 'codex-micro-layout'):
        _validate_micro_layout(value, equal)
    if path == ('desktop', 'appearanceDarkChromeTheme'):
        raise ValueError('Custom Chrome theme changes require schema validation')
    if path == ('desktop', 'appearanceDarkCodeThemeId') and value != 'codex':
        raise ValueError('Only the verified codex dark code theme is supported')
    if path == ('desktop', 'autoArchiveAfterDays') and (type(value) is not int or value < 0):
        raise ValueError('Auto-archive days must be a nonnegative integer')




def _check_initial_baseline(original, changes, baseline_kind):
    if baseline_kind not in {'file', 'absent'} or baseline_kind == 'absent' and original != '':
        raise ValueError('Invalid config baseline kind')
    if baseline_kind == 'absent' and (not changes or any(
            tuple(row['path']) != ('hooks', 'state') or not row['after'].get('value')
            for row in changes)):
        raise ValueError('Absent config baseline permits only a nonempty native consent review')


def consent_removals(before: object, after: object, equal) -> bool:
    if type(before) is not dict or type(after) is not dict or not after or not after.keys() < before.keys():
        return False
    for identity, retained in after.items():
        prior = before[identity]
        if type(prior) is not dict or type(retained) is not dict:
            return False
        if not equal({'enabled': True} | prior, {'enabled': True} | retained):
            return False
    return no_reenabled_alias(before, after)


def no_reenabled_alias(before, after):
    enabled = {key.removeprefix('user:') for key, row in after.items()
               if row.get('enabled', True) is True}
    return not any(type(before[key]) is dict and before[key].get('enabled') is False
                   and key.removeprefix('user:') in enabled for key in before.keys() - after.keys())


def _verify_complete_consent(before, installed, row, equal, additions):
    if (row['after'] in ({'present': False}, {'present': True, 'value': {}})
            or consent_removals(row['before'].get('value'), row['after'].get('value'), equal)):
        if not equal(before, installed) or not equal(installed, row['before']):
            raise ValueError('Revocation needs an unchanged trusted rollback baseline')
        return
    if (before['present'] and installed['present'] and equal(before, installed)
            and equal(installed, row['before'])
            and additions(installed['value'], row['after']['value'])):
        return
    if (any(value['present'] and value['value'] != {} for value in (before, installed))
            or not equal(installed, row['before'])):
        raise ValueError('New native consent requires a trust-free unchanged baseline')


def _rollback_identity_matches(original, installed, equal):
    if (not original['present'] or not installed['present']
            or type(original['value']) is not dict or type(installed['value']) is not dict):
        return False
    retained = [
        {key: value for key, value in slot['value'].items() if key != 'enabled'}
        for slot in (original, installed)
    ]
    return equal(*retained)


def _require_rollback_binding(before, current, row, ops, additions):
    path = tuple(row['path'])
    hook_state = ('hooks', 'state')
    if path[:2] != hook_state:
        return
    if path == hook_state:
        _verify_complete_consent(ops.get(before, path), ops.get(current, path), row, ops.equal, additions)
    elif not _rollback_identity_matches(ops.get(before, path[:3]), ops.get(current, path[:3]), ops.equal):
        raise ValueError('Hook toggle has no unchanged trusted rollback identity')


def reviewed_rollback(original, installed, changes, baseline_kind, ops, additions):
    _check_initial_baseline(original, changes, baseline_kind)
    before, current = tomllib.loads(original), tomllib.loads(installed)
    for row in changes:
        _require_rollback_binding(before, current, row, ops, additions)
    return ops.overlay(original, changes)
