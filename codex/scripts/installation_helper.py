"""Validate helper overlay evidence and the narrow changes permitted after rollback."""

import hashlib
import json
import os
import re
import tomllib
from pathlib import Path


def verify_pins(pins):
    keys = {'plan_sha256', 'result_sha256', 'config_sha256', 'bindings_sha256'}
    if (type(pins) is not dict or set(pins) - {'rollback'} != keys | {'devices', 'retire_legacy_notifier'}
            or any(type(pins[key]) is not str or not re.fullmatch('[0-9a-f]{64}', pins[key])
                   for key in keys)):
        raise ValueError('Helper adoption requires four exact SHA-256 pins')
    devices = pins['devices']
    if (type(devices) is not dict or set(devices) != {'recorded', 'observed'}
            or any(type(value) is not int or value <= 0 for value in devices.values())):
        raise ValueError('Helper adoption requires the reviewed device identities')


def reference_state(home, runtime, backed_up_reference, scope):
    if (runtime / 'hooks.json').is_symlink():
        raise ValueError('Helper adoption requires a regular or absent runtime hooks.json')
    reference = (scope.read_regular(runtime / '.dots-package.json')
                 if backed_up_reference is None else backed_up_reference)
    selected = json.loads(reference, object_pairs_hook=scope.unique)
    if (type(selected) is not dict or set(selected) != {'schema_version', 'state_dir'}
            or type(selected['schema_version']) is not int or selected['schema_version'] != 1):
        raise ValueError('Invalid helper package reference')
    state = scope.physical(Path(selected['state_dir']))
    if state == home or not state.is_relative_to(home) or state.is_relative_to(runtime):
        raise ValueError('Helper state leaves its private boundary')
    return reference, state


def read_evidence(state, pins, scope):
    evidence = {}
    for kind in ('plan', 'result'):
        raw = scope.read_regular(state / f'helper-{kind}.json')
        if hashlib.sha256(raw).hexdigest() != pins[kind + '_sha256']:
            raise ValueError('Pinned helper evidence changed')
        evidence[kind] = json.loads(raw, object_pairs_hook=scope.unique)
    return evidence


def completed_plan(evidence, home, mode, state, schema):
    plan = evidence['plan']
    if (plan['schema_version'] != schema or plan['mode'] != mode
            or plan['home'] != str(home) or plan['state_dir'] != str(state)
            or os.path.lexists(state / 'rename-modes.json')
            or (state / 'helper-plan.json').stat().st_mode & 0o222
            or evidence['result'] != {'schema_version': schema, 'status': 'helper_updated',
                'normal_installation_lifecycle': 'blocked_helper_overlay',
                'full_runtime_acceptance': False, 'policy_drift': 'not_accepted'}):
        raise ValueError('A completed helper overlay is required')
    return plan


def verify_capsule(state, plan, marker, scope):
    capsule = state / 'recovery/source'
    inventory = scope.fingerprint(capsule)
    if (not inventory or inventory != plan['capsule_files']
            or capsule.stat().st_mode & 0o222 or any(row['mode'] & 0o222 for row in inventory)
            or any(row['mode'] & 0o222 for row in scope.directory_modes(capsule))):
        raise ValueError('Helper recovery capsule changed or is not sealed')
    if set(plan['pairs']) != {'scripts', 'reference'}:
        raise ValueError('Invalid helper publication inventory')
    targets = plan['other_targets']
    if set(targets) != set(marker['before']) - {'scripts', '.dots-package.json'}:
        raise ValueError('Helper managed inventory differs from its sealed package')


def live_config(runtime, pins, scope):
    raw = scope.read_regular(runtime / 'config.toml')
    if (hashlib.sha256(raw).hexdigest() != pins['config_sha256']
            or (runtime / 'config.toml').lstat().st_dev != pins['devices']['observed']):
        raise ValueError('Pinned live configuration changed')
    return raw


def verify_pairs(state, runtime, plan, devices, check_helper_inodes, helper_record_matches):
    for name, leaf in (('scripts', 'scripts'), ('reference', '.dots-package.json')):
        pair = plan['pairs'][name]
        if (set(pair) != {'new', 'old'}
                or (check_helper_inodes and not helper_record_matches(runtime / leaf, pair['new'], devices))
                or not helper_record_matches(state / '.copy-helper' / name, pair['old'], devices)):
            raise ValueError('Helper publication or parked original changed: ' + name)


def verify_targets(runtime, targets, devices, check_helper_inodes, helper_record_matches):
    for name, record in targets.items():
        if Path(name).name != name or name in {'.', '..'}:
            raise ValueError('Invalid helper managed target')
        if (check_helper_inodes and name != 'config.toml'
                and not helper_record_matches(runtime / name, record, devices)):
            raise ValueError('Helper managed target changed: ' + name)


def verify_retained(runtime, marker, plan):
    if marker['retained'] != plan['retained']:
        raise ValueError('Helper retained inventory differs from its sealed package')
    for name, record in marker['retained'].items():
        if name not in {'automations', 'usage-data', 'browser', 'pets'}:
            raise ValueError('Invalid retained helper target')
        path = runtime / name
        current = ({'type': 'symlink', 'target': os.readlink(path)} if path.is_symlink() else
                   {'type': 'directory' if path.is_dir() else 'absent' if not path.exists() else 'conflict'})
        if current != record:
            raise ValueError('Retained resource changed: ' + name)


def new_trusted_projects(state, observed, scope):
    baseline = tomllib.loads(scope.read_regular(state / 'payload/codex/config.toml').decode())
    old_projects = baseline.get('projects', {})
    projects = observed.get('projects', {})
    if any(not isinstance(table, dict) or any(not isinstance(row, dict) for row in table.values())
           for table in (projects, old_projects)):
        raise ValueError('Invalid helper project trust table')
    return [name for name, record in projects.items()
                   if record.get('trust_level') == 'trusted'
                   and old_projects.get(name, {}).get('trust_level') != 'trusted']


def verify_consent(observed, pins):
    notifier = observed.get('notify')
    retired = (type(notifier) is list and len(notifier) == 2
               and all(type(part) is str for part in notifier)
               and Path(notifier[0]).is_absolute() and Path(notifier[0]).name == 'SkyComputerUseClient')
    if (type(pins['retire_legacy_notifier']) is not bool or pins['retire_legacy_notifier'] != retired
            or 'notify' in observed and not retired):
        raise ValueError('Notifier needs an explicitly reviewed retirement or separate preservation route')
    if 'state' in observed.get('hooks', {}):
        raise ValueError('Helper adoption requires separate native hook consent evidence')


def rollback_proof(pins):
    proof = pins['rollback']
    if (type(proof) is not dict or set(proof) != {'state_dir', 'plan_sha256', 'result_sha256'}
            or not all(type(proof[key]) is str and re.fullmatch('[0-9a-f]{64}', proof[key])
                       for key in ('plan_sha256', 'result_sha256'))):
        raise ValueError('Helper retry requires exact rollback plan and result pins')
    return proof


def verify_baseline(state, plan, previous, reference, helper_targets, read_regular, semantic):
    if (set(plan['before']) != set(helper_targets)
            or read_regular(state / 'backups/.dots-package.json') != reference
            or plan['before']['.dots-package.json']['sha256'] != hashlib.sha256(reference).hexdigest()
            or plan['before']['config.toml']['sha256'] != previous['config_sha256']):
        raise ValueError('Rollback baseline does not match the helper reference and configuration')
    for name, record in helper_targets.items():
        if name != 'config.toml' and semantic(plan['before'][name]) != semantic(record['description']):
            raise ValueError('Rollback baseline differs from the original helper target: ' + name)


def changed_configuration(runtime, name, restored, config, describe):
    if Path(name).name != name or name in {'.', '..'}:
        raise ValueError('Invalid target in the pinned rollback receipt')
    current = describe(runtime / name)
    if name == 'config.toml' and current.get('sha256') != hashlib.sha256(config).hexdigest():
        raise ValueError('Pinned live configuration changed during rollback verification')
    if current == restored:
        return False
    if (name != 'config.toml' or current['kind'] != 'file'
            or current['mode'] != restored['mode'] or current['device'] != restored['device']):
        raise ValueError('Live target differs from the pinned rollback receipt: ' + name)
    return True


def trusted_additions(old, live, compat):
    if (type(old) is not dict or type(live) is not dict
            or any(not compat.equal(value, live.get(key)) for key, value in old.items())):
        raise ValueError('Only new project trust records may follow helper rollback')
    new_projects = live.keys() - old.keys()
    if not new_projects:
        raise ValueError('Config identity changed without new project trust records')
    return validated_trust_paths(new_projects, live)


def validated_trust_paths(new_projects, live):
    trusted = set()
    for key in new_projects:
        path = Path(key)
        if (not path.is_absolute() or '..' in path.parts or path.as_posix() != key
                or live[key] not in ({'trust_level': 'trusted'}, {'trust_level': 'untrusted'})):
            raise ValueError('Invalid project trust record added after helper rollback')
        if live[key] == {'trust_level': 'trusted'}:
            trusted.add(key)
    return trusted
