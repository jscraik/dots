"""Managed installation commands."""
import argparse
import collections
import contextlib
import datetime
import functools
import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import tomllib
from pathlib import Path

# Bound by the installer after it authenticates this module.
api = None


def desktop_map(raw):
    value = json.loads(raw, object_pairs_hook=api.SCOPE.unique)
    if type(value) is not dict:
        raise ValueError('Expected a Desktop mapping')
    return value


OUTPUTS = 'thread-projectless-output-directories'
PROJECTLESS = 'projectless-thread-ids'
ASSIGNED = 'thread-project-assignments'


def desktop_settings(runtime):
    database = runtime / '.codex-global-state.sqlite'
    try:
        info = database.lstat()
    except FileNotFoundError:
        return desktop_map(api.SCOPE.read_regular(runtime / '.codex-global-state.json'))
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError('Unsafe Desktop database')
    try:
        with contextlib.closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as db:
            rows = read_settings(db)
    except sqlite3.Error as error:
        raise ValueError('Cannot verify Desktop project registrations') from error
    return same_database(database, info, rows)


def same_database(database, info, rows):
    if not os.path.samestat(info, database.lstat()):
        raise ValueError('Desktop database changed')
    return rows


def read_settings(db):
    query = ("SELECT key, value FROM settings WHERE scope='global' AND "
             "(key IN (?, ?, ?) OR key GLOB ?)")
    settings = {}
    for key, raw in db.execute(query, (PROJECTLESS, ASSIGNED, OUTPUTS, 'electron-owner-value:' + OUTPUTS + ':*')):
        name = OUTPUTS if key.startswith('electron-owner-value:') else key
        if name in settings or type(raw) is not str:
            raise ValueError('Ambiguous Desktop project registration')
        settings[name] = json.loads(raw, object_pairs_hook=api.SCOPE.unique)
    return settings


def projectless_outputs(runtime):
    data = desktop_settings(runtime)
    ids, assignments, outputs = (data.get(key) for key in (PROJECTLESS, ASSIGNED, OUTPUTS))
    if (type(ids) is not list or not all(type(item) is str and item for item in ids)
            or type(assignments) is not dict or type(outputs) is not dict
            or not all(type(path) is str for path in outputs.values())):
        raise ValueError('Incomplete Desktop project registration')
    valid = set(ids) - assignments.keys()
    counts = collections.Counter(outputs.values())
    return {path for key, path in outputs.items() if key in valid and counts[path] == 1}


def owned_directory(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError('Unsafe temporary Desktop project directory')


def temporary_project(home, name, settings, outputs):
    path = Path(name)
    root = home / 'Documents/Codex'
    if (settings != {'trust_level': 'trusted'} or path.parent.parent != root
            or str(path) != name or '..' in path.parts or path.resolve(strict=True) != path
            or str(path / 'outputs') not in outputs
            or datetime.date.fromisoformat(path.parent.name).isoformat() != path.parent.name):
        raise ValueError('Unverified temporary Desktop project')
    for item in (home, root.parent, root, path.parent, path, path / 'outputs'):
        owned_directory(item)


def temporary_count(runtime, installed, observed):
    expected, current = tomllib.loads(installed), tomllib.loads(observed)
    projects = current.get('projects', {})
    added = projects.keys() - expected.get('projects', {}).keys()
    if not added:
        raise ValueError('Installed state changed or is incomplete')
    outputs = projectless_outputs(runtime)
    for name in added:
        temporary_project(runtime.parent, name, projects.pop(name), outputs)
    if not projects and 'projects' not in expected:
        del current['projects']
    if json.dumps(current, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise ValueError('Installed state changed or is incomplete')
    return len(added)


def temporary_review(state, plan):
    runtime = Path(plan['home']) / '.codex'
    live = api.SCOPE.read_regular(runtime / 'config.toml')
    expected = plan['expected']['config.toml']['sha256']
    if hashlib.sha256(live).hexdigest() == expected:
        return None
    _, installed, _ = api.desktop_review_baseline(state, plan)
    count = temporary_count(runtime, installed, live.decode())
    return {'installed': installed, 'observed': live.decode(), 'temporary_projects': count}


def validate_adoption_request(args):
    if getattr(args, 'first_install_adoption', None) and (
            args.operation != 'prepare' or args.helper_adoption or args.reviewed_project_trust
            or args.previous_desktop_review_sha256 or (api.ROOT / 'codex/.deployment.json').exists()):
        raise ValueError('First adoption requires standalone source preparation')
    if getattr(args, 'reviewed_project_trust', None) and (
            args.operation != 'prepare' or getattr(args, 'helper_adoption', None)
            or args.previous_desktop_review_sha256 or (api.ROOT / 'codex/.deployment.json').exists()):
        raise ValueError('Reviewed project trust requires standalone source preparation')
    if getattr(args, 'helper_adoption', None) and (
            args.operation != 'prepare' or args.previous_desktop_review_sha256
            or (api.ROOT / 'codex/.deployment.json').exists()):
        raise ValueError('Helper adoption is valid only for source preparation')
    if args.previous_desktop_review_sha256 and args.operation not in {'prepare', 'prepare-instruction-update'}:
        raise ValueError('Previous Desktop review is valid only for preparation')


def reviewed_recovery_plan(plan, original_result, usage_proof, review):
    before = dict(plan['before'])
    before['usage-data'] = usage_proof['old_link']
    before['config.toml'] = dict(before['config.toml'],
        sha256=hashlib.sha256(review['rollback'].encode()).hexdigest(),
        size=len(review['rollback'].encode()))
    after = dict(original_result['after'])
    after['config.toml'] = dict(after['config.toml'],
        sha256=hashlib.sha256(review['observed'].encode()).hexdigest(),
        size=len(review['observed'].encode()))
    return dict(plan, before=before, expected={name: api.semantic(row) for name, row in after.items()})


def admit_reviewed_recovery(args, state, data, usage_proof, original_result):
    plan = api.load_plan(state, args.plan_digest, verified_context=data)
    original_result = api.load_result(state, plan)
    if original_result.get('status') != 'applied' or usage_proof is None:
        raise ValueError('Reviewed recovery requires an applied usage transition')
    review = api.reviewed_desktop(state, args.plan_digest, plan, args.desktop_review_sha256)
    recovery_plan = reviewed_recovery_plan(plan, original_result, usage_proof, review)
    return api.load_desktop_result(state / ('desktop-' + args.desktop_review_sha256 + '-result.json'),
                               recovery_plan)


def dispatch_usage_repair(args):
    if (api.ROOT / 'codex/.deployment.json').exists() or not all((args.home, args.mode,
            args.previous_plan_digest, args.previous_package_digest,
            args.previous_marker_sha256, args.previous_observed_config_sha256)):
        raise ValueError('Usage repair requires reviewed source and exact previous-generation pins')
    return api.repair_usage_directory(args)


def dispatch_policy_update(args, transition_inputs):
    if (api.ROOT / 'codex/.deployment.json').exists():
        raise ValueError('Policy updates require the reviewed source entrypoint')
    if not all((*transition_inputs, args.home, args.bindings, args.mode,
                args.source_revision)):
        raise ValueError('Policy updates require explicit bindings, source revision and previous-generation pins')
    return api.assemble(args, policy_update=True)


def validate_transition_inputs(args, transition_inputs):
    if args.operation == 'prepare-hooks':
        transition_inputs = (args.bindings_sha256, args.previous_plan_digest, args.previous_package_digest,
                             args.previous_expected_config_sha256, args.previous_observed_config_sha256)
        if not args.previous_marker_sha256:
            raise ValueError('Hook preparation requires --previous-marker-sha256')
    if any(transition_inputs):
        raise ValueError('Policy transition inputs are valid only for prepare-policy-update')
    if args.usage_directory_repair:
        raise ValueError('Usage repair proof is valid only for prepare-policy-update')


def dispatch_hook_release(args):
    if (api.ROOT / 'codex/.deployment.json').exists() or args.desktop_review_sha256:
        raise ValueError('Hook releases require the reviewed source entrypoint')
    release = api.module('hook_release', api.ROOT / 'scripts/install-codex-hooks.py')
    return release.dispatch(args)


def dispatch_instruction_update(args):
    if ((api.ROOT / 'codex/.deployment.json').exists()
            or not all((args.home, args.mode, args.bindings, args.source_revision))):
        raise ValueError('Instruction updates require the reviewed source and explicit installation inputs')
    return api.prepare_instruction_update(args)


def dispatch_formatting_review(args, state):
    if (api.ROOT / 'codex/.deployment.json').exists():
        raise ValueError('Formatting recovery requires the reviewed source entrypoint')
    return api.prepare_formatting_review(args, state,
                                     presentation=args.operation == 'prepare-presentation-review')


def check_projector_lock(state):
    context = api.SCOPE.context()
    value = os.environ.get('DOTS_INSTALLATION_LOCK_FD', '')
    if state != Path(context['state_dir']) or re.fullmatch(r'[0-9]+', value) is None:
        raise ValueError('Invalid inherited installation lock')
    try:
        with api.installation_lock(Path(context['home']), inherited_fd=int(value), existing_only=True):
            return {'status': 'locked'}
    except (OSError, ValueError) as exc:
        raise ValueError('Invalid inherited installation lock') from exc


def dispatch_prepared_plan(args, state):
    if not args.plan_digest:
        raise ValueError('An exact prepared plan digest is required')
    if args.operation == 'prepare-desktop-review':
        return api.prepare_desktop_review(state, args.plan_digest)
    if args.desktop_review_sha256 and args.operation not in {'check', 'rollback'}:
        raise ValueError('Desktop review is only valid for explicit check or rollback')
    if args.operation == 'check':
        with api.installation_lock(Path(api.SCOPE.context()['home']), existing_only=True):
            return api.check(state, args.plan_digest, args.desktop_review_sha256)
    if args.operation == 'rollback':
        return api.restore(state, args.plan_digest, args.desktop_review_sha256)
    return api.apply(state, args.plan_digest)


def dispatch_packaged(args, state):
    if args.operation == 'check-copy':
        return api.check_copy(args.name)
    if args.operation == 'check-projector-lock':
        return check_projector_lock(state)
    if args.operation == 'prepare':
        return api.finish_prepare(state)
    return dispatch_prepared_plan(args, state)


def child_toolchain(args, state, marker, payload):
    # Rollback keeps its separate reviewed recovery route. Ordinary children
    # must never start a different selection before their plan checks run.
    toolchain = None
    if args.operation != 'rollback':
        plan = api.load_plan(state, args.plan_digest, verified_context=marker, package_root=payload)
        toolchain = plan.get('hook_toolchain')
        if not isinstance(toolchain, dict):
            raise ValueError('Prepared hook toolchain identity is missing or malformed')
        if api.SCOPE.identity(api.SCOPE.fingerprint(payload)) != plan['package_digest']:
            raise ValueError('Prepared package changed; refuse child execution')
    return toolchain


def prepared_timeout(marker, operation):
    # Machine publication validates before and after the one-hour projector.
    # Leave room for both passes, toolchain verification and durable copies.
    if marker['mode'] == 'machine' and operation in {'apply', 'check', 'rollback'}:
        return 7200
    return 1200


def run_prepared_child(args, state, marker, payload, toolchain):
    env = api.clean_environment(Path(marker['home']), payload, toolchain=toolchain)
    command = api.protected_python_command(payload / 'scripts/install-codex.py',
        args.operation, '--state-dir', state, '--plan-digest', args.plan_digest or '', toolchain=toolchain)
    if args.desktop_review_sha256:
        command.extend(('--desktop-review-sha256', args.desktop_review_sha256))
    result = subprocess.run(command,
        env=env, cwd=payload, capture_output=True, text=True,
        timeout=prepared_timeout(marker, args.operation), check=False)
    if result.returncode:
        api.save(state / 'diagnostic.json', {'stdout': result.stdout, 'stderr': result.stderr})
        raise ValueError('Installation refused; inspect the private diagnostic')
    return json.loads(result.stdout)


def dispatch_source(args, state):
    if args.operation == 'prepare':
        if not all((args.home, args.bindings, args.mode, args.source_revision)):
            raise ValueError('Preparation needs explicit home, bindings, mode and source revision')
        return api.assemble(args)
    # Never execute package code merely because a caller supplied its manifest.
    # Every public executable must still equal this trusted source candidate.
    frozen = api.read_json(state / 'origin.json')
    if not isinstance(frozen, dict) or frozen != api.source_candidate(api.ROOT, frozen.get('revision')):
        raise ValueError('Source candidate changed; prepare again')
    marker = api.verified_public_payload(state)
    payload = state / 'payload'
    toolchain = child_toolchain(args, state, marker, payload)
    return run_prepared_child(args, state, marker, payload, toolchain)


def dispatch_installation(args, state):
    if (args.operation == 'prepare-hooks' or args.operation in {'apply', 'check', 'rollback'}
            and os.path.lexists(state / api.HOOK_RELEASE_PLAN)):
        return dispatch_hook_release(args)
    if args.operation == 'prepare-instruction-update':
        return dispatch_instruction_update(args)
    if args.operation in {'prepare-formatting-review', 'prepare-presentation-review'}:
        return dispatch_formatting_review(args, state)
    if (api.ROOT / 'codex/.deployment.json').exists():
        return dispatch_packaged(args, state)
    return dispatch_source(args, state)


def dispatch(args):
    validate_adoption_request(args)
    validate_device_options(args)
    state = api.SCOPE.physical(args.state_dir)
    if args.operation == 'rollback' and args.desktop_review_sha256:
        api.SCOPE._ROLLBACK_ADMISSION = functools.partial(admit_reviewed_recovery, args, state)
    transition_inputs = (args.bindings_sha256, args.previous_plan_digest, args.previous_package_digest,
                         args.previous_marker_sha256, args.previous_expected_config_sha256,
                         args.previous_observed_config_sha256)
    if args.operation in {'repair-usage-directory', 'restore-usage-directory'}:
        return dispatch_usage_repair(args)
    if args.operation == 'prepare-policy-update':
        return dispatch_policy_update(args, transition_inputs)
    validate_transition_inputs(args, transition_inputs)
    return dispatch_installation(args, state)


def installation_arguments(parser):
    parser.add_argument('--state-dir', type=Path, required=True)
    parser.add_argument('--home', type=Path)
    parser.add_argument('--bindings', type=Path)
    parser.add_argument('--helper-adoption', type=Path)
    parser.add_argument('--first-install-adoption', type=Path)
    parser.add_argument('--reviewed-project-trust', type=Path)
    # Older local updater jobs may still pass this option. It cannot select an executable.
    parser.add_argument('--braid-bin', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--mode', choices=('rehearsal', 'machine'))
    parser.add_argument('--source-revision')
    parser.add_argument('--plan-digest')
    parser.add_argument('--name')
    parser.add_argument('--desktop-review-sha256')
    parser.add_argument('--previous-desktop-review-sha256')


def transition_arguments(parser):
    parser.add_argument('--package-digest')
    parser.add_argument('--expected-config-sha256')
    parser.add_argument('--observed-config-sha256')
    parser.add_argument('--bindings-sha256')
    parser.add_argument('--previous-plan-digest')
    parser.add_argument('--previous-package-digest')
    parser.add_argument('--previous-marker-sha256')
    parser.add_argument('--previous-expected-config-sha256')
    parser.add_argument('--previous-observed-config-sha256')
    parser.add_argument('--usage-directory-repair', type=Path)


def argument_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('prepare', 'apply', 'check', 'rollback', 'check-copy', 'check-projector-lock',
                                            'prepare-desktop-review', 'prepare-formatting-review',
                                            'prepare-presentation-review', 'prepare-policy-update', 'prepare-instruction-update',
                                            'prepare-hooks',
                                            'repair-usage-directory', 'restore-usage-directory'))
    installation_arguments(parser)
    transition_arguments(parser)
    recovery_arguments(parser)
    return parser


def recovery_arguments(parser):
    parser.add_argument('--release-source', type=Path, help='Clean checkout of the signed active hook release')
    parser.add_argument('--record-device-recovery', action='store_true', help='Verify targets and record a device change')
    parser.add_argument('--device-recovery-sha256', help='Use the reviewed device recovery for this release')


def validate_device_options(args):
    hook_release = (args.state_dir / api.HOOK_RELEASE_PLAN).is_file()
    if args.record_device_recovery and (not hook_release or args.operation != 'check'
            or args.device_recovery_sha256 is not None):
        raise ValueError('Only a check of the original hook release can record device recovery')
    if args.device_recovery_sha256 is not None and (not hook_release
            or args.operation not in {'apply', 'check', 'rollback'}
            or not re.fullmatch(r'[0-9a-f]{64}', args.device_recovery_sha256)):
        raise ValueError('Use a valid device recovery digest with an existing hook release')
    release_operations = {'check', 'rollback'} | ({'apply'} if args.device_recovery_sha256 else set())
    if args.release_source is not None and (args.operation not in release_operations or not hook_release):
        raise ValueError('--release-source requires an existing hook check, rollback or pinned recovery apply')
