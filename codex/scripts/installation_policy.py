"""Managed installation policy."""
import copy
import hashlib
import json
import os
import re
import shlex
import stat
import tomllib
from pathlib import Path

# Bound by the installer after it authenticates this module.
api = None


HELPER_ADOPTION = 'codex/.helper-adoption.json'
MACHINE_POLICY = 'codex/.machine-policy.json'
FIRST_ADOPTION = 'codex/.first-install-adoption.json'
HELPER_SCHEMA = 'dots-helper-update/v1'
LOCAL_POLICY_TABLES = ('mcp_servers', 'projects')
LOCAL_DESKTOP_PLUGINS = {'computer-use@openai-bundled', 'unified-computer-use@openai-bundled'}
LOCAL_DESKTOP_PATHS = (
    ('mcp_servers', 'node_repl'), ('desktop', 'codex-micro-layout'),
    ('plugins', 'computer-history@openai-bundled'), ('plugins', 'codex-app-tools@openai-bundled'),
    *(('plugins', plugin) for plugin in sorted(LOCAL_DESKTOP_PLUGINS)),
)
STUDIO_MODEL_PATHS = (('model',), ('model_reasoning_effort',))
STUDIO_INSTRUCTION_PATHS = (
    ('desktop', 'git-commit-instructions'),
    ('desktop', 'git-pr-instructions'),
    ('desktop', 'code-review-local-instructions'),
)
STUDIO_PREFERENCE_PATHS = (
    ('desktop', 'microphoneInputDeviceId'),
    ('desktop', 'autoInstallUpdatesWhenIdle'), ('desktop', 'toys-audio-visualizer-enabled'),
    ('desktop', 'git-pull-request-merge-method'),
    ('desktop', 'worktree-upstream-refresh-mode'),
    ('desktop', 'conversationDetailMode'), ('desktop', 'daybreak-enabled'),
    ('plugins', 'no-ai-slop@no-ai-slop-private'), ('marketplaces', 'no-ai-slop-private'),
)
STUDIO_DESKTOP_PATHS = STUDIO_MODEL_PATHS + (
    ('mcp_servers', 'node_repl'), ('plugins', 'computer-history@openai-bundled'),
) + STUDIO_INSTRUCTION_PATHS + STUDIO_PREFERENCE_PATHS
STUDIO_CATALOGS = ('openai-bundled', 'openai-primary-runtime')
STUDIO_NODE_ENV = {'BROWSER_USE_CODEX_APP_VERSION', 'NODE_REPL_TRUSTED_SERVICES'}
SIGNED_BUNDLED_CATALOG = Path('/Applications/ChatGPT.app/Contents/Resources/plugins/openai-bundled')
NATIVE_BUNDLED_CATALOG = Path('.codex/.tmp/bundled-marketplaces/openai-bundled')



def studio_baseline_preferences(compat):
    return tuple(path for path in dict.fromkeys((*compat.PATHS, *api.STUDIO_INSTRUCTION_PATHS, *STUDIO_PREFERENCE_PATHS))
                 if path in STUDIO_MODEL_PATHS or path in STUDIO_PREFERENCE_PATHS
                 or (path[0] == 'desktop' and path not in LOCAL_DESKTOP_PATHS))


def installation_projection(mapping):
    for row in mapping['codex_projection']:
        strategy = row.get('strategy', 'symlink')
        if strategy == 'runtime-directory':
            row['strategy'] = 'preserve'
        elif strategy == 'symlink':
            row['strategy'] = 'copy-managed'
    mapping['codex_projection'].append({'name': '.dots-package.json',
        'source': 'codex/.runtime-source.json', 'target': '{CODEX_HOME}/.dots-package.json',
        'strategy': 'copy-managed'})
    return mapping


def sealed_state(state, home, *, package_digest=None, marker_digest=None):
    """Authenticate an existing data package using current code only."""
    if state == home or not state.is_relative_to(home) or state.is_relative_to(home / '.codex'):
        raise ValueError('Installation state leaves its private boundary')
    payload = state / 'payload'
    raw = api.SCOPE.read_regular(payload / 'codex/.deployment.json')
    marker = json.loads(raw, object_pairs_hook=api.SCOPE.unique)
    api.SCOPE.validate_marker_shape(marker)
    verify_state_inventory(state, home, raw, marker, package_digest, marker_digest)
    return marker


def verify_state_inventory(state, home, raw, marker, package_digest, marker_digest):
    payload = state / 'payload'
    files = api.SCOPE.fingerprint(payload)
    if (marker_digest is not None and hashlib.sha256(raw).hexdigest() != marker_digest
            or package_digest is not None and marker['package_digest'] != package_digest
            or marker['home'] != str(home) or marker['state_dir'] != str(state)
            or files != marker['files'] or api.SCOPE.identity(files) != marker['package_digest']
            or payload.stat().st_mode & 0o222 or any(row['mode'] & 0o222 for row in files)
            or any(row['mode'] & 0o222 for row in api.SCOPE.directory_modes(payload))):
        raise ValueError('Existing installation package changed or is not sealed')


def helper_identity(path, description):
    if description['kind'] == 'absent':
        return None
    info = path.lstat()
    return [info.st_dev, info.st_ino, stat.S_IMODE(info.st_mode)]


def helper_record_matches(path, expected, devices):
    description = api.describe(path)
    identity = helper_identity(path, description)
    old = expected['description']
    old_identity = expected['identity']
    if old_identity is not None:
        if old_identity[0] != devices['recorded']:
            return False
        old_identity = [devices['observed'], *old_identity[1:]]
    if 'device' in old:
        if old['device'] != devices['recorded']:
            return False
        old = dict(old, device=devices['observed'])
    return identity == old_identity and description == old


def helper_rollback_plan(home, mode, pins, proof):
    state = api.SCOPE.physical(Path(proof['state_dir']))
    marker = api.sealed_state(state, home)
    if marker['mode'] != mode:
        raise ValueError('Helper retry rollback is for a different installation mode')
    payload = state / 'payload'
    previous = api.read_json(payload / HELPER_ADOPTION)
    if any(previous[key] != pins[key] for key in
           ('plan_sha256', 'result_sha256', 'devices', 'retire_legacy_notifier')):
        raise ValueError('Rollback did not restore the selected helper baseline')
    plan = api.load_plan(state, proof['plan_sha256'], verified_context=marker, package_root=payload)
    return state, previous, plan


def rollback_additions(state, plan, config, helper):
    baseline = api.SCOPE.read_regular(state / 'backups/config.toml')
    if hashlib.sha256(baseline).hexdigest() != plan['before']['config.toml']['sha256']:
        raise ValueError('Pinned rollback configuration backup changed')
    old = tomllib.loads(baseline.decode())
    live = tomllib.loads(config.decode())
    old_projects = old.pop('projects', {})
    live_projects = live.pop('projects', {})
    compat = api.module('retry_project_trust', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    if not compat.equal(old, live):
        raise ValueError('Only new project trust records may follow helper rollback')
    return helper.trusted_additions(old_projects, live_projects, compat)


def verify_helper_rollback(home, mode, pins, reference, helper_targets, config):
    helper = api.SCOPE._load_sibling('installation_helper')
    proof = helper.rollback_proof(pins)
    state, previous, plan = helper_rollback_plan(home, mode, pins, proof)
    helper.verify_baseline(state, plan, previous, reference, helper_targets, api.SCOPE.read_regular, api.semantic)
    result = api.load_result(state, plan, expected_digest=proof['result_sha256'])
    if result['status'] != 'rolled_back':
        raise ValueError('Helper retry needs a completed rollback')
    runtime = home / '.codex'
    native_only = set(api.read_json(state / 'payload' / api.MACHINE_POLICY).get('native_only_projects', []))
    for name, restored in result['after'].items():
        if helper.changed_configuration(runtime, name, restored, config, api.describe):
            native_only.update(rollback_additions(state, plan, config, helper))
    return native_only


def verify_preserved_aikido(config, home, toolchain):
    servers = config.get('mcp_servers', {})
    aikido = servers.get('aikido') if isinstance(servers, dict) else None
    command = aikido.get('command') if isinstance(aikido, dict) else None
    if not isinstance(command, str) or not Path(command).is_absolute():
        return
    path = Path(command).resolve()
    if not path.is_relative_to(home) or path.parts[-4:] != ('payload', 'codex', 'scripts', 'aikido-mcp.sh'):
        return
    if not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError('Preserved helper Aikido launcher must be executable')
    if api.read_json(path.with_name('.hook-toolchain.json')) != toolchain:
        raise ValueError('Preserved helper Aikido launcher requires its selected hook toolchain')


def helper_package(helper, home, mode, pins, backed_up_reference):
    helper.verify_pins(pins)
    reference, state = helper.reference_state(home, home / '.codex', backed_up_reference, api.SCOPE)
    evidence = helper.read_evidence(state, pins, api.SCOPE)
    plan = helper.completed_plan(evidence, home, mode, state, HELPER_SCHEMA)
    marker = api.sealed_state(state, home, package_digest=plan['package_sha256'], marker_digest=plan['marker_sha256'])
    if marker['mode'] != mode or reference != api.SCOPE.read_regular(state / 'payload/codex/.runtime-source.json'):
        raise ValueError('Helper runtime reference differs from its sealed package')
    helper.verify_capsule(state, plan, marker, api.SCOPE)
    return reference, state, plan, marker


def helper_configuration(home, mode, pins, reference, plan, helper):
    raw = helper.live_config(home / '.codex', pins, api.SCOPE)
    native_only = []
    if 'rollback' in pins:
        helper_targets = plan['other_targets'] | {'scripts': plan['pairs']['scripts']['new'],
                                    '.dots-package.json': plan['pairs']['reference']['new']}
        native_only = verify_helper_rollback(home, mode, pins, reference, helper_targets, raw)
    return raw, native_only


def observed_helper_policy(home, state, raw, pins, native_only, helper):
    runtime = home / '.codex'
    if os.path.lexists(runtime / 'AGENTS.override.md'):
        raise ValueError('Global instruction override needs review before adoption')
    observed = tomllib.loads(raw.decode())
    if 'rollback' not in pins:
        native_only = helper.new_trusted_projects(state, observed, api.SCOPE)
    api.verify_preserved_aikido(observed, home, api.hook_toolchain_snapshot())
    helper.verify_consent(observed, pins)
    return observed, native_only


def checked_helper_overlay(home, mode, pins, *, backed_up_reference=None):
    helper = api.SCOPE._load_sibling('installation_helper')
    reference, state, plan, marker = helper_package(helper, home, mode, pins, backed_up_reference)
    runtime = home / '.codex'
    live = backed_up_reference is None
    check_inodes = live and 'rollback' not in pins
    if live:
        raw, native_only = helper_configuration(home, mode, pins, reference, plan, helper)
    helper.verify_pairs(state, runtime, plan, pins['devices'], check_inodes, helper_record_matches)
    helper.verify_targets(runtime, plan['other_targets'], pins['devices'], check_inodes, helper_record_matches)
    helper.verify_retained(runtime, marker, plan)
    if live:
        return observed_helper_policy(home, state, raw, pins, native_only, helper)


LOCAL_PACKAGE_BINDINGS = {
    'value_0002': 'instructions/compact-prompt.md',
    'value_0070': 'scripts/aikido-mcp.sh',
    'value_0134': 'model-catalogs/oss-local-qwen35.json',
    'value_0137': 'model-catalogs/oss-security-h4rithd-coder.json',
    'value_0142': 'model-catalogs/oss-inspect-gemma4-12b-mlx.json',
}


def previous_machine_reference(home, verified_reference):
    reference = home / '.codex/.dots-package.json'
    if not os.path.lexists(reference):
        if verified_reference is not None:
            raise ValueError('Previous installation reference disappeared during preparation')
        return None
    raw = api.SCOPE.read_regular(reference)
    if verified_reference is not None and raw != verified_reference:
        raise ValueError('Previous installation reference changed during preparation')
    return raw


def installed_machine_policy(home, *, verified_reference=None):
    raw = previous_machine_reference(home, verified_reference)
    if raw is None:
        return None
    state = api.SCOPE.physical(Path(json.loads(raw, object_pairs_hook=api.SCOPE.unique)['state_dir']))
    if state == home or not state.is_relative_to(home) or state.is_relative_to(home / '.codex'):
        raise ValueError('Installation-local policy state leaves its private boundary')
    plan_raw = api.SCOPE.read_regular(state / 'plan.json')
    previous = json.loads(plan_raw, object_pairs_hook=api.SCOPE.unique)
    marker = api.sealed_state(state, home, package_digest=previous['package_digest'])
    files = {row['path']: row['sha256'] for row in marker['files']}
    if api.MACHINE_POLICY not in files:
        return None
    return read_installed_policy(state, files, raw, plan_raw)


def read_installed_policy(state, files, raw, plan_raw):
    def read_pinned(name, limit=None):
        raw = api.SCOPE.read_regular(state / 'payload' / name, limit)
        if hashlib.sha256(raw).hexdigest() != files[name]:
            raise ValueError(f'Predecessor package changed during policy read: {name}')
        return raw

    predecessor = {'reference_sha256': hashlib.sha256(raw).hexdigest(),
                   'plan_sha256': hashlib.sha256(plan_raw).hexdigest()}
    policy = json.loads(read_pinned(api.MACHINE_POLICY, 2 * 1024 * 1024), object_pairs_hook=api.SCOPE.unique) | {'predecessor': predecessor}
    return policy, tomllib.loads(read_pinned('codex/config.toml').decode())


def verify_machine_predecessor(home, context, *, backed_up_reference=None):
    path = api.ROOT / api.MACHINE_POLICY
    if not path.exists():
        return
    predecessor = api.read_json(path)['predecessor']
    if predecessor is None:
        if not (api.ROOT / HELPER_ADOPTION).exists():
            raise ValueError('Installation-local policy lacks a predecessor')
        return
    reference = (api.SCOPE.read_regular(home / '.codex/.dots-package.json')
                 if backed_up_reference is None else backed_up_reference)
    if (hashlib.sha256(reference).hexdigest() != predecessor['reference_sha256']
            or context['before']['.dots-package.json']['sha256'] != predecessor['reference_sha256']):
        raise ValueError('Installation-local policy predecessor reference changed')
    verify_predecessor_plan(home, reference, predecessor)


def verify_predecessor_plan(home, reference, predecessor):
    state = api.SCOPE.physical(Path(json.loads(reference, object_pairs_hook=api.SCOPE.unique)['state_dir']))
    if state == home or not state.is_relative_to(home) or state.is_relative_to(home / '.codex'):
        raise ValueError('Installation-local policy predecessor leaves its private boundary')
    raw = api.SCOPE.read_regular(state / 'plan.json')
    if hashlib.sha256(raw).hexdigest() != predecessor['plan_sha256']:
        raise ValueError('Installation-local policy predecessor plan changed')
    api.sealed_state(state, home, package_digest=json.loads(raw, object_pairs_hook=api.SCOPE.unique)['package_digest'])


def verify_managed_backup(state, name, before):
    if before['kind'] == 'file' or before['kind'] == 'directory' and 'files' in before:
        if api.semantic(api.describe(state / 'backups' / name)) != api.semantic(before):
            raise ValueError('Managed rollback backup changed: ' + name)


def validate_rollback_predecessor(state, plan):
    adoption_path = api.ROOT / FIRST_ADOPTION
    adoption = api.read_json(adoption_path)['proof'] if adoption_path.exists() else {}
    managed = 'previous_plan_sha256' in adoption
    if not managed and not (api.ROOT / api.MACHINE_POLICY).exists():
        return
    raw = api.SCOPE.read_regular(state / 'backups/.dots-package.json')
    if hashlib.sha256(raw).hexdigest() != plan['before']['.dots-package.json']['sha256']:
        raise ValueError('Installation-local predecessor reference backup changed')
    check_rollback_reference(plan, adoption, managed, raw)


def check_rollback_reference(plan, adoption, managed, raw):
    home = Path(plan['home'])
    context = api.SCOPE.context()
    if managed:
        api.managed_adoption_predecessor(home, adoption, backed_up_reference=raw)
    elif (api.ROOT / HELPER_ADOPTION).exists():
        api.checked_helper_overlay(home, context['mode'], api.read_json(api.ROOT / HELPER_ADOPTION),
                               backed_up_reference=raw)
    else:
        verify_machine_predecessor(home, context, backed_up_reference=raw)


def relocate_package_bindings(bindings, home, payload):
    for key, name in LOCAL_PACKAGE_BINDINGS.items():
        current = Path(bindings[key])
        suffix = Path('payload/codex') / name
        if (not current.is_relative_to(home) or '..' in current.parts
                or current.parts[-len(suffix.parts):] != suffix.parts
                or not (payload / 'codex' / name).is_file()):
            raise ValueError('Reviewed package resource binding differs: ' + key)
        bindings[key] = str(payload / 'codex' / name)


def preserve_existing_helper_projects(policy, previous_projects, additions):
    # Native trust for a parent must not revoke existing helper access below it.
    excluded = set(policy.get('native_only_projects', []))
    preserved = copy.deepcopy(policy.get('native_only_project_exceptions', {}))
    for name in additions:
        children = api.SCOPE._load_sibling('installation_machine').helper_children(
            api.SCOPE, Path(name), previous_projects, excluded, preserved)
        if children:
            preserved[name] = sorted(children)
    if preserved:
        policy['native_only_project_exceptions'] = preserved


def add_reviewed_native_projects(policy, previous_projects, additions):
    api.preserve_existing_helper_projects(policy, previous_projects, additions)
    policy['native_only_projects'] = sorted(set(policy.get('native_only_projects', [])) | set(additions))


def previous_machine_selection(machine, compat, previous, upstream, desktop_review, project_review):
    policy, old, expected, desktop = machine.previous_policy(previous, upstream, LOCAL_POLICY_TABLES)
    if desktop_review:
        studio = project_review is not None and 'studio' in project_review
        paths = LOCAL_DESKTOP_PATHS + (STUDIO_DESKTOP_PATHS if studio else ())
        baseline_paths = studio_baseline_preferences(compat)
        machine.update_desktop(compat, old, desktop, desktop_review, studio, paths, baseline_paths)
        policy['desktop'] = list(desktop.values())
    machine.apply_node_change(desktop, expected)
    return policy, expected


def apply_machine_reviews(machine, compat, policy, expected, native_only, project_review, desktop_review):
    policy.pop('project_review', None)
    if 'braid_retirement' in policy and desktop_review and 'observed' in desktop_review:
        policy['braid_retirement'] = api.reviewed_retirement_state(policy['braid_retirement'], desktop_review, compat)
    if native_only:
        policy['native_only_projects'] = sorted(native_only)
    if project_review is not None:
        additions = api.newly_admitted_projects(project_review, expected['projects'])
        add_reviewed_native_projects(policy, expected['projects'], additions)
        machine.apply_review(policy, expected, project_review, desktop_review)


def selected_machine_policy(generated, template, observed, previous, approved,
                            project_review=None, native_only=(), *, desktop_review=None, aikido_launcher=None):
    compat = api.module('local_installation_policy', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    machine = api.SCOPE._load_sibling('installation_machine')
    upstream = machine.upstream_digests(template, LOCAL_POLICY_TABLES)
    if observed is not None:
        policy, expected = machine.observed_policy(compat, observed, upstream, LOCAL_DESKTOP_PATHS, LOCAL_POLICY_TABLES)
    else:
        policy, expected = previous_machine_selection(machine, compat, previous, upstream, desktop_review, project_review)
    apply_machine_reviews(machine, compat, policy, expected, native_only, project_review, desktop_review)
    if project_review and 'runner_successor' in project_review:
        update_runner_tables(expected, approved, compat, policy, project_review)
    if policy.get('runner_policy'):
        generated = runner_network(generated)
    return machine.overlay(generated, policy, expected, approved, aikido_launcher, compat, LOCAL_POLICY_TABLES)


def update_runner_tables(expected, approved, compat, policy, review):
    policy['runner_policy'] = review['runner_successor']
    # Desktop node_repl remains under the normal, separately pinned overlay.
    for name in api.runner_provider_names():
        path = ('mcp_servers', name)
        compat.put(expected, path, compat.get(approved, path))


def runner_network(text):
    compat = api.module('runner_network', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    path = ['permissions', 'workspace-net', 'network', 'domains', 'mcp.eu.tessl.io']
    if compat.get(tomllib.loads(text), tuple(path))['present']:
        raise ValueError('Runner docs permission must be machine-only')
    return compat.overlay(text, [{'path': path, 'after': {'present': True, 'value': 'allow'}}])


def runner_commands(old, servers, home, mode):
    github = servers['github']
    args = github['args']
    if (type(args) is not list or len(args) != 14 or github['env_vars'] != []
            or github['env'] != {'OP_BIOMETRIC_UNLOCK_ENABLED': 'true'}
            or not all(isinstance(v, str) and re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]*', v) for v in (args[1], args[4]))):
        raise ValueError('Unexpected runner GitHub environment')
    selection = ['--account', args[1], 'run', '--environment', args[4]]
    python = ['/usr/bin/python3', '-I', '-S', '-c']
    if args != selection + ['--', *python, args[10], str(home), '/opt/homebrew/bin/github-mcp-server', 'stdio']:
        raise ValueError('Unexpected runner GitHub arguments')
    runner_script(args[10], '62f3a5bfa39e73f186ff3faa969a4e2f229b125e718bbf9c03e1fe481d377bb8', mode)
    runner_headers(old, servers, selection, python, mode)


def runner_script(code, digest, mode):
    if not isinstance(code, str) or hashlib.sha256(code.encode()).hexdigest() != digest:
        if mode != 'rehearsal' or code != 'raise SystemExit(1)':
            raise ValueError('Unreviewed runner launcher implementation')


def runner_headers(old, servers, selection, python, mode):
    prefix = ['/usr/bin/env', 'OP_BIOMETRIC_UNLOCK_ENABLED=true', '/opt/homebrew/bin/op',
              *selection, '--no-masking', '--', *python]
    for name in ('context7', 'linear', 'codex-repo'):
        helper = servers[name]['http_headers_helper']
        parts = shlex.split(helper)
        if (len(parts) != 16 or parts[:-2] != prefix or parts[-1] != old[name]['bearer_token_env_var']
                or shlex.join(parts) != helper):
            raise ValueError('Unexpected runner header helper')
        runner_script(parts[-2], 'c02514d85fff10851f075a6cc8df3ce10228029f98fa462f3917a1caa4262c21', mode)
