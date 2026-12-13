"""Managed installation generation."""
import contextlib
import copy
import functools
import hashlib
import json
import os
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

# Bound by the installer after it authenticates this module.
api = None


def git_output(root, *arguments, text=True, stdin=None):
    environment = api.child_environment()
    environment.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
                       GIT_NO_REPLACE_OBJECTS='1')
    return subprocess.run([api.system_executable('git'), '--no-replace-objects', '--no-optional-locks',
        '-c', 'core.fsmonitor=false', *arguments],
        cwd=root, env=environment, input=stdin, capture_output=True,
        text=text, check=True, timeout=15).stdout


def git_object_id(value):
    return api.SCOPE._load_sibling('installation_source').git_object_id(value)


def source_blobs(root, rows):
    return api.SCOPE._load_sibling('installation_source').source_blobs(root, rows, api.git_output)


def source_blob(root, row):
    return api.source_blobs(root, [row])[0]


def source_candidate(root, revision):
    """Bind preparation to one clean checkout and its immutable commit tree."""
    root = root.resolve()
    tree, rows = api.SCOPE._load_sibling('installation_source').source_tree(root, revision, api.git_output)
    rows = [row | {'sha256': hashlib.sha256(raw).hexdigest()}
            for row, raw in zip(rows, api.source_blobs(root, rows))]
    return {'root': str(root), 'revision': revision, 'tree': tree, 'files': rows}


def checked_transition_payload(state, package_digest, marker_digest):
    payload = state / 'payload'
    raw = api.SCOPE.read_regular(payload / 'codex/.deployment.json')
    marker = json.loads(raw, object_pairs_hook=api.SCOPE.unique)
    files = api.SCOPE.fingerprint(payload)
    if (hashlib.sha256(raw).hexdigest() != marker_digest or files != marker['files']
            or api.SCOPE.identity(files) != package_digest or marker['package_digest'] != package_digest
            or any(row['mode'] & 0o222 for row in files)):
        raise ValueError('Previous policy package or marker changed')
    return payload


def pinned_inspector(payload, usage_repair):
    inspector = api.module('policy_transition_source', api.ROOT / 'codex/scripts/install-codex.py')
    inspector.ROOT = payload
    inspector.SCOPE.ROOT = payload
    inspector.SCOPE.MARKER = payload / 'codex/.deployment.json'
    if usage_repair is not None:
        # Only this pinned historical inspection gets the explicit repair proof.
        # Running hooks keep normal context validation with no override.
        inspector.SCOPE.context = functools.partial(inspector.SCOPE.context,
                                                    retained_usage_repair=usage_repair)
    inspector.SCOPE.context()
    return inspector


@contextlib.contextmanager
def transition_inspector(state, package_digest, marker_digest, usage_repair=None):
    """Inspect an exactly pinned old package using the trusted current installer."""
    payload = checked_transition_payload(state, package_digest, marker_digest)
    inspector = pinned_inspector(payload, usage_repair)
    previous_scope = sys.modules.get('migration_scope')
    try:
        migration = api.module('policy_transition_scope', payload / 'codex/scripts/migration_scope.py')
        # Helper imports must use the same pinned, proof-bound inspection scope.
        # Loading an unbound second scope would reject the selected retained repair.
        migration._DEPLOYMENT_MODULE = inspector.SCOPE
        sys.modules['migration_scope'] = migration
        yield inspector
    finally:
        api.restore_module('migration_scope', previous_scope)


def check_disabled_value(value, original):
    if (not isinstance(value, dict) or not isinstance(original, dict)
            or value.get('enabled') is not False
            or {k: v for k, v in value.items() if k != 'enabled'}
            != {k: v for k, v in original.items() if k != 'enabled'}):
        raise ValueError('Only existing hook disable flags may change during transition')


def transition_hook_states(expected, observed):
    before = expected.get('hooks', {}).get('state', {})
    after = observed.get('hooks', {}).get('state', {})
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise ValueError('Hook identities changed during transition')
    return before, after


def preserve_hook_disables(expected, observed):
    """Carry operator revocation forward without granting new hook consent."""
    result = copy.deepcopy(expected)
    before, after = transition_hook_states(expected, observed)
    for identity, value in after.items():
        original = before.get(identity)
        if identity not in before and isinstance(value, dict) and value.get('enabled') is not False:
            continue
        if value == original:
            continue
        check_disabled_value(value, original)
        result['hooks']['state'][identity]['enabled'] = False
    return result


def transition_paths(home, proof, previous):
    inventory = (api.read_json(api.ROOT / 'codex/.public-source.json')
                 if (api.ROOT / 'codex/.deployment.json').exists() else api.public_files(api.ROOT))
    if api.SCOPE.identity(inventory) != proof['source_inventory_sha256']:
        raise ValueError('Canonical policy transition source changed')
    state = api.SCOPE.physical(Path(previous['state_dir']))
    if not state.is_relative_to(home) or state == home or state.is_relative_to(home / '.codex'):
        raise ValueError('Previous policy state leaves the target home')
    next_state = api.SCOPE.physical(Path(proof['next_state_dir']))
    if (next_state == state or not next_state.is_relative_to(home) or next_state == home
            or next_state.is_relative_to(home / '.codex')):
        raise ValueError('Next policy state leaves its private boundary')
    return state, next_state


def transition_usage(home, proof, previous, state):
    usage_repair = proof.get('usage_directory_repair')
    if usage_repair is not None and (
            usage_repair['previous_state'] != str(state)
            or usage_repair['previous_package_digest'] != previous['package_digest']
            or usage_repair['previous_plan_digest'] != previous['plan_digest']
            or usage_repair['previous_marker_sha256'] != previous['marker_sha256']
            or usage_repair['observed_config_sha256'] not in {
                previous['observed_config_sha256'], previous['expected_config_sha256']}
            or api.SCOPE.usage_directory_pair(home, usage_repair) != 'migrated'):
        raise ValueError('Usage repair differs from the selected previous generation')
    return usage_repair


def check_transition_preferences(desired, proof):
    observed = tomllib.loads(proof['observed_config'])
    desired = api.preserve_hook_disables(desired, observed)
    current_compat = api.module('transition_preferences', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    desired_text = current_compat.overlay('', [
        {'path': [key], 'after': {'present': True, 'value': value}}
        for key, value in desired.items()])
    repaired = current_compat.repair_candidate(desired_text, proof['observed_config'])
    if any(tuple(row['path']) not in api.TRANSITION_PRESERVED_PATHS for row in repaired['desktop_changes']):
        raise ValueError('Runtime differs from the exact source-selected preference transition')


def compare_transition(checks, old, next_state, target, desired, compat, proof):
    selected_paths = api.THEME_PATHS | api.TRANSITION_PRESERVED_PATHS | {
        ('projects',), ('desktop', 'autoArchiveAfterDays'),
        ('marketplaces', 'openai-primary-runtime', 'last_updated')}
    checks.check_policy(old, next_state, target, compat, selected_paths)
    projects = checks.checked_projects(desired, target, old, next_state, proof, compat)
    checks.select_preferences(desired, target, projects, compat, api.THEME_PATHS)
    check_transition_preferences(desired, proof)


def inspect_transition(checks, old, home, proof, canonical, state, next_state, check_runtime):
    previous = proof['previous']
    plan, result, result_raw = checks.applied_result(old, state, previous, home)
    compat, desired = checks.previous_baseline(old, home, state, previous, plan)
    compare_transition(checks, old, next_state, tomllib.loads(canonical), desired, compat, proof)
    if check_runtime:
        checks.check_runtime_files(home, old, result, proof)
    if old.SCOPE.read_regular(state / 'result.json') != result_raw:
        raise ValueError('Previous policy result changed during validation')


def validate_policy_transition(home, proof, canonical, *, check_runtime=True):
    """Accept only source-derived preference changes, never arbitrary runtime policy."""
    checks = api.SCOPE._load_sibling('installation_transition')
    checks.validate_proof(proof)
    checks.validate_hashes(proof, canonical)
    previous = proof['previous']
    state, next_state = transition_paths(home, proof, previous)
    usage_repair = transition_usage(home, proof, previous, state)
    with transition_inspector(state, previous['package_digest'], previous['marker_sha256'], usage_repair) as old:
        inspect_transition(checks, old, home, proof, canonical, state, next_state, check_runtime)


def transition_bindings(bindings_raw):
    bindings = json.loads(bindings_raw, object_pairs_hook=api.SCOPE.unique)
    approved_slots = ('value_0174', 'value_0175', 'value_0176', 'value_0177')
    if set(bindings.get('omitted_trusted_project_bindings', ())).intersection(approved_slots):
        raise ValueError('Policy transitions require all four reviewed project bindings')
    return bindings, approved_slots


def predecessor_pins(args, state):
    return {'state_dir': str(state), 'plan_digest': args.previous_plan_digest,
        'package_digest': args.previous_package_digest, 'marker_sha256': args.previous_marker_sha256,
        'expected_config_sha256': args.previous_expected_config_sha256,
        'observed_config_sha256': args.previous_observed_config_sha256,
        'result_sha256': hashlib.sha256(api.SCOPE.read_regular(state / 'result.json')).hexdigest(),
        'overlay': api.read_json(state / 'payload/codex/.previous-desktop-review.json')}


def build_policy_transition(args, home, generated, bindings_raw):
    state = api.SCOPE.physical(Path(api.read_json(home / '.codex/.dots-package.json')['state_dir']))
    raw = api.SCOPE.read_regular(home / '.codex/config.toml')
    bindings, approved_slots = transition_bindings(bindings_raw)
    proof = {'schema_version': 1, 'previous': predecessor_pins(args, state),
        'canonical_sha256': hashlib.sha256(generated['config'].encode()).hexdigest(),
        'bindings_sha256': hashlib.sha256(bindings_raw).hexdigest(),
        'source_inventory_sha256': api.SCOPE.identity(api.public_files(api.ROOT)),
        'approved_projects': [*(bindings[slot] for slot in approved_slots),
                              *bindings.get('additional_trusted_projects', [])],
        'observed_config': raw.decode(), 'next_state_dir': str(args.state_dir)}
    return confirm_transition(args, home, proof, generated)


def confirm_transition(args, home, proof, generated):
    if getattr(args, 'usage_directory_repair', None):
        proof['usage_directory_repair'] = api.read_json(args.usage_directory_repair)
    if proof['bindings_sha256'] != args.bindings_sha256:
        raise ValueError('Private policy binding pin mismatch')
    api.validate_policy_transition(home, proof, generated['config'])
    return proof


def public_files(root):
    revision = api.git_output(root, 'rev-parse', '--verify', 'HEAD').strip()
    return api.source_candidate(root, revision)['files']


def packaged_source_files(files):
    return [row for row in files if api.SCOPE.package_source_path(row['path'])]


def check_usage_record(home, name, expected, args, proof):
    actual = api.describe(home / '.codex' / name)
    if name == 'usage-data' and proof is not None:
        if expected != proof['old_link']:
            raise ValueError('Usage repair differs from the recorded original link')
        api.SCOPE.usage_directory_pair(home, proof)
    elif name == 'config.toml':
        if (actual['kind'] != 'file' or actual['mode'] != expected['mode']
                or actual['sha256'] != args.previous_observed_config_sha256):
            raise ValueError('Runtime settings changed before usage repair')
    elif api.semantic(actual) != api.semantic(expected):
        raise ValueError('Other managed runtime state changed before usage repair')


def validate_usage_previous(old, previous, home, args, proof=None):
    plan = old.load_plan(previous, args.previous_plan_digest)
    result = old.load_result(previous, plan)
    if plan['home'] != str(home) or result['status'] != 'applied':
        raise ValueError('Usage repair requires the pinned applied installation')
    for name, expected in result['after'].items():
        check_usage_record(home, name, expected, args, proof)
    return result


def usage_backup(state):
    state.mkdir(mode=0o700, parents=True)
    backup = state / 'usage-data'
    backup.mkdir(mode=0o700)
    return backup


def usage_proof(args, home, previous, backup, before, target_parents):
    info = backup.stat()
    return {'schema_version': 1, 'home': str(home), 'previous_state': str(previous),
        'previous_package_digest': args.previous_package_digest,
        'previous_plan_digest': args.previous_plan_digest,
        'previous_marker_sha256': args.previous_marker_sha256,
        'observed_config_sha256': args.previous_observed_config_sha256,
        'backup': str(backup), 'old_link': before,
        'parents': api.SCOPE.usage_directory_parents(home, backup),
        'target_parents': target_parents,
        'new_directory': {'device': info.st_dev, 'inode': info.st_ino,
                          'uid': info.st_uid, 'mode': stat.S_IMODE(info.st_mode)}}


def prepare_usage_proof(args, home, state, previous, proof_path):
    runtime = home / '.codex/usage-data'
    with transition_inspector(previous, args.previous_package_digest, args.previous_marker_sha256) as old:
        result = validate_usage_previous(old, previous, home, args)
        before = api.describe(runtime)
        if (before['kind'] != 'symlink' or before != result['after']['usage-data']
                or os.path.lexists(runtime.parent / before['link'])):
            raise ValueError('Usage repair requires the recorded dangling symlink')
        if hashlib.sha256(api.SCOPE.read_regular(home / '.codex/config.toml')).hexdigest() != args.previous_observed_config_sha256:
            raise ValueError('Runtime settings changed before usage repair')
        target_parents = api.SCOPE.usage_target_parents(home, before['link'])
        backup = usage_backup(state)
        proof = usage_proof(args, home, previous, backup, before, target_parents)
        api.save(proof_path, proof)
    return proof


def validate_usage_identity(args, home, previous, proof):
    if (proof['previous_state'] != str(previous)
            or proof['previous_package_digest'] != args.previous_package_digest
            or proof['previous_plan_digest'] != args.previous_plan_digest
            or proof['previous_marker_sha256'] != args.previous_marker_sha256
            or proof['observed_config_sha256'] != args.previous_observed_config_sha256
            or hashlib.sha256(api.SCOPE.read_regular(home / '.codex/config.toml')).hexdigest() != proof['observed_config_sha256']):
        raise ValueError('Usage repair identity or settings changed')


def apply_usage_proof(args, home, previous, proof, inverse):
    pair = api.SCOPE.usage_directory_pair(home, proof)
    with transition_inspector(previous, args.previous_package_digest, args.previous_marker_sha256,
                              proof if pair == 'migrated' else None) as old:
        validate_usage_previous(old, previous, home, args, proof)
        desired = 'original' if inverse else 'migrated'
        if pair != desired:
            api.SCOPE.exchange_usage_directory(home, proof)
    if api.SCOPE.usage_directory_pair(home, proof) != desired:
        raise ValueError('Usage repair readback failed')


def locked_usage_repair(args, home, state):
    previous = api.SCOPE.physical(Path(api.read_json(home / '.codex/.dots-package.json')['state_dir']))
    if state == previous:
        raise ValueError('Usage repair cannot modify an installation package')
    proof_path = state / 'proof.json'
    inverse = args.operation == 'restore-usage-directory'
    if inverse and not proof_path.exists():
        raise ValueError('Usage restoration requires its existing repair proof')
    proof = api.read_json(proof_path) if state.exists() else prepare_usage_proof(args, home, state, previous, proof_path)
    validate_usage_identity(args, home, previous, proof)
    apply_usage_proof(args, home, previous, proof, inverse)
    status = 'rolled_back' if inverse else 'applied'
    api.save(state / 'result.json', {'status': status, 'proof_sha256': hashlib.sha256(api.SCOPE.read_regular(proof_path)).hexdigest()})
    return {'schema_version': 1, 'status': status, 'proof': str(proof_path)}


def repair_usage_directory(args):
    """Exchange one dangling retained link with a private directory, keeping both."""
    if args.mode == 'machine' and args.operation == 'repair-usage-directory':
        raise ValueError('Standalone live usage repair would invalidate active hook admission; '
                         'prepare an integrated migration before changing retained state')
    home = api.SCOPE.target_home(args.home, args.mode)
    state = api.SCOPE.physical(args.state_dir)
    if (not state.is_relative_to(home) or state == home or state.is_relative_to(home / '.codex')
            or state.is_relative_to(api.ROOT) or api.ROOT.is_relative_to(state)):
        raise ValueError('Usage repair requires a separate private state directory')
    with api.installation_lock(home):
        return locked_usage_repair(args, home, state)
