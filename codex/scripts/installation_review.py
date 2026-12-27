"""Managed installation review."""
import hashlib
import json
import os
import sys
import tomllib
from pathlib import Path

# Bound by the installer after it authenticates this module.
api = None


def check_historical_source(frozen):
    # Retain only the existing exact historical formatting-review route.
    # Ordinary preparation and recovery require the immutable tree receipt.
    expected = [{key: value for key, value in row.items() if key != 'git_object'}
                for row in api.public_files(api.ROOT)]
    if frozen.get('files') != expected:
        for row in expected:
            prior_digest = api.FORMATTING_REVIEW_BASELINE.get(row['path'])
            if prior_digest:
                row['sha256'] = prior_digest
    if (frozen['root'] != str(api.ROOT)
            or (frozen['files'] != expected
                and api.SCOPE.identity(frozen['files']) not in api.FORMATTING_REVIEW_INVENTORY_DIGESTS)):
        raise ValueError('Source candidate changed; prepare again')


def generated_payload_files(payload):
    generated = {'codex/config.toml', 'codex/projection-map.json', 'codex/requirements.toml',
                 'codex/hooks/hooks.json', 'codex/.public-source.json', 'codex/.runtime-source.json'}
    for name in ('codex/scripts/.hook-toolchain.json', 'codex/.previous-desktop-review.json',
                 'codex/.policy-transition.json', api.HELPER_ADOPTION, api.MACHINE_POLICY):
        if (payload / name).exists():
            generated.add(name)
    if (payload / api.FIRST_ADOPTION).exists():
        generated.add(api.FIRST_ADOPTION)
        generated.update('codex/rules/' + name
                         for name in api.read_json(payload / api.FIRST_ADOPTION)['rule_targets'])
    add_generated_rules(payload, generated)
    return generated


def add_generated_rules(payload, generated):
    generated.update('codex/' + name + '.config.toml' for name in (
        'docs', 'oss-local', 'oss-local-code', 'oss-local-fallback', 'oss-security', 'oss-cloud', 'oss-inspect'))
    generated.update('codex/rules/' + name for name in (
        'automation.rules', 'default.rules', 'foundation.rules', 'guard.rules', 'pr.rules', 'project.rules'))
    # Historical sealed recovery still accounts for the executable selected by its template.
    if b'@BRAID_COMMAND@' in api.SCOPE.read_regular(payload / 'codex/templates/hooks.json'):
        generated.add(api.packaged_braid(payload).relative_to(payload).as_posix())


def check_payload_inventory(payload, frozen, historical):
    generated = generated_payload_files(payload)
    packaged_files = frozen['files'] if historical else api.packaged_source_files(frozen['files'])
    check_public_config(payload, packaged_files, generated)
    actual_files = {row['path'] for row in api.SCOPE.fingerprint(payload)}
    if actual_files != {row['path'] for row in packaged_files} | generated:
        raise ValueError('Packaged file inventory changed')
    if api.read_json(payload / 'codex/.public-source.json') != frozen['files']:
        raise ValueError('Captured public-source inventory changed')
    for row in packaged_files:
        if row['path'] not in generated and hashlib.sha256(api.SCOPE.read_regular(payload / row['path'])).hexdigest() != row['sha256']:
            raise ValueError('Packaged public source changed')


def verified_public_payload(state, *, formatting_review=False):
    """Authenticate the package before importing any of its executable files."""
    frozen = api.read_json(state / 'origin.json')
    if not isinstance(frozen, dict):
        raise ValueError('Source candidate changed; prepare again')
    historical = formatting_review and set(frozen) == {'root', 'files'}
    if historical:
        check_historical_source(frozen)
    elif frozen != api.source_candidate(api.ROOT, frozen.get('revision')):
        raise ValueError('Source candidate changed; prepare again')
    payload = state / 'payload'
    check_payload_inventory(payload, frozen, historical)
    return api.read_json(payload / 'codex/.deployment.json')


def formatting_inspector(args, state):
    pins = (args.plan_digest, args.package_digest, args.expected_config_sha256, args.observed_config_sha256)
    if any(not isinstance(pin, str) or len(pin) != 64 or
           any(char not in '0123456789abcdef' for char in pin) for pin in pins):
        raise ValueError('Formatting review needs exact plan, package, expected and observed pins')
    marker = api.verified_public_payload(state, formatting_review=True)
    if marker['package_digest'] != args.package_digest:
        raise ValueError('Formatting review package pin mismatch')
    # Execute the trusted source implementation, not the historical installer.
    inspector = api.module('formatting_review_source', api.ROOT / 'codex/scripts/install-codex.py')
    inspector.ROOT = state / 'payload'
    inspector.SCOPE.ROOT = inspector.ROOT
    inspector.SCOPE.MARKER = inspector.ROOT / 'codex/.deployment.json'
    return inspector


def formatting_inputs(inspector, state, args, home):
    plan = inspector.load_plan(state, args.plan_digest)
    if plan['expected']['config.toml']['sha256'] != args.expected_config_sha256:
        raise ValueError('Formatting review expected pin mismatch')
    runtime = home / '.codex'
    if inspector.SCOPE.read_regular(runtime / '.dots-package.json') != inspector.SCOPE.read_regular(
            inspector.ROOT / 'codex/.runtime-source.json'):
        raise ValueError('Formatting review is not the active installation')
    paths = [state / name for name in ('origin.json', 'plan.json', 'result.json',
             'payload/codex/.deployment.json', 'backups/config.toml')]
    paths.append(runtime / '.dots-package.json')
    return plan, runtime, paths


def add_prior_evidence(inspector, prior_state, prior, prior_plan, paths):
    paths.extend(prior_state / name for name in (
        'plan.json', 'result.json', 'backups/config.toml',
        'payload/codex/.deployment.json'))
    compat = inspector.module('formatting_prior_desktop',
        inspector.ROOT / 'codex/scripts/desktop_compatibility.py')
    paths.append(compat.review_path(prior_state, prior['review_sha256']))
    prior_files = inspector.SCOPE.fingerprint(prior_state / 'payload')
    prior_marker = inspector.read_json(prior_state / 'payload/codex/.deployment.json')
    if (prior_files != prior_marker['files'] or
            inspector.SCOPE.identity(prior_files) != prior_plan['package_digest']):
        raise ValueError('Formatting review prior package changed')
    return prior_state / 'payload', prior_files


def formatting_chain(inspector, state, home, paths):
    descriptor = inspector.ROOT / 'codex/.previous-desktop-review.json'
    prior_packages = []
    seen = {str(state)}
    while descriptor.exists():
        prior = inspector.read_json(descriptor)
        _, prior_plan, _ = inspector.load_previous_review(prior, home)
        prior_state = Path(prior['state_dir'])
        if str(prior_state) in seen or len(seen) >= 8:
            raise ValueError('Formatting review prior chain is cyclic or too deep')
        seen.add(str(prior_state))
        paths.append(descriptor)
        prior_packages.append(add_prior_evidence(inspector, prior_state, prior, prior_plan, paths))
        descriptor = prior_state / 'payload/codex/.previous-desktop-review.json'
    return prior_packages


def check_formatting_changes(proposal, presentation, args):
    presentation_paths = {('desktop', 'appearanceDarkChromeTheme'),
                          ('desktop', 'appearanceDarkCodeThemeId')}
    unexpected = (any(tuple(row['path']) not in presentation_paths for row in proposal['changes'])
                  if presentation else bool(proposal['changes']))
    if (unexpected or hashlib.sha256(proposal['observed'].encode()).hexdigest()
            != args.observed_config_sha256):
        raise ValueError('Desktop recovery cannot accept unselected changes or different bytes')


def check_formatting_snapshot(inspector, paths, snapshots, files, prior_packages, runtime, plan, managed):
    if ({str(path): inspector.describe(path) for path in paths} != snapshots
            or inspector.SCOPE.fingerprint(inspector.ROOT) != files
            or any(inspector.SCOPE.fingerprint(root) != rows for root, rows in prior_packages)):
        raise ValueError('Formatting review evidence changed during preparation')
    if {name: inspector.describe(runtime / name) for name in plan['before']} != managed:
        raise ValueError('Formatting review managed targets changed during preparation')


def formatting_revalidator(inspector, state, home, args, presentation):
    plan, runtime, paths = formatting_inputs(inspector, state, args, home)
    prior_packages = formatting_chain(inspector, state, home, paths)
    snapshots = {str(path): inspector.describe(path) for path in paths}
    files = inspector.SCOPE.fingerprint(inspector.ROOT)
    managed = {name: inspector.describe(runtime / name) for name in plan['before']}

    def revalidate(proposal):
        check_formatting_changes(proposal, presentation, args)
        api.verified_public_payload(state, formatting_review=True)
        check_formatting_snapshot(inspector, paths, snapshots, files, prior_packages, runtime, plan, managed)
    return revalidate


def prepare_formatting_review(args, state, *, presentation=False):
    """External source recovery proposes a pin; it never accepts or repairs."""
    inspector = formatting_inspector(args, state)
    context = inspector.SCOPE.context()
    home = Path(context['home'])
    with inspector.installation_lock(home):
        revalidate = formatting_revalidator(inspector, state, home, args, presentation)
        previous_scope = sys.modules.get('migration_scope')
        try:
            sys.modules['migration_scope'] = api.module(
                'formatting_package_scope', inspector.ROOT / 'codex/scripts/migration_scope.py')
            return inspector.prepare_desktop_review(state, args.plan_digest, before_write=revalidate)
        finally:
            api.restore_module('migration_scope', previous_scope)


INSTRUCTION_PROMPTS = (
    ('developer_instructions',), ('project_doc_max_bytes',), ('project_doc_fallback_filenames',),
    ('project_root_markers',),
    ('desktop', 'git-commit-instructions'), ('desktop', 'git-pr-instructions'),
    ('desktop', 'git-pr-watch-instructions'),
)


GUIDANCE_METADATA = {
    'codex/templates/guidance-provenance.json', 'codex/templates/reconciliation-provenance.json',
}


def normalize_prompt_delta(before, after, compat):
    prompts_changed = False
    for path in api.INSTRUCTION_PROMPTS:
        prior = compat.get(before, path)
        current = compat.get(after, path)
        if not compat.equal(prior, current):
            if not prior['present'] or not current['present'] or type(prior['value']) is not type(current['value']):
                raise ValueError('Reviewed instruction prompt changed its type or shape')
            prompts_changed = True
            compat.put(after, path, prior)
    return prompts_changed


def instruction_template_changed(root, old, new, template):
    before, after = (tomllib.loads(api.git_output(root, 'show', revision + ':' + template)) for revision in (old, new))
    if after.get('project_doc_fallback_filenames') != ['AGENT.md', 'CONTRIBUTING.md', 'CODESTYLE.md', 'ARCHITECTURE.md', 'ALGORITHM.md']:
        raise ValueError('Reviewed instruction fallback names must preserve canonical order and membership')
    compat = api.module('instruction_prompt_delta', root / 'codex/scripts/desktop_compatibility.py')
    prompts_changed = normalize_prompt_delta(before, after, compat)
    if not compat.equal(before, after):
        raise ValueError('Reviewed revision also changes configuration outside canonical instructions')
    return prompts_changed


def instruction_delta(root, old, new):
    """Admit only guidance changes across the entire installed-to-reviewed delta."""
    changed = set(api.git_output(root, 'diff', '--name-only', '-z', '--no-renames', old, new,
                             '--').split('\0')) - {''}
    template = api.PUBLIC_CONFIG
    documents = {path for path in changed
                 if path == 'codex/AGENTS.md' or path.startswith('codex/instructions/') and path.endswith('.md')}
    if changed - documents - GUIDANCE_METADATA - {template}:
        raise ValueError('Reviewed revision also changes files outside canonical instructions')
    prompts_changed = template in changed and instruction_template_changed(root, old, new, template)
    return bool(documents or prompts_changed)


def verify_instruction_origin(old, files, revision):
    records = api.git_output(api.ROOT, 'ls-tree', '-rz', '--full-tree', old, text=False).split(b'\0')
    expected = sorted(
        f"{'100755' if row['mode'] == 0o755 else '100644'} blob {row['git_object']}\t{row['path']}".encode()
        for row in files)
    if sorted(record for record in records if record) != expected:
        raise ValueError('Installed commit differs from its sealed source inventory')
    if api.git_output(api.ROOT, 'rev-parse', '--verify', 'refs/remotes/origin/main').strip() != revision:
        raise ValueError('Instruction update requires the exact reviewed origin/main tip')
    if api.git_output(api.ROOT, 'remote', 'get-url', 'origin').strip() not in {
            'https://github.com/jscraik/dots', 'https://github.com/jscraik/dots.git', 'git@github.com:jscraik/dots.git'}:
        raise ValueError('Instruction update origin must be the canonical Dots repository')
    api.git_output(api.ROOT, 'merge-base', '--is-ancestor', old, revision)


def instruction_predecessor(home, revision):
    reference = home / '.codex/.dots-package.json'
    state = api.SCOPE.physical(Path(api.read_json(reference)['state_dir']))
    if state == home or not state.is_relative_to(home) or state.is_relative_to(home / '.codex'):
        raise ValueError('Instruction update predecessor leaves its private boundary')
    plan = api.read_json(state / 'plan.json')
    api.sealed_state(state, home, package_digest=plan['package_digest'])
    origin = api.read_json(state / 'origin.json')
    files = api.read_json(state / 'payload/codex/.public-source.json')
    old = origin['revision']
    if not api.git_object_id(old) or files != origin['files']:
        raise ValueError('Installed source origin does not match the sealed package')
    verify_instruction_origin(old, files, revision)
    return old, state


def instruction_relocations(name, old, aikido_launcher):
    model_catalogs = {'oss-local': 'value_0134', 'oss-security': 'value_0137', 'oss-inspect': 'value_0142'}
    relocations = {('mcp_servers', 'aikido', 'command'): 'value_0070'}
    if name == 'config':
        if aikido_launcher is not None:
            old['mcp_servers']['aikido']['command'] = str(aikido_launcher)
        relocations[('experimental_compact_prompt_file',)] = 'value_0002'
    if name in model_catalogs:
        relocations[('model_catalog_json',)] = model_catalogs[name]
    return relocations


def normalize_relocations(old, new, relocations, previous_payload, payload, compat):
    for path, binding in relocations.items():
        relative = 'codex/' + api.LOCAL_PACKAGE_BINDINGS[binding]
        before = {'present': True, 'value': str(previous_payload / relative)}
        after = {'present': True, 'value': str(payload / relative)}
        if compat.equal(compat.get(old, path), before) and compat.equal(compat.get(new, path), after):
            compat.put(new, path, before)


def normalize_studio_catalogs_for_update(old, new, studio_catalogs, compat):
    if studio_catalogs is not None:
        for catalog, selection in studio_catalogs.items():
            prior = old['marketplaces'][catalog]
            if not compat.equal(new['marketplaces'][catalog], prior | selection):
                raise ValueError('Generated Studio marketplace differs from its exact reviewed pin')
            new['marketplaces'][catalog] = prior


def normalize_instruction_config(old, new, compat, studio_catalogs, project_additions, aikido_launcher, runner=None):
    if runner is not None:
        api.runner_rendered(old, new, compat, runner)
    normalize_studio_catalogs_for_update(old, new, studio_catalogs, compat)
    if project_additions:
        old.setdefault('projects', {}).update(
            {path: {'trust_level': 'trusted'} for path in project_additions})
    elif studio_catalogs is None and aikido_launcher is None:
        for path in api.INSTRUCTION_PROMPTS:
            compat.put(new, path, compat.get(old, path))


def normalize_retired_features(previous_payload, name, old, new, compat):
    retired = (('personality',), ('features', 'multi_agent'), ('features', 'personality'),
               ('features', 'realtime_conversation'))
    prior_template = api.read_json(previous_payload / 'codex/templates/policy-bundle.json')[name]
    for key in retired:
        previous_value = compat.get(old, key)
        if not compat.get(new, key)['present'] and compat.equal(
                previous_value, compat.get(prior_template, key)):
            compat.put(old, key, {'present': False})


def normalize_policy_source(old, new, previous_payload, payload):
    key = 'CODEX_POLICY_SOURCE'
    before = old.get('shell_environment_policy', {}).get('set', {})
    after = new.get('shell_environment_policy', {}).get('set', {})
    if key not in before and key in after:
        normalize_source_addition(old, new, api.studio_shared_defaults(payload), payload)
    elif key in before:
        if after.get(key) != str(payload / 'codex') or before[key] != str(previous_payload / 'codex'):
            raise ValueError('Policy source differs from the reviewed package')
        after[key] = before[key]


def rendered_instruction_pair(name, text, previous_payload, payload, compat, aikido_launcher):
    filename = 'config.toml' if name == 'config' else name + '.config.toml'
    old = tomllib.loads(api.SCOPE.read_regular(previous_payload / 'codex' / filename).decode())
    new = tomllib.loads(text)
    if name == 'config':
        normalize_policy_source(old, new, previous_payload, payload)
    relocations = instruction_relocations(name, old, aikido_launcher)
    normalize_relocations(old, new, relocations, previous_payload, payload, compat)
    return old, new


def verify_instruction_policy(generated, previous, payload, *, project_additions=(), studio_catalogs=None,
                              braid_retirement=False, aikido_launcher=None, studio_shared=False, use_shared_pr_instructions=False, runner=None):
    """Block changed private bindings outside the guidance delta."""
    compat = api.module('installed_instruction_delta', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    previous_payload = previous / 'payload'
    for name, text in generated.items():
        old, new = rendered_instruction_pair(name, text, previous_payload, payload, compat, aikido_launcher)
        if name == 'config':
            normalize_instruction_config(old, new, compat, studio_catalogs, project_additions, aikido_launcher, runner)
        if studio_shared and name == 'config':
            normalize_shared_policy(old, new, payload, compat, use_shared_pr_instructions)
        if braid_retirement:
            normalize_retired_features(previous_payload, name, old, new, compat)
        if not compat.equal(old, new):
            raise ValueError('Rendered policy changed beyond reviewed settings')


def same_prompt_file(path, expected):
    try:
        return path.samefile(expected)
    except OSError:
        return False


def selected_compact_prompt(value, package):
    if not isinstance(value, str) or not value.strip():
        return None
    expected = package / 'instructions/compact-prompt.md'
    path = Path(value)
    if not path.is_absolute():
        return None
    if path == expected:
        return path
    if str(path).casefold() == str(expected).casefold() and same_prompt_file(path, expected):
        return path
    return None


def verify_instruction_prompts(canonical, observed, compat, desktop_rows):
    if {'profile', 'profiles'} & observed.keys() or any(
           not compat.equal(compat.get(canonical, path), compat.get(observed, path))
           for path in api.INSTRUCTION_PROMPTS if path[0] != 'desktop'):
        raise ValueError('Live instruction settings differ from reviewed source')
    errors = compat.desktop_instruction_errors(canonical, observed, desktop_rows, api.STUDIO_INSTRUCTION_PATHS)
    if errors:
        raise ValueError('; '.join(errors))


def unchanged_instruction_snapshot(home, args, state):
    descriptor = api.previous_desktop_descriptor(home, args.previous_desktop_review_sha256)
    verified = api.verify_previous(home, descriptor, include_config=True)
    if verified is None:
        raise ValueError('Previous installation reference changed during instruction verification')
    reference, config_snapshot = verified
    if Path(json.loads(reference, object_pairs_hook=api.SCOPE.unique)['state_dir']) != state or config_snapshot is None:
        raise ValueError('Previous installation reference changed during instruction verification')
    return reference, config_snapshot


def check_unchanged_instructions(home, args, state):
    reference, config_snapshot = unchanged_instruction_snapshot(home, args, state)
    compat = api.module('unchanged_instruction_gate', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    machine = api.installed_machine_policy(home, verified_reference=reference)
    if machine is None:
        raise ValueError('Reviewed instruction update requires the pinned full machine installation')
    policy, before = machine
    api.verify_instruction_prompts(before, tomllib.loads(config_snapshot.decode()), compat, policy['desktop'])
    return {'schema_version': 1, 'status': 'unchanged', 'source_revision': args.source_revision}


def bind_instruction_predecessor(home, args, state):
    raw = api.SCOPE.read_regular(state / 'plan.json')
    args.instruction_state = state
    args.instruction_predecessor = {
        'reference_sha256': hashlib.sha256(api.SCOPE.read_regular(home / '.codex/.dots-package.json')).hexdigest(),
        'plan_sha256': hashlib.sha256(raw).hexdigest(),
    }


def prepare_instruction_update(args):
    home = api.SCOPE.target_home(args.home, args.mode)
    api.source_candidate(api.ROOT, args.source_revision)
    with api.installation_lock(home, existing_only=True):
        old, state = instruction_predecessor(home, args.source_revision)
        runtime = home / '.codex'
        if os.path.lexists(runtime / 'AGENTS.override.md'):
            raise ValueError('Global instruction override needs review')
        if not api.instruction_delta(api.ROOT, old, args.source_revision):
            return check_unchanged_instructions(home, args, state)
        bind_instruction_predecessor(home, args, state)
    return api.assemble(args)


def check_public_config(payload, files, generated):
    for row in files:
        if row['path'] != api.PUBLIC_CONFIG:
            continue
        generated.add(api.PACKAGED_PUBLIC_CONFIG)
        if hashlib.sha256(api.SCOPE.read_regular(payload / api.PACKAGED_PUBLIC_CONFIG)).hexdigest() != row['sha256']:
            raise ValueError('Packaged shared config differs from the reviewed Git source')


def normalize_shared_policy(old, new, payload, compat, use_shared_pr_instructions=False):
    shared = api.studio_shared_defaults(payload)
    paths = api.STUDIO_SHARED_PATHS
    if use_shared_pr_instructions:
        paths = (*paths, ('desktop', 'git-pr-instructions'))
    for path in paths:
        if not compat.equal(compat.get(new, path), compat.get(shared, path)):
            raise ValueError('Rendered Studio setting differs from signed shared policy')
        compat.put(new, path, compat.get(old, path))


def normalize_source_addition(old, new, shared, payload):
    key = 'CODEX_POLICY_SOURCE'
    before = old.get('shell_environment_policy', {})
    after = new.get('shell_environment_policy', {})
    if key in before.get('set', {}) or key not in after.get('set', {}):
        return
    allowed = after.get('include_only', [])
    if (after['set'][key] != str(payload / 'codex') or allowed.count(key) != 1
            or allowed != shared['shell_environment_policy']['include_only']
            or [name for name in allowed if name != key] != before.get('include_only')):
        raise ValueError('Unexpected policy source transition')
    del after['set'][key]
    after['include_only'] = before['include_only']


def normalize_runner_paths(expected, actual, previous, payload, compat):
    normalize_policy_source(expected, actual, previous, payload)
    normalize_relocations(expected, actual, instruction_relocations('config', expected, None), previous, payload, compat)
