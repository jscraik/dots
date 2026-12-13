"""Managed installation adoption."""
import ast
import copy
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path

# Bound by the installer after it authenticates this module.
api = None


def previous_desktop_descriptor(home, review_sha):
    if not review_sha:
        return None
    reference = api.read_json(home / '.codex/.dots-package.json')
    previous = api.SCOPE.physical(Path(reference['state_dir']))
    if previous == home or not previous.is_relative_to(home) or previous.is_relative_to(home / '.codex'):
        raise ValueError('Previous Desktop review leaves private state')
    return {'state_dir': str(previous), 'home': str(home),
            'plan_digest': hashlib.sha256(api.SCOPE.read_regular(previous / 'plan.json')).hexdigest(),
            'review_sha256': review_sha}


def native_project_overlap(boundary, root):
    if boundary.is_relative_to(root) or root.is_relative_to(boundary):
        return True
    for ancestor, child in ((root, boundary), (boundary, root)):
        if ancestor.exists() and any(path.exists() and path.samefile(ancestor) for path in (child, *child.parents)):
            return True
    return False


def validate_adoption_rule_inventory(snapshot, pins):
    files = snapshot.get('files', [])
    if (snapshot['kind'] not in {'absent', 'directory'} or snapshot.get('directories')
            or snapshot.get('mode', 0) & 0o022):
        raise ValueError('First adoption requires a flat owned rules directory')
    if (type(pins) is not dict or any(not re.fullmatch(r'[A-Za-z0-9_-]+[.]rules', name)
            for name in pins) or {row['path']: row['sha256'] for row in files} != pins):
        raise ValueError('Local rules differ from the reviewed first-adoption inventory')


def validate_rule_source(raw):
    try:
        expressions = ast.parse(raw.decode()).body
    except SyntaxError as error:
        raise ValueError('First adoption requires syntactically valid local rules') from error
    for expression in expressions:
        call = expression.value if isinstance(expression, ast.Expr) else None
        if (not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name)
                or call.func.id != 'prefix_rule' or call.args
                or any(keyword.arg is None for keyword in call.keywords)):
            raise ValueError('First adoption supports only declarative local prefix rules')
        for keyword in call.keywords:
            ast.literal_eval(keyword.value)


def adoption_rule_sources(runtime, pins):
    rules = runtime / 'rules'
    api.validate_adoption_rule_inventory(api.describe(rules), pins)
    sources = {}
    for name, digest in pins.items():
        raw = api.SCOPE.read_regular(rules / name)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError('Local rule changed while preparing adoption')
        validate_rule_source(raw)
        sources[f'local-adopted-{name}'] = raw
    return sources


def adoption_cli(mode):
    if mode == 'machine':
        cli = Path('/Applications/ChatGPT.app/Contents/Resources/codex-cli/'
                   'CodexCLI.app/Contents/MacOS/codex')
        verify_desktop_signature(cli)
    else:
        cli = Path(os.environ.get('DOTS_CODEX_BIN', ''))
        if not cli.is_absolute() or not cli.is_file() or not os.access(cli, os.X_OK):
            raise ValueError('Rule adoption rehearsal requires an absolute native DOTS_CODEX_BIN')
    return cli


def validate_adopted_rule_set(payload, mode):
    cli = adoption_cli(mode)
    command = [str(cli), 'execpolicy', 'check']
    for rule in sorted((payload / 'codex/rules').glob('*.rules')):
        command.extend(('--rules', str(rule)))
    # The native checker parses the whole set without executing the probe.
    command.extend(('--', '/usr/bin/true'))
    with tempfile.TemporaryDirectory(prefix='dots-adoption-rules-') as isolated:
        env = api.child_environment()
        env.update(HOME=isolated, CODEX_HOME=isolated, TMPDIR=isolated)
        result = subprocess.run(command, env=env, cwd=isolated, capture_output=True,
                                timeout=30, check=False)
    if result.returncode:
        raise ValueError('Native Codex execpolicy rejected the complete staged rule set')


def adoption_records(previous, marker, proof):
    pin = proof['previous_plan_sha256']
    if (not isinstance(pin, str) or not re.fullmatch('[0-9a-f]{64}', pin)
            or not isinstance(proof.get('previous_config'), str)):
        raise ValueError('Managed adoption requires a valid predecessor proof')
    plan = api.load_plan(previous, pin, verified_context=marker, package_root=previous / 'payload')
    result = api.load_result(previous, plan, require_config_evidence=True)
    baseline = proof['previous_config'].encode()
    if (result['status'] != 'applied'
            or hashlib.sha256(baseline).hexdigest() != plan['expected']['config.toml']['sha256']):
        raise ValueError('Managed adoption requires the exact applied configuration baseline')
    return plan, result


def validate_adoption_files(runtime, previous, plan, result, backed_up_reference):
    for name, record in result['after'].items():
        if (backed_up_reference is None and name != 'config.toml'
                and api.semantic(api.describe(runtime / name)) != api.semantic(record)):
            raise ValueError('Managed adoption predecessor changed: ' + name)
    for name, record in plan['before'].items():
        api.verify_managed_backup(previous, name, record)
    if 'staged_config_identity' in result:
        api.verify_reviewed_config_slot(result, plan)


def managed_adoption_predecessor(home, proof, *, backed_up_reference=None):
    """Verify the applied generation, preserving its original rollback evidence."""
    runtime = home / '.codex'
    reference = (api.SCOPE.read_regular(runtime / '.dots-package.json')
                 if backed_up_reference is None else backed_up_reference)
    previous = api.SCOPE.physical(Path(json.loads(reference, object_pairs_hook=api.SCOPE.unique)['state_dir']))
    marker = api.sealed_state(previous, home)
    plan, result = adoption_records(previous, marker, proof)
    validate_adoption_files(runtime, previous, plan, result, backed_up_reference)
    return reference


def validate_adoption_hooks(baseline, observed, compat):
    old_hooks = compat.get(baseline, ('hooks', 'state')).get('value', {})
    new_hooks = compat.get(observed, ('hooks', 'state')).get('value', {})
    if not isinstance(old_hooks, dict) or not isinstance(new_hooks, dict):
        raise ValueError('Managed adoption requires hook consent tables')
    existing = {identity.removeprefix('user:'): row for identity, row in old_hooks.items()}
    for identity, new in new_hooks.items():
        old = existing.get(identity.removeprefix('user:'))
        if old is not None and not (compat.equal(old, new)
                                    or isinstance(old, dict) and compat.equal(old | {'enabled': False}, new)):
            raise ValueError('Managed adoption cannot replace or enable existing hook consent')


def normalize_adoption_projects(baseline, normalized, canonical, compat):
    expected_projects = baseline.get('projects', {})
    actual_projects = normalized.get('projects', {})
    target_projects = tomllib.loads(canonical).get('projects', {})
    if not all(isinstance(projects, dict) for projects in (expected_projects, actual_projects, target_projects)):
        raise ValueError('Managed adoption requires project trust tables')
    additions = actual_projects.keys() - expected_projects.keys()
    if any(not compat.equal(actual_projects[name], {'trust_level': 'trusted'})
           or not compat.equal(target_projects.get(name), actual_projects[name]) for name in additions):
        raise ValueError('Managed adoption requires private bindings for existing local project trust')
    for name in additions:
        del actual_projects[name]


def check_adoption_baseline(normalized, baseline, compat):
    for name in ('mcp_servers', 'plugins', 'desktop', 'projects', 'hooks'):
        if name not in baseline and normalized.get(name) == {}:
            normalized.pop(name)
    if not compat.equal(normalized, baseline):
        raise ValueError('Managed adoption found unrelated live policy drift')


def normalize_adoption_settings(changes, normalized, baseline, proof, compat):
    for row in changes:
        path = tuple(row['path'])
        compat.put(normalized, path, compat.get(baseline, path))
    if proof['retire_legacy_notifier']:
        compat.put(normalized, ('notify',), compat.get(baseline, ('notify',)))


def verify_managed_adoption_config(proof, canonical, observed, changes, compat):
    """Limit the private transition to preserved registrations and existing trust."""
    baseline = tomllib.loads(proof['previous_config'])
    normalized = copy.deepcopy(observed)
    if compat.invalid_presentation(observed):
        raise ValueError('Managed adoption requires valid Desktop presentation preferences')
    for key in compat.DESKTOP_PRESENTATION_VALUES:
        compat.put(normalized, (key,), compat.get(baseline, (key,)))
    validate_adoption_hooks(baseline, observed, compat)
    normalize_adoption_settings(changes, normalized, baseline, proof, compat)
    normalize_adoption_projects(baseline, normalized, canonical, compat)
    check_adoption_baseline(normalized, baseline, compat)


def managed_adoption_rules(runtime, pins):
    records = api.describe(runtime / 'rules')['files']
    installed = {row['path']: row['sha256'] for row in records
                 if row['path'].startswith('local-adopted-')}
    if not installed or installed != pins:
        raise ValueError('Managed adoption requires the exact adopted rule inventory')
    sources = {}
    for name, digest in installed.items():
        raw = api.SCOPE.read_regular(runtime / 'rules' / name)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError('Adopted local rule changed during preparation')
        sources[name] = raw
    return sources


def adoption_proof(args):
    proof = api.read_json(args.first_install_adoption)
    keys = {'source_revision', 'config_sha256', 'hook_manifest_sha256', 'rules',
            'retire_legacy_notifier'}
    managed = type(proof) is dict and 'previous_plan_sha256' in proof
    if managed:
        keys |= {'previous_plan_sha256', 'previous_config'}
    if (type(proof) is not dict or set(proof) != keys or proof['source_revision'] != args.source_revision
            or type(proof['retire_legacy_notifier']) is not bool):
        raise ValueError('First adoption requires an exact reviewed source and input inventory')
    return proof, managed


def validate_adoption_notifier(home, proof, observed):
    notifier = observed.get('notify')
    if notifier is not None or proof['retire_legacy_notifier']:
        expected = home / ('.codex/computer-use/Codex Computer Use.app/Contents/SharedSupport/'
                           'SkyComputerUseClient.app/Contents/MacOS/SkyComputerUseClient')
        if not proof['retire_legacy_notifier'] or notifier != [str(expected), 'turn-ended']:
            raise ValueError('Only the reviewed legacy Desktop notifier may be retired')


def adoption_input(home, runtime, managed, proof):
    if managed:
        managed_adoption_predecessor(home, proof)
    elif os.path.lexists(runtime / '.dots-package.json'):
        raise ValueError('First adoption requires an unmanaged Codex home')
    raw = api.SCOPE.read_regular(runtime / 'config.toml')
    if hashlib.sha256(raw).hexdigest() != proof['config_sha256']:
        raise ValueError('Desktop config differs from the reviewed first-adoption snapshot')
    observed = tomllib.loads(raw.decode())
    validate_adoption_notifier(home, proof, observed)
    return observed


def stage_adoption_rules(payload, sources, mode):
    for name, raw_rule in sources.items():
        target = payload / 'codex/rules' / name
        if target.exists():
            raise ValueError('Local rule target collides with shared policy')
        api.write(target, raw_rule)
    if sources:
        validate_adopted_rule_set(payload, mode)


def write_adoption_review(payload, state, changes, canonical, compat, proof, sources):
    review = {'state_dir': str(state), 'changes': changes, 'canonical': canonical,
              'observed': compat.overlay(canonical, changes)}
    api.write(payload / api.FIRST_ADOPTION, json.dumps({'proof': proof, 'review': review,
          'rule_targets': sorted(sources)}, sort_keys=True).encode())


def first_adoption_payload(args, home, state, payload, canonical, manifest):
    proof, managed = adoption_proof(args)
    runtime = home / '.codex'
    observed = adoption_input(home, runtime, managed, proof)
    changes = api.first_adoption_desktop(args, observed, canonical, runtime, manifest, proof)
    compat = api.module('first_adoption_review_overlay', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    if managed:
        api.verify_managed_adoption_config(proof, canonical, observed, changes, compat)
        sources = managed_adoption_rules(runtime, proof['rules'])
    else:
        sources = adoption_rule_sources(runtime, proof['rules'])
    stage_adoption_rules(payload, sources, args.mode)
    write_adoption_review(payload, state, changes, canonical, compat, proof, sources)


def validate_adoption_setting(path, live, args, runtime, compat):
    compat.validate_desktop_change(path, live)
    if path[0] == 'plugins':
        value = live['value']
        if type(value) is not dict or type(value.get('enabled')) is not bool:
            raise ValueError('Desktop-owned plugin registration needs an explicit enabled boolean')
        if path[1] not in api.LOCAL_DESKTOP_PLUGINS and set(value) != {'enabled'}:
            raise ValueError('First adoption supports only an explicit Desktop plugin toggle')
    if path == ('mcp_servers', 'node_repl'):
        api.validate_first_adoption_launcher(live['value'], args.mode, runtime)
    if path == ('mcp_servers', 'cua_repl'):
        validate_adoption_cua(live, args, compat)


def validate_adoption_cua(live, args, compat):
    app = Path('/Applications/ChatGPT.app')
    launcher = app / 'Contents/MacOS/ChatGPT'
    expected = {'command': str(launcher), 'enabled': False}
    if not compat.equal(live['value'], expected):
        raise ValueError('First adoption requires the disabled Desktop cua_repl registration')
    if args.mode == 'machine':
        verify_desktop_signature(app)


def adoption_consent(runtime, manifest, proof, compat, baseline, observed, changes):
    hook = runtime / 'hooks.json'
    original = api.SCOPE.read_regular(hook) if os.path.lexists(hook) else None
    digest = hashlib.sha256(original).hexdigest() if original is not None else None
    if digest != proof['hook_manifest_sha256']:
        raise ValueError('Hook manifest changed since first-adoption review')
    path = ('hooks', 'state')
    consent = compat.get(observed, path)
    if consent['present']:
        if original != manifest:
            raise ValueError('Existing hook consent requires the identical reviewed hook manifest')
        compat.validate_native_consent(consent['value'], str(hook))
        changes.append({'path': list(path), 'before': compat.get(baseline, path), 'after': consent})


def first_adoption_desktop(args, observed, canonical, runtime, manifest, proof):
    compat = api.module('first_adoption_desktop', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    baseline = tomllib.loads(canonical)
    changes = []
    for path in (*api.LOCAL_DESKTOP_PATHS, ('mcp_servers', 'cua_repl')):
        live = compat.get(observed, path)
        if not live['present']:
            continue
        validate_adoption_setting(path, live, args, runtime, compat)
        changes.append({'path': list(path), 'before': compat.get(baseline, path), 'after': live})
    adoption_consent(runtime, manifest, proof, compat, baseline, observed, changes)
    return changes


def validate_launcher_command(value, binary):
    if (type(value) is not dict or value.get('command') != str(binary) or value.get('args') != []
            or set(value) - {'command', 'args', 'env', 'env_vars', 'startup_timeout_sec'}):
        raise ValueError('First adoption supports only the standard Desktop node_repl launcher')
    if 'startup_timeout_sec' in value:
        timeout = value['startup_timeout_sec']
        if type(timeout) not in {int, float} or (type(timeout) is float and not math.isfinite(timeout)):
            raise ValueError('Desktop startup_timeout_sec must be a finite number')


def launcher_paths(app, runtime, binary):
    resources = app / 'Contents/Resources'
    cua_app = runtime / 'computer-use/Codex Computer Use.app'
    modules = resources / 'cua_node/lib/node_modules'
    local_paths = {'CODEX_HOME': str(runtime), 'SKY_CUA_SERVICE_PATH': str(cua_app),
        'CODEX_CLI_PATH': str(resources / 'codex-cli/CodexCLI.app/Contents/MacOS/codex'),
        'NODE_REPL_NODE_PATH': str(binary.with_name('node')), 'NODE_REPL_NODE_MODULE_DIRS': str(modules),
        'NODE_REPL_TRUSTED_CODE_PATHS': f'{runtime}:{modules}'}
    return local_paths, cua_app


def launcher_environment(value, local_paths):
    env_keys = {'NODE_REPL_NATIVE_PIPE_CONNECT_TIMEOUT_MS', 'BROWSER_USE_AVAILABLE_BACKENDS',
        'BROWSER_USE_TINYSKY_ENABLED', 'NODE_REPL_INSTRUCTIONS_USE_CASE_BROWSER',
        'NODE_REPL_INSTRUCTIONS_USE_CASE_CHROME', 'NODE_REPL_INSTRUCTIONS_USE_CASE_COMPUTER_USE',
        'BROWSER_USE_CODEX_APP_BUILD_FLAVOR', 'BROWSER_USE_CODEX_APP_VERSION',
        'NODE_REPL_TRUSTED_SERVICES', 'NODE_REPL_LAZY_TRUSTED_WORKER'}
    inherited = {'BROWSER_USE_ACCESS_EXECUTOR_ID', 'BROWSER_USE_ACCESS_PIPE_PATH',
        'BROWSER_USE_ACCESS_VERIFYING_IDENTITY', 'CODEX_APP_RUNTIME_CLI_PATH'}
    env, env_vars = value.get('env', {}), value.get('env_vars', [])
    if (type(env) is not dict or set(env) - env_keys - local_paths.keys()
            or any(type(item) is not str or key in local_paths and item != local_paths[key]
                   for key, item in env.items()) or type(env_vars) is not list
            or any(type(key) is not str or key not in inherited for key in env_vars)):
        raise ValueError('First adoption requires the supported local Desktop launcher environment')
    return env


def validate_first_adoption_launcher(value, mode, runtime):
    app = Path('/Applications/ChatGPT.app')
    binary = app / 'Contents/Resources/cua_node/bin/node_repl'
    validate_launcher_command(value, binary)
    local_paths, cua_app = launcher_paths(app, runtime, binary)
    env = launcher_environment(value, local_paths)
    if mode == 'machine':
        targets = (app, binary, cua_app) if 'SKY_CUA_SERVICE_PATH' in env else (app, binary)
        for target in targets:
            verify_desktop_signature(target)


def verify_desktop_signature(target):
    result = subprocess.run(['/usr/bin/codesign', '--verify', '--strict',
        '-R=anchor apple generic and certificate leaf[subject.OU] = "2DC432GLL2"', str(target)],
        env=api.child_environment(), capture_output=True, check=False, timeout=30)
    if result.returncode:
        raise ValueError('First adoption requires a signed Desktop executable: ' + target.name)
