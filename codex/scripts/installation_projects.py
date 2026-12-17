"""Managed installation projects."""
import copy
import hashlib
import json
import os
import re
import stat
import subprocess
import tomllib
from pathlib import Path

# Bound by the installer after it authenticates this module.
api = None


def bundled_plugin_names(document):
    entries = document.get('plugins')
    if not isinstance(entries, list) or any(type(row) is not dict or type(row.get('name')) is not str
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', row['name']) for row in entries):
        raise ValueError('Invalid bundled catalog plugin inventory')
    names = {row['name'] for row in entries}
    if len(names) != len(entries):
        raise ValueError('Duplicate bundled catalog plugin')
    return names


def bundled_catalog_entries(root):
    entries = {}
    for path in (root, *root.rglob('*')):
        info = path.lstat()
        relative = path.relative_to(root).as_posix()
        entry = {'mode': stat.S_IMODE(info.st_mode)}
        if stat.S_ISREG(info.st_mode):
            entry['sha256'] = hashlib.sha256(api.SCOPE.read_regular(path)).hexdigest()
        elif not stat.S_ISDIR(info.st_mode):
            raise ValueError('Desktop marketplace contains a link or special file')
        entries[relative] = entry
    return entries


def verify_bundled_projection(signed, cache):
    manifest = '.agents/plugins/marketplace.json'
    before, after = (api.read_json(root / manifest) for root in (signed, cache))
    allowed, selected = bundled_plugin_names(before), bundled_plugin_names(after)
    omitted = allowed - selected
    if omitted - {'deep-research', 'plan'}:
        raise ValueError('Desktop cache omits an unreviewed signed plugin')
    filtered = [row for row in before['plugins'] if row['name'] in selected]
    if json.dumps(after, sort_keys=True) != json.dumps(before | {'plugins': filtered}, sort_keys=True):
        raise ValueError('Desktop cache changes signed marketplace plugin declarations')
    compare_catalog_files(signed, cache, omitted, manifest)


def compare_catalog_files(signed, cache, omitted, manifest):
    removed = {f'plugins/{name}' for name in omitted}
    expected, actual = (bundled_catalog_entries(root) for root in (signed, cache))
    prefixes = tuple(path + '/' for path in removed)
    expected = {path: row for path, row in expected.items() if path not in removed and not path.startswith(prefixes)}
    ignore_bundled_metadata(expected, actual, signed, cache, manifest)
    if actual != expected:
        raise ValueError('Desktop cache changes signed marketplace files or modes')


def ignore_bundled_metadata(expected, actual, signed, cache, manifest):
    if '.bundle-id' not in actual:
        expected.pop('.bundle-id', None)
    generated = actual.pop('.materialization-key', None)
    if generated is not None and ('sha256' not in generated or generated['mode'] & 0o111):
        raise ValueError('Desktop materialization metadata must be non-executable')
    if actual[manifest]['mode'] != expected[manifest]['mode']:
        raise ValueError('Desktop marketplace manifest mode differs from signed source')
    actual[manifest] = expected[manifest]
    check_visualization(expected, actual, signed, cache)


def check_visualization(expected, actual, signed, cache):
    visualize = 'plugins/visualize/.codex-plugin/plugin.json'
    if visualize in expected and visualize in actual and expected[visualize] != actual[visualize]:
        original, projected = (api.read_json(root / visualize) for root in (signed, cache))
        allowed = original | {'bundledContentVariant': 'live-disabled'}
        if (actual[visualize]['mode'] == expected[visualize]['mode']
                and json.dumps(projected, sort_keys=True) == json.dumps(allowed, sort_keys=True)):
            actual[visualize] = expected[visualize]


def verify_studio_bundled_catalog(home, revision):
    """Verify the pinned cache against the signed app or its filtered projection."""
    identity = api.module('studio_bundled_catalog', api.ROOT / 'codex/scripts/marketplace_identity.py')
    cache = home / api.NATIVE_BUNDLED_CATALOG
    before = identity.marketplace_tree_revision(api.SIGNED_BUNDLED_CATALOG)
    verify_app_signature()
    cached = identity.verify_marketplace_revision(cache, revision)
    if before != revision:
        verify_bundled_projection(api.SIGNED_BUNDLED_CATALOG, cache)
    if identity.marketplace_tree_revision(api.SIGNED_BUNDLED_CATALOG) != before:
        raise ValueError('Signed Studio bundled catalog changed during verification')
    if identity.verify_marketplace_revision(cache, revision) != cached:
        raise ValueError('Desktop bundled marketplace changed during verification')


def verify_app_signature():
    result = subprocess.run([
        '/usr/bin/codesign', '--verify', '--strict',
        '-R=anchor apple generic and certificate leaf[subject.OU] = "2DC432GLL2" and identifier "com.openai.codex"',
        api.SIGNED_BUNDLED_CATALOG.parents[3],
    ], capture_output=True, check=False, timeout=30)
    if result.returncode:
        raise ValueError('Studio bundled marketplace requires a verified signed ChatGPT app')


def manifest_identities(manifest):
    return {
        (re.sub(r'(?<!^)(?=[A-Z])', '_', event).lower(), group_index, hook_index):
        (group.get('matcher'), hook)
        for event, groups in manifest['hooks'].items() for group_index, group in enumerate(groups)
        for hook_index, hook in enumerate(group['hooks'])
    }


def validate_braid_retirement(home, sealed_manifest, proof, observed, compat):
    if type(proof) is not dict or set(proof) != {'hooks_state', 'notify'}:
        raise ValueError('Braid retirement requires exact hook state and notifier selections')
    old = api.read_json(sealed_manifest)
    new = api.read_json(api.ROOT / 'codex/templates/hooks.json')
    publisher = api.module('retired_braid_contract', api.ROOT / 'codex/scripts/project-codex-hooks.py')
    old_ids, new_ids = api.manifest_identities(old), api.manifest_identities(new)
    if (len(old_ids) - len(new_ids) != 15 or publisher.without_braid(old, home=home) != new
            or any(old_ids.get(key) != value for key, value in new_ids.items())):
        raise ValueError('Retirement must remove only Braid and keep every core hook identity')
    machine = api.SCOPE._load_sibling('installation_machine')
    machine.validate_retirement_states(proof, observed, compat, str(home / '.codex/hooks.json'), old_ids)
    notifier = proof['notify']
    if not compat.equal(observed.get('notify'), notifier) or not machine.is_legacy_notifier(notifier):
        raise ValueError('Studio retirement must retain the exact existing notifier')


def active_studio_hooks(home, predecessor):
    previous_hooks = api.manifest_identities(predecessor)
    candidate_hooks = api.manifest_identities(api.read_json(api.ROOT / 'codex/templates/hooks.json'))
    source = str(home / '.codex/hooks.json')
    active = {f'{prefix}{source}:{identity[0]}:{identity[1]}:{identity[2]}'
              for identity, definition in previous_hooks.items() if candidate_hooks.get(identity) == definition
              for prefix in ('', 'user:')}
    return active, source


def studio_reviewed_hook_toggles(home, installed, observed, retirement, compat, predecessor):
    path = ('hooks', 'state')
    before = compat.get(installed, path)
    after = compat.get(observed, path)
    if not compat.equal(before, api.retirement_state_value(retirement)):
        raise ValueError('Studio trust review must start from the pinned hook consent')
    if compat.equal(before, after) or compat.consent_removals(before.get('value'), after.get('value')):
        return after
    old, new = before.get('value'), after.get('value')
    if type(old) is not dict or type(new) is not dict or old.keys() != new.keys():
        raise ValueError('Studio trust review cannot add or remove hook consent')
    active, source = active_studio_hooks(home, predecessor)
    api.SCOPE._load_sibling('installation_machine').validate_toggles(old, new, active, source, compat)
    return after


def normalize_studio_catalogs(expected, observed, normalized, catalogs, home, mode, compat, machine):
    if type(catalogs) is not dict or set(catalogs) != set(api.STUDIO_CATALOGS):
        raise ValueError('Studio review requires both marketplace pins')
    for name, selection in catalogs.items():
        source = machine.catalog_source(selection)
        before = expected.get('marketplaces', {}).get(name)
        live = observed.get('marketplaces', {}).get(name)
        machine.validate_catalog_metadata(selection, source, before, live, compat)
        machine.validate_catalog_location(name, source, selection, live, home, mode, api.NATIVE_BUNDLED_CATALOG)
        normalized['marketplaces'][name] = before


def studio_config_delta(expected, observed, studio, home, *, mode, retired=False):
    """Validate the exact, bounded Desktop half of a combined trust review."""
    machine = api.SCOPE._load_sibling('installation_machine')
    machine.validate_studio_selection(studio)
    compat = api.module('studio_desktop_delta', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    normalized = copy.deepcopy(observed)
    machine.normalize_studio_hooks(expected, normalized, studio, retired, compat)
    normalize_studio_catalogs(expected, observed, normalized, studio['catalogs'], home, mode, compat, machine)
    if studio.get('reconcile_shared_defaults'):
        api.reconcile_studio_shared(expected, normalized, api.studio_shared_defaults(api.ROOT), compat)
    changes = machine.studio_changes(expected, normalized, compat, api.STUDIO_DESKTOP_PATHS, api.STUDIO_NODE_ENV, home)
    if ([row['path'] for row in changes] != studio['desktop_paths']
            or not compat.equal(expected, normalized)):
        raise ValueError('Studio config differs from the exact selected Desktop and trust changes')
    return changes


def readiness_checkout(home, value, label):
    if (type(value) is not dict or set(value) != {'path', 'repository'}
            or type(value['path']) is not str or type(value['repository']) is not str
            or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', value['repository'])
            or any(part in {'.', '..'} for part in value['repository'].split('/'))):
        raise ValueError(f'{label} requires one checkout path and GitHub repository')
    path = Path(value['path'])
    if (not path.is_absolute() or path == home or not path.is_relative_to(home)
            or path.is_relative_to(home / '.codex') or not path.is_dir()
            or str(api.SCOPE.physical(path)) != value['path'] or not api.SCOPE.physical(path / '.git').is_dir()):
        raise ValueError(f'{label} requires one canonical home Git checkout')
    return path


def validate_exact_readiness_project(home, value, projects, policy, *, label):
    path = readiness_checkout(home, value, label)
    trusted = api.SCOPE.trusted_project_roots({'projects': projects})
    excluded = api.SCOPE.native_only_exclusions(policy.get('native_only_projects', []),
        policy.get('native_only_project_exceptions', {}), requested=path, resolved=path)
    if (not any(path.is_relative_to(root) and path.is_relative_to(root.resolve()) and root != home
                for root in trusted) or not api.SCOPE.path_under_native_only_root(path, path, excluded)):
        raise ValueError(f'{label} requires an existing native-only trusted checkout')


def validate_hook_event_directory(data, value, projects, policy):
    home = Path(data['home'])
    if type(value) is not str:
        raise ValueError('Hook event review must name one canonical checkout')
    path = Path(value)
    if (not path.is_absolute() or path == home or not path.is_relative_to(home)
            or str(api.SCOPE.physical(path)) != value or not api.SCOPE.physical(path / '.git').is_dir()):
        raise ValueError('Hook event review must name one canonical checkout')
    api.SCOPE.require_workspace_event_path(path, data)
    api.SCOPE.trusted_project_event_stat(path)
    excluded = api.SCOPE.native_only_exclusions(policy.get('native_only_projects', []),
        policy.get('native_only_project_exceptions', {}), requested=path, resolved=path)
    if (path not in api.SCOPE.trusted_project_roots({'projects': projects})
            or not api.SCOPE.path_under_native_only_root(path, path, excluded)):
        raise ValueError('Hook event review requires an existing exact native-only trust entry')


def validate_aikido_migration(home, proof, plan, observed):
    migration = proof['aikido_launcher']
    keys = {'legacy_command', 'previous_toolchain_sha256', 'toolchain_sha256'}
    if (type(migration) is not dict or set(migration) != keys
            or any(type(value) is not str for value in migration.values())
            or proof['additional_projects'] or 'reviewed_source_tree' not in proof
            or {'studio', 'create_readiness_project', 'body_repair_project',
                'hosted_readiness_project', 'hook_event_directory'} & proof.keys()):
        raise ValueError('Aikido requires an isolated reviewed launcher migration')
    if migration['previous_toolchain_sha256'] != plan['hook_toolchain']['payload_sha256']:
        raise ValueError('Aikido migration predecessor toolchain changed')
    validate_legacy_aikido(home, observed.get('mcp_servers', {}).get('aikido'), migration['legacy_command'])


def validate_legacy_aikido(home, registration, command):
    if type(registration) is not dict or registration.get('command') != command:
        raise ValueError('Aikido migration requires the exact installed legacy command')
    canonical = home / 'Dev/configs/codex/scripts/aikido-mcp.sh'
    if (str(canonical).casefold() != command.casefold()
            or set(registration) - {'command', 'args', 'enabled', 'required', 'startup_timeout_sec'}
            or registration.get('args', []) != [] or registration.get('enabled', True) is not True):
        raise ValueError('Aikido registration is outside the supported legacy shape')


def verify_aikido_toolchain(review, toolchain, *, rollback=False):
    if review['toolchain_sha256'] != toolchain['payload_sha256']:
        raise ValueError('Aikido migration does not bind the selected toolchain')
    validator = api.ROOT / 'codex/scripts/validate-hook-toolchain.py'
    operation = '--aikido-rollback' if rollback else '--aikido-transition'
    result = subprocess.run(['/usr/bin/python3', '-I', '-S', '-B', str(validator), operation,
                             review['previous_toolchain_sha256'], review['toolchain_sha256']],
                            env=api.child_environment(), capture_output=True, timeout=90, check=False)
    if result.returncode:
        raise ValueError('Protected toolchain failed the Aikido-only inventory and provider checks')


def validate_project_proof(proof, reference):
    pins = {'reference_sha256', 'plan_sha256', 'observed_config_sha256', 'bindings_sha256'}
    if (type(proof) is not dict
            or 'studio' in proof and type(proof['studio']) is not dict
            or set(proof) - {'failed_snapshot_sha256', 'reviewed_source_tree', 'studio', 'create_readiness_project',
                             'body_repair_project', 'hosted_readiness_project', 'hook_event_directory',
                             'aikido_launcher'} != pins | {'baseline_config', 'additional_projects', 'source_revision'}
            or any(type(proof[key]) is not str or not re.fullmatch('[0-9a-f]{64}', proof[key]) for key in pins)
            or not api.git_object_id(proof['source_revision'])
            or 'reviewed_source_tree' in proof and not api.git_object_id(proof['reviewed_source_tree'])
            or type(proof['baseline_config']) is not str
            or hashlib.sha256(reference).hexdigest() != proof['reference_sha256']):
        raise ValueError('Invalid reviewed project trust proof or changed package reference')


def reviewed_workspaces(proof, home):
    additions = proof['additional_projects']
    if (type(additions) is not list
            or (not additions and not {'studio', 'create_readiness_project', 'body_repair_project',
                                       'hosted_readiness_project', 'hook_event_directory',
                                       'aikido_launcher'} & proof.keys())
            or any(type(name) is not str for name in additions)
            or len(additions) != len(set(additions))):
        raise ValueError('Reviewed project additions must be explicit and unique')
    return canonical_workspaces(home, additions)


def canonical_workspaces(home, additions):
    private_runtime = home / '.codex'
    workspace_paths = []
    for name in additions:
        path = api.SCOPE.physical(Path(name))
        if (str(path) != name or not path.is_dir() or not path.is_relative_to(home)
                or path.samefile(home) or any(part.samefile(private_runtime) for part in (path, *path.parents))):
            raise ValueError('Reviewed project trust must name an existing canonical home workspace')
        workspace_paths.append(path)
    return workspace_paths


def reviewed_project_predecessor(state, home, proof):
    package = state / 'payload'
    marker = api.sealed_state(state, home)
    if not (package / api.MACHINE_POLICY).is_file():
        raise ValueError('Reviewed project trust requires an installation-local predecessor')
    plan = api.load_plan(state, proof['plan_sha256'], verified_context=marker, package_root=package)
    result = api.load_result(state, plan)
    return marker, plan, result


def reviewed_config_pair(home, proof, plan):
    baseline = proof['baseline_config'].encode()
    if hashlib.sha256(baseline).hexdigest() != plan['expected']['config.toml']['sha256']:
        raise ValueError('Reviewed project trust baseline differs from the sealed predecessor')
    observed = api.SCOPE.read_regular(home / '.codex/config.toml', 2 * 1024 * 1024)
    if hashlib.sha256(observed).hexdigest() != proof['observed_config_sha256']:
        raise ValueError('Reviewed project trust config changed')
    if type(tomllib.loads(observed.decode()).get('desktop', {}).get('microphoneInputDeviceId', '')) is not str:
        raise ValueError('Studio microphone selection must be a device identifier')
    expected = tomllib.loads(baseline.decode())
    return expected, observed


def validate_project_entries(home, expected, proof, package):
    additions = proof['additional_projects']
    projects = expected.setdefault('projects', {})
    if not isinstance(projects, dict) or any(name in projects for name in additions):
        raise ValueError('Reviewed project trust cannot replace an existing entry')
    for key, label in (('create_readiness_project', 'Create readiness'), ('body_repair_project', 'Body repair'),
                       ('hosted_readiness_project', 'Hosted readiness')):
        if key in proof:
            for entry in api.SCOPE._load_sibling('deployment_repository').readiness_entries(proof[key], key):
                validate_exact_readiness_project(home, entry, projects,
                                                 api.read_json(package / api.MACHINE_POLICY), label=label)
    return projects


def reject_workspace_aliases(projects, workspace_paths, proof):
    old_workspaces = [Path(name) for name in projects if Path(name).is_absolute() and Path(name).is_dir()]
    for path in workspace_paths:
        aliases = [existing for existing in old_workspaces if path.samefile(existing)]
        if aliases and not (proof.get('studio', {}).get('reconcile_shared_defaults') is True
                and all(api.case_variant_of_trusted_project(path, existing, projects) for existing in aliases)):
            raise ValueError('Reviewed project trust cannot replace or alias an existing entry')
        old_workspaces.append(path)


def apply_project_entries(home, expected, proof, package, marker, workspace_paths):
    projects = validate_project_entries(home, expected, proof, package)
    reject_workspace_aliases(projects, workspace_paths, proof)
    additions = proof['additional_projects']
    if 'hook_event_directory' in proof:
        policy = api.read_json(package / api.MACHINE_POLICY)
        api.add_reviewed_native_projects(policy, projects, api.newly_admitted_projects(proof, projects))
        selected_projects = projects | {name: {'trust_level': 'trusted'} for name in additions}
        api.validate_hook_event_directory(marker, proof['hook_event_directory'], selected_projects, policy)
    projects.update({name: {'trust_level': 'trusted'} for name in additions})


def retained_studio_consent(home, proof, reference, package, expected, observed_config, compat):
    studio = proof['studio']
    pinned = api.installed_machine_policy(home, verified_reference=reference)
    if pinned is None:
        raise ValueError('Studio trust review requires pinned installation-local policy')
    retirement = pinned[0].get('braid_retirement')
    if isinstance(studio, dict) and 'braid_retirement' in studio:
        if 'reviewed_source_tree' not in proof:
            raise ValueError('Braid retirement requires a separately reviewed replacement tree')
        validate_braid_retirement(home, package / 'codex/hooks/hooks.json',
                                  studio['braid_retirement'], observed_config, compat)
    elif retirement is not None:
        predecessor = api.read_json(package / 'codex/templates/hooks.json')
        return api.studio_reviewed_hook_toggles(home, expected, observed_config, retirement, compat, predecessor)
    return None


def project_desktop_delta(home, reference, proof, package, marker, expected, observed, plan):
    compat = api.module('reviewed_project_comparison', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    observed_config = tomllib.loads(observed.decode())
    if 'aikido_launcher' in proof:
        api.validate_aikido_migration(home, proof, plan, observed_config)
    changes = []
    retained_hook_state = None
    if 'studio' in proof:
        retained_hook_state = retained_studio_consent(home, proof, reference, package, expected, observed_config, compat)
        changes = studio_config_delta(expected, observed_config, proof['studio'], home, mode=marker['mode'],
                                      retired=retained_hook_state is not None)
    elif not compat.equal(expected, observed_config):
        raise ValueError('Runtime changes exceed the reviewed project additions')
    return changes, retained_hook_state


def reviewed_project_config(home, state, reference, proof):
    validate_project_proof(proof, reference)
    workspace_paths = reviewed_workspaces(proof, home)
    package = state / 'payload'
    marker, plan, result = reviewed_project_predecessor(state, home, proof)
    expected, observed = reviewed_config_pair(home, proof, plan)
    apply_project_entries(home, expected, proof, package, marker, workspace_paths)
    changes, retained_hook_state = project_desktop_delta(home, reference, proof, package, marker, expected, observed, plan)
    return plan, result, {'sha256': proof['observed_config_sha256'], 'size': len(observed)}, changes, retained_hook_state


def previous_state(reference_bytes):
    data = json.loads(reference_bytes, object_pairs_hook=api.SCOPE.unique)
    if not isinstance(data, dict) or set(data) != {'schema_version', 'state_dir'} or data['schema_version'] != 1:
        raise ValueError('Invalid previous installation reference')
    return api.SCOPE.physical(Path(data['state_dir']))


def check_previous_boundary(home, previous, descriptor):
    if descriptor and descriptor['state_dir'] != str(previous):
        raise ValueError('Previous installation reference changed')
    if previous == home or not previous.is_relative_to(home) or previous.is_relative_to(home / '.codex'):
        raise ValueError('Previous installation state leaves its private boundary')
    if os.path.lexists(previous / api.HOOK_RELEASE_PLAN):
        raise ValueError('Roll back the active hook release with its plan digest before a full installation update')


def check_previous_result(home, plan, result):
    if (plan.get('home') != str(home) or result.get('status') != 'applied'
            or set(result.get('after', {})) != set(plan.get('expected', {}))):
        raise ValueError('Previous installation is incomplete')


def previous_records(home, previous, reference_bytes, descriptor, project_review):
    review = reviewed_config = None
    check_previous_boundary(home, previous, descriptor)
    if descriptor:
        review, plan, result = api.load_previous_review(descriptor, home)
    if project_review is not None:
        plan, result, reviewed_config, _, _ = reviewed_project_config(home, previous, reference_bytes, project_review)
    elif not descriptor:
        plan = api.read_json(previous / 'plan.json')
        result = api.read_json(previous / 'result.json')
    if project_review and 'failed_snapshot_sha256' in project_review:
        after = api.recovered_snapshot(previous, home, plan, result, project_review)
        return plan, after, review, reviewed_config
    check_previous_result(home, plan, result)
    return plan, result['after'], review, reviewed_config


def previous_expected(name, record, review, reviewed_config):
    if name != 'config.toml':
        return record
    if reviewed_config is not None:
        return record | reviewed_config
    if review:
        observed = review['observed'].encode()
        return dict(record, sha256=hashlib.sha256(observed).hexdigest(), size=len(observed))
    return record


def check_previous_files(home, records, read_config):
    plan, after, review, reviewed_config = records
    for name, record in after.items():
        if Path(name).name != name or name in {'.', '..'}:
            raise ValueError('Invalid previous managed path')
        expected = previous_expected(name, record, review, reviewed_config)
        path = home / '.codex' / name
        actual = (api.describe(path, read_file=read_config) if name == 'config.toml' and read_config
                  else api.describe(path))
        if not api.same(record, plan['expected'][name]) or api.semantic(actual) != api.semantic(expected):
            raise ValueError('Runtime drift must be reviewed before update')


def previous_config_snapshot(home, records):
    config_snapshot = None

    def read_config(path):
        nonlocal config_snapshot
        config_snapshot = api.SCOPE.read_regular(path)
        return config_snapshot

    check_previous_files(home, records, read_config)
    return config_snapshot


def verify_previous(home, descriptor=None, *, project_review=None, include_config=False):
    """Refuse automatic promotion of changed runtime bytes into an update."""
    reference = home / '.codex/.dots-package.json'
    if not os.path.lexists(reference):
        if descriptor or project_review is not None:
            raise ValueError('Previous installation reference disappeared')
        return
    reference_bytes = api.SCOPE.read_regular(reference)
    previous = previous_state(reference_bytes)
    records = previous_records(home, previous, reference_bytes, descriptor, project_review)
    if include_config:
        return reference_bytes, previous_config_snapshot(home, records)
    check_previous_files(home, records, None)
    return reference_bytes
