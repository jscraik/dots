"""Managed installation assembly."""
import hashlib
import json
import os
import subprocess
import tomllib
from pathlib import Path
from typing import NamedTuple

# Bound by the installer after it authenticates this module.
api = None


class AssemblyTarget(NamedTuple):
    home: Path
    state: Path
    toolchain: dict
    policy_update: bool

    @property
    def payload(self):
        return self.state / 'payload'


class AssemblyReview(NamedTuple):
    adoption: dict | None
    project_review: dict | None
    observed: dict | None
    native_only: list
    transition: dict | None
    previous_descriptor: dict | None


class AssemblySource(NamedTuple):
    source: dict
    local_policy: tuple | None
    previous: Path | None
    previous_marker: dict | None
    reference: bytes | None
    aikido_review: dict | None


def assembly_target(args, policy_update):
    toolchain = api.hook_toolchain_snapshot()
    home = api.SCOPE.target_home(args.home, args.mode)
    state = api.SCOPE.physical(args.state_dir)
    if (not state.is_relative_to(home) or state == home
            or state.is_relative_to(home / '.codex') or state.is_relative_to(api.ROOT)
            or api.ROOT.is_relative_to(state)):
        raise ValueError('Use a fresh private state directory outside Codex and the source')
    api.SCOPE.physical(home / '.codex')
    if not (home / '.codex').is_dir() or state.exists():
        raise ValueError('An existing Codex home and a fresh installation state are required')
    return AssemblyTarget(home, state, toolchain, policy_update)


def assembly_evidence(args):
    adoption_path = getattr(args, 'helper_adoption', None)
    adoption = api.read_json(adoption_path) if adoption_path is not None else None
    if adoption_path is not None and adoption is None:
        raise ValueError('Helper adoption evidence must be a JSON object')
    project_path = getattr(args, 'reviewed_project_trust', None)
    project_review = api.read_json(project_path) if project_path is not None else None
    if project_path is not None and project_review is None:
        raise ValueError('Reviewed project trust evidence must be a JSON object')
    if project_review is not None and (not isinstance(project_review, dict)
            or project_review.get('source_revision') != args.source_revision):
        raise ValueError('Reviewed project trust must pin the exact source revision')
    api.runner_review(project_review, getattr(args, 'runner_successor_sha256', None))
    return adoption, project_review


def assembly_transition(args, target):
    home = target.home
    if args.previous_desktop_review_sha256:
        raise ValueError('Policy transition cannot also select an ordinary Desktop review')
    generator = api.module('transition_generator', api.ROOT / 'scripts/generate-codex-policy.py')
    binding_bytes = api.SCOPE.read_regular(args.bindings)
    preview = generator.render(args.bindings)
    # Bind the future package path before hashing, without reading an unstaged payload.
    config = tomllib.loads(preview['config'])
    generator.bind_policy_source({'config': config}, target.payload / api.PACKAGED_PUBLIC_CONFIG)
    preview['config'] = generator.toml_document(config)
    if api.SCOPE.read_regular(args.bindings) != binding_bytes:
        raise ValueError('Private policy bindings changed during generation')
    with api.installation_lock(home):
        return api.build_policy_transition(args, home, preview, binding_bytes)


def assembly_review(args, target):
    adoption, project_review = assembly_evidence(args)
    home = target.home
    previous_descriptor = None
    transition = None
    observed, native_only = None, []
    if adoption is not None:
        with api.installation_lock(home):
            observed, native_only = api.checked_helper_overlay(home, args.mode, adoption)
    elif target.policy_update:
        transition = assembly_transition(args, target)
        previous_descriptor = transition['previous']['overlay']
    elif args.previous_desktop_review_sha256:
        previous_descriptor = api.previous_desktop_descriptor(home, args.previous_desktop_review_sha256)
    return AssemblyReview(adoption, project_review, observed, native_only, transition, previous_descriptor)


def assembly_predecessor(args, home, review):
    adoption, project_review = review.adoption, review.project_review
    transition, previous_descriptor = review.transition, review.previous_descriptor
    verified_reference = None
    adoption_file = getattr(args, 'first_install_adoption', None)
    adoption_proof = api.read_json(adoption_file) if adoption_file else {}
    if isinstance(adoption_proof, dict) and 'previous_plan_sha256' in adoption_proof:
        verified_reference = api.managed_adoption_predecessor(home, adoption_proof)
    elif not transition and adoption is None:
        verified_reference = api.verify_previous(home, previous_descriptor, project_review=project_review)
    local_policy = (api.installed_machine_policy(home, verified_reference=verified_reference)
                    if adoption is None else None)
    return local_policy, verified_reference


def check_assembly_policy(args, target, local_policy, project_review):
    required_predecessor = getattr(args, 'instruction_predecessor', None)
    if required_predecessor is not None and (
            local_policy is None or local_policy[0]['predecessor'] != required_predecessor):
        raise ValueError('Reviewed instruction update requires the pinned full machine installation')
    if project_review is not None and local_policy is None:
        raise ValueError('Reviewed project trust requires an installation-local predecessor')
    if local_policy and target.policy_update:
        raise ValueError('Installation-local MCP and trust changes need separate review')
    if local_policy:
        api.verify_preserved_aikido(local_policy[1], target.home, target.toolchain)


def assembly_source(args, target, review):
    project_review = review.project_review
    local_policy, reference = assembly_predecessor(args, target.home, review)
    check_assembly_policy(args, target, local_policy, project_review)
    source = api.source_candidate(api.ROOT, args.source_revision)
    previous, marker = reviewed_source_state(target.home, project_review, reference, source)
    aikido_review = project_review.get('aikido_launcher') if project_review is not None else None
    if aikido_review is not None:
        api.verify_aikido_toolchain(aikido_review, target.toolchain)
    return AssemblySource(source, local_policy, previous, marker, reference, aikido_review)


def reviewed_source_state(home, project_review, verified_reference, source):
    if project_review is None:
        return None, None
    files = source['files']
    previous = Path(json.loads(verified_reference, object_pairs_hook=api.SCOPE.unique)['state_dir'])
    previous_marker = api.sealed_state(previous, home)
    previous_files = api.read_json(previous / 'payload/codex/.public-source.json')
    source_tree = project_review.get('reviewed_source_tree')
    if source_tree != source['tree'] and (source_tree is not None or files != previous_files):
        raise ValueError('Project trust requires the predecessor source or an explicitly reviewed replacement tree')
    return previous, previous_marker


def excluded_projects(native_only, local_policy, project_review):
    excluded = set(native_only)
    if local_policy:
        excluded.update(local_policy[0].get('native_only_projects', []))
    if project_review is not None:
        excluded.update(api.newly_admitted_projects(project_review, local_policy[1]['projects']))
    return excluded


def assembly_bindings(args, target, review, selection):
    adoption, project_review = review.adoption, review.project_review
    excluded = excluded_projects(review.native_only, selection.local_policy, project_review)
    binding_bytes = api.SCOPE.read_regular(args.bindings)
    if adoption is not None and hashlib.sha256(binding_bytes).hexdigest() != adoption['bindings_sha256']:
        raise ValueError('Helper adoption bindings changed')
    if project_review is not None and hashlib.sha256(binding_bytes).hexdigest() != project_review['bindings_sha256']:
        raise ValueError('Reviewed project trust bindings changed')
    effective_bindings = json.loads(binding_bytes, object_pairs_hook=api.SCOPE.unique)
    session_root = effective_bindings['value_0006']
    if project_review is not None and session_root != selection.previous_marker['session_evidence_root']:
        raise ValueError('Reviewed project trust cannot change the session evidence root')
    validate_session_root(session_root, excluded, target.state)
    return binding_bytes, effective_bindings


def validate_session_root(session_root, excluded, state):
    session_path = Path(session_root)
    if not session_path.is_absolute() or '..' in session_path.parts or session_path.name != 'sessions':
        raise ValueError('Invalid bound session-evidence root')
    session_paths = {session_path, session_path.resolve()}
    for name in api.SCOPE.validate_native_only_projects(list(excluded)):
        configured_root = Path(name)
        project_paths = {configured_root, configured_root.resolve()}
        if any(api.native_project_overlap(state, root) for root in project_paths):
            raise ValueError('Select an installation state outside every native-only project')
        if any(api.native_project_overlap(path, root) for path in session_paths for root in project_paths):
            raise ValueError('Bound session-evidence root overlaps a native-only project')


def add_studio_preferences(changes, project_review, local_policy, home=None):
    if 'runner_successor' in project_review:
        runner_desktop(home, project_review, changes, local_policy[1])
    compat = api.module('studio_predecessor_preferences', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    baseline = tomllib.loads(project_review['baseline_config'])
    selected = {tuple(row['path']) for row in changes}
    for path in api.studio_baseline_preferences(compat):
        if path in selected:
            continue
        before, after = compat.get(local_policy[1], path), compat.get(baseline, path)
        if not compat.equal(before, after):
            compat.validate_desktop_change(path, after)
            changes.append({'path': list(path), 'before': before, 'after': after})


def assembly_desktop(args, home, review, selection):
    local_policy, previous_descriptor = selection.local_policy, review.previous_descriptor
    project_review = review.project_review
    desktop_review = (api.load_previous_review(previous_descriptor, home)[0]
                      if local_policy and previous_descriptor else None)
    if project_review is not None and 'studio' in project_review:
        _, _, _, changes, retained_hook_state = api.reviewed_project_config(
            home, selection.previous, selection.reference, project_review)
        add_studio_preferences(changes, project_review, local_policy, home)
        if args.mode == 'machine':
            api.verify_studio_bundled_catalog(home, project_review['studio']['catalogs']['openai-bundled']['last_revision'])
        desktop_review = {'changes': changes}
        if retained_hook_state is not None:
            desktop_review['retained_hook_state'] = retained_hook_state.get('value')
    return desktop_review


def stage_assembly_source(args, state, source):
    state.mkdir(mode=0o700, parents=True)
    payload = state / 'payload'
    payload.mkdir(mode=0o700)
    packaged_files = api.packaged_source_files(source['files'])
    if any(row['path'] == api.PACKAGED_PUBLIC_CONFIG for row in packaged_files):
        raise ValueError('Reserved packaged Desktop source path already exists in Git')
    for row, raw in zip(packaged_files, api.source_blobs(api.ROOT, packaged_files)):
        target = payload / (api.PACKAGED_PUBLIC_CONFIG if row['path'] == api.PUBLIC_CONFIG else row['path'])
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        api.write(target, raw, 0o700 if row['mode'] & 0o111 else 0o600)
    if source != api.source_candidate(api.ROOT, args.source_revision):
        raise ValueError('Source candidate changed during package assembly')
    return payload


def assembly_generator(payload, review):
    previous_descriptor, transition, adoption = review.previous_descriptor, review.transition, review.adoption
    if previous_descriptor:
        api.write(payload / 'codex/.previous-desktop-review.json',
              json.dumps(previous_descriptor, sort_keys=True).encode())
    if transition:
        api.write(payload / 'codex/.policy-transition.json', json.dumps(transition, sort_keys=True).encode())
    generator = api.module('installation_generator', payload / 'scripts/generate-codex-policy.py')
    if adoption is not None:
        api.write(payload / api.HELPER_ADOPTION, json.dumps(adoption, sort_keys=True).encode())
    return generator


def bind_usage_root(effective_bindings, policy_update):
    # Seatbelt rejects symlink components in writable roots. Bind the existing
    # evidence directory's physical target; keep its user-facing alias intact.
    usage_root = Path(effective_bindings['value_0007'])
    if not usage_root.is_absolute() or '..' in usage_root.parts:
        raise ValueError('Usage evidence root must be absolute without traversal')
    # Policy updates must render their explicitly selected bindings unchanged
    # in both preflight and payload; resolving them here changes pinned policy.
    if not policy_update:
        effective_bindings['value_0007'] = str(usage_root.resolve())


def relocate_assembly(effective_bindings, target, adoption, local_policy):
    approved_machine_policy = effective_bindings.pop('reviewed_machine_policy', None)
    if approved_machine_policy is not None and adoption is None and not local_policy:
        raise ValueError('Reviewed machine policy requires helper adoption or an installation-local predecessor')
    bind_usage_root(effective_bindings, target.policy_update)
    if adoption is not None or local_policy:
        api.relocate_package_bindings(effective_bindings, target.home, target.payload)
    return approved_machine_policy


def render_assembly(args, target, generator, bindings, transition):
    binding_bytes, effective_bindings = bindings
    effective_path = target.state / 'effective-bindings.json'
    api.write(effective_path, json.dumps(effective_bindings).encode())
    generated = generator.render(effective_path, public_path=target.payload / api.PACKAGED_PUBLIC_CONFIG, target_home=target.home)
    if api.SCOPE.read_regular(args.bindings) != binding_bytes:
        raise ValueError('Private bindings changed during generation')
    if transition and hashlib.sha256(binding_bytes).hexdigest() != transition['bindings_sha256']:
        raise ValueError('Private policy binding identity changed after transition review')
    return generated


def stage_machine_policy(args, payload, review, selection, generated, approved, desktop_review, generator):
    if review.adoption is None and not selection.local_policy:
        return
    launcher = selected_launcher(payload, review, selection)
    template = generator.load_bundle(public_path=payload / api.PACKAGED_PUBLIC_CONFIG)['config']
    generated['config'], machine = api.selected_machine_policy(
        generated['config'], template, review.observed, selection.local_policy, approved,
        review.project_review, review.native_only, desktop_review=desktop_review, aikido_launcher=launcher)
    if getattr(args, 'instruction_predecessor', None) is not None:
        machine['instruction_update'] = True
    else:
        machine.pop('instruction_update', None)
    api.write(payload / api.MACHINE_POLICY, json.dumps(machine, sort_keys=True).encode())
    return launcher


def check_generated_policy(args, generated, payload, project_review, previous, aikido_launcher):
    if getattr(args, 'instruction_predecessor', None) is not None:
        api.verify_instruction_policy(generated, args.instruction_state, payload)
    if project_review is not None:
        studio = project_review.get('studio', {})
        api.verify_instruction_policy(generated, previous, payload, project_additions=project_review['additional_projects'],
                                  studio_catalogs=studio.get('catalogs'), runner=runner_input(args.home, project_review),
                                  braid_retirement='braid_retirement' in studio, aikido_launcher=aikido_launcher,
                                  studio_shared=studio.get('reconcile_shared_defaults', False),
                                  use_shared_pr_instructions=studio.get('use_shared_pr_instructions') is True)


def stage_controls(payload, home, generated):
    for name, text in generated.items():
        filename = 'config.toml' if name == 'config' else name + '.config.toml'
        api.write(payload / 'codex' / filename, text.encode())
    controls = api.module('installation_controls', payload / 'scripts/generate-codex-controls.py')
    rules, requirements = controls.render_controls(tomllib.loads(generated['config']), payload / 'codex', home)
    for name, text in rules.items():
        target = payload / 'codex/rules' / name
        if target.exists():
            target.unlink()
        api.write(target, text.encode())
    api.write(payload / 'codex/requirements.toml', requirements.encode())


def check_prior_hooks(args, selection, project_review, toolchain, manifest):
    previous = selection.previous
    aikido_review = selection.aikido_review
    required_predecessor = getattr(args, 'instruction_predecessor', None)
    if required_predecessor is not None or project_review is not None:
        prior_state = args.instruction_state if required_predecessor is not None else previous
        prior_payload = prior_state / 'payload'
        if aikido_review is None and api.read_json(prior_payload / 'codex/scripts/.hook-toolchain.json') != toolchain:
            raise ValueError('Reviewed update cannot replace the protected toolchain')
        if ((required_predecessor is not None or aikido_review is not None)
                and api.SCOPE.read_regular(prior_payload / 'codex/hooks/hooks.json') != manifest):
            raise ValueError('Instruction update cannot change hook definitions')


def stage_manifest(args, target, review, selection):
    payload = target.payload
    manifest = api.SCOPE.read_regular(payload / 'codex/templates/hooks.json')
    if b'@BRAID_COMMAND@' in manifest:
        raise ValueError('Retired Braid hooks cannot be installed by this source')
    check_prior_hooks(args, selection, review.project_review, target.toolchain, manifest)
    api.write(payload / 'codex/hooks/hooks.json', manifest)
    return manifest


def stage_projection(payload, state, files, home):
    mapping = api.installation_projection(api.read_json(payload / 'codex/templates/projection-map.json'))
    api.write(payload / 'codex/.runtime-source.json', json.dumps(
        {'schema_version': 1, 'state_dir': str(state)}, sort_keys=True).encode())
    api.write(payload / 'codex/projection-map.json', json.dumps(mapping, indent=2).encode())
    api.write(payload / 'codex/.public-source.json', json.dumps(files, indent=2).encode())
    before = {row['name']: api.describe(home / '.codex' / row['name']) for row in mapping['codex_projection']}
    return before


def retained_resources(home):
    retained = {}
    for name in ('automations', 'usage-data', 'browser', 'pets'):
        path = home / '.codex' / name
        retained[name] = {'type': 'symlink', 'target': os.readlink(path)} if path.is_symlink() else {
            'type': 'directory' if path.is_dir() else 'absent' if not path.exists() else 'conflict'}
    return retained


def freeze_payload(payload, toolchain):
    api.write(payload / 'codex/scripts/.hook-toolchain.json', json.dumps(toolchain, sort_keys=True).encode())
    for path in payload.rglob('*'):
        if path.is_file():
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                mode = os.fstat(fd).st_mode
                os.fchmod(fd, 0o500 if mode & 0o111 else 0o400)
                os.fsync(fd)
            finally:
                os.close(fd)


def seal_assembly(args, target, source, session_root, before):
    home, state, payload = target.home, target.state, target.payload
    retained = retained_resources(home)
    freeze_payload(payload, target.toolchain)
    frozen = api.SCOPE.fingerprint(payload)
    marker = {'schema_version': 2, 'mode': args.mode, 'home': str(home), 'state_dir': str(state),
              'files': frozen, 'package_digest': api.SCOPE.identity(frozen), 'retained': retained,
              'before': before, 'session_evidence_root': session_root}
    api.write(payload / 'codex/.deployment.json', json.dumps(marker, indent=2).encode(), 0o400)
    for path in sorted(payload.rglob('*'), reverse=True):
        if path.is_dir():
            path.chmod(0o500)
    payload.chmod(0o500)
    api.save(state / 'origin.json', source)


def prepare_child(target):
    home, state, payload, toolchain = target.home, target.state, target.payload, target.toolchain
    env = api.clean_environment(home, payload, toolchain=toolchain)
    (home / 'tmp').mkdir(mode=0o700, exist_ok=True)
    result = subprocess.run(api.protected_python_command(payload / 'scripts/install-codex.py',
        'prepare', '--state-dir', state, toolchain=toolchain), env=env, cwd=payload, capture_output=True,
        # Native staging and verification surround a projector that can itself take 120 seconds.
        text=True, timeout=600, check=False)
    if result.returncode:
        api.save(state / 'diagnostic.json', {'stdout': result.stdout, 'stderr': result.stderr})
        raise ValueError('Preparation refused; see the private diagnostic')
    return json.loads(result.stdout)


def generate_assembly(args, target, review, selection, bindings, desktop_review):
    payload = stage_assembly_source(args, target.state, selection.source)
    generator = assembly_generator(payload, review)
    approved = relocate_assembly(bindings[1], target, review.adoption, selection.local_policy)
    generated = render_assembly(args, target, generator, bindings, review.transition)
    launcher = stage_machine_policy(args, payload, review, selection, generated, approved, desktop_review, generator)
    check_generated_policy(args, generated, payload, review.project_review, selection.previous, launcher)
    stage_controls(payload, target.home, generated)
    manifest = stage_manifest(args, target, review, selection)
    if getattr(args, 'first_install_adoption', None):
        api.first_adoption_payload(args, target.home, target.state, payload, generated['config'], manifest)


def assemble(args, *, policy_update=False):
    target = assembly_target(args, policy_update)
    review = assembly_review(args, target)
    selection = assembly_source(args, target, review)
    bindings = assembly_bindings(args, target, review, selection)
    session_root = bindings[1]['value_0006']
    desktop_review = assembly_desktop(args, target.home, review, selection)
    generate_assembly(args, target, review, selection, bindings, desktop_review)
    before = stage_projection(target.payload, target.state, selection.source['files'], target.home)
    seal_assembly(args, target, selection.source, session_root, before)
    return prepare_child(target)


def runner_input(home, proof):
    if 'runner_successor' not in proof:
        return None
    raw = api.SCOPE.read_regular(Path(home) / '.codex/config.toml', 2 * 1024 * 1024)
    if hashlib.sha256(raw).hexdigest() != proof['observed_config_sha256']:
        raise ValueError('Runner settings changed during preparation')
    return tomllib.loads(raw.decode())


def runner_desktop(home, proof, changes, canonical):
    data = runner_input(home, proof)
    path = ['desktop', 'selected-avatar-id']
    compat = api.module('runner_avatar', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    changes.append({'path': path, 'after': compat.get(data, path), 'before': compat.get(canonical, path)})


def selected_launcher(payload, review, selection):
    runner = ((review.project_review or {}).get('runner_successor')
              or (selection.local_policy and selection.local_policy[0].get('runner_policy')))
    launcher = payload / 'codex/scripts/aikido-mcp.sh'
    if runner:
        previous = Path(json.loads(selection.reference)['state_dir']) / 'payload'
        prior = previous / 'codex/scripts/aikido-mcp.sh'
        if api.SCOPE.read_regular(prior) != api.SCOPE.read_regular(launcher):
            raise ValueError('Runner cannot replace Aikido implementation')
    return launcher if runner or selection.aikido_review else None
