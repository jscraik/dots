"""Managed installation preparation."""
import contextlib
import copy
import functools
import hashlib
import json
import os
import tempfile
import tomllib
from pathlib import Path
from typing import NamedTuple

# Bound by the installer after it authenticates this module.
api = None


def preparation_project_review(home, context, descriptor):
    project_review = (api.read_json(api.ROOT / api.MACHINE_POLICY).get('project_review')
                      if (api.ROOT / api.MACHINE_POLICY).exists() else None)
    api.verify_previous(home, descriptor, project_review=project_review)
    if project_review is not None and context['before']['config.toml'].get('sha256') != project_review['observed_config_sha256']:
        raise ValueError('Prepared config differs from the reviewed project trust snapshot')
    return project_review


def check_preparation_origin(home, context, descriptor, transition, adoption, first_adoption):
    managed_adoption = first_adoption and 'previous_plan_sha256' in first_adoption['proof']
    project_review = None
    if managed_adoption:
        api.managed_adoption_predecessor(home, first_adoption['proof'])
    elif transition:
        api.validate_policy_transition(home, transition, api.SCOPE.read_regular(api.ROOT / 'codex/config.toml').decode())
    elif adoption is not None:
        api.checked_helper_overlay(home, context['mode'], adoption)
    else:
        project_review = preparation_project_review(home, context, descriptor)
    return project_review, managed_adoption


class PreparationInputs(NamedTuple):
    descriptor: dict | None
    transition: dict | None
    adoption: dict | None
    first_adoption: dict | None
    project_review: dict | None
    managed_adoption: bool


def preparation_inputs(home, context, admission):
    descriptor_path = api.ROOT / 'codex/.previous-desktop-review.json'
    descriptor = api.read_json(descriptor_path) if descriptor_path.exists() else None
    transition = api.policy_transition()
    adoption_path = api.ROOT / api.HELPER_ADOPTION
    adoption = api.read_json(adoption_path) if adoption_path.exists() else None
    first_adoption = api.read_json(api.ROOT / api.FIRST_ADOPTION) if (api.ROOT / api.FIRST_ADOPTION).exists() else None
    project_review, managed_adoption = check_preparation_origin(home, context, descriptor, transition, adoption, first_adoption)
    api.verify_machine_predecessor(home, context)
    before = context['before']
    if not managed_adoption and before['.dots-package.json']['kind'] != 'absent' and any(
            row['path'].startswith('local-adopted-') for row in before['rules'].get('files', [])):
        raise ValueError('Adopted local rules require a reviewed update before replacement')
    admission.preflight(api.ROOT / 'codex/projection-map.json')
    return PreparationInputs(descriptor, transition, adoption, first_adoption, project_review, bool(managed_adoption))


def preparation_config(context, runtime, adoption):
    canonical = api.SCOPE.read_regular(api.ROOT / 'codex/config.toml').decode()
    old = context['before']['config.toml']
    original_bytes = api.SCOPE.read_regular(runtime / 'config.toml') if old['kind'] == 'file' else None
    if original_bytes is not None and hashlib.sha256(original_bytes).hexdigest() != old['sha256']:
        raise ValueError('Managed file changed before config merge: config.toml')
    if adoption is not None and (original_bytes is None or old['sha256'] != adoption['config_sha256']):
        raise ValueError('Prepared helper config differs from the adoption pin')
    original = original_bytes.decode() if original_bytes is not None else canonical
    return canonical, original_bytes, original


def desktop_admission_view(parsed_original, desktop, adoption, transition, project_review):
    admission_view = copy.deepcopy(parsed_original)
    for row in api.retired_studio_rows():
        path = tuple(row['path'])
        if not desktop.equal(desktop.get(admission_view, path), row['after']):
            raise ValueError('Pinned Studio hook consent or notifier changed')
        desktop.put(admission_view, path, {'present': False})
    if ((adoption is not None and adoption['retire_legacy_notifier'])
            or (adoption is None and not transition and project_review is not None
                and project_review.get('studio', {}).get('retire_legacy_notifier') is True)):
        admission_view.pop('notify')
    return admission_view


def check_adoption_snapshot(context, runtime, proof, managed_adoption):
    old = context['before']['config.toml']
    hook_before = context['before']['hooks.json']
    hook_kind = 'absent' if proof['hook_manifest_sha256'] is None else 'file'
    if (old.get('sha256') != proof['config_sha256'] or hook_before['kind'] != hook_kind
            or hook_before.get('sha256') != proof['hook_manifest_sha256']
            or context['before']['.dots-package.json']['kind'] != ('file' if managed_adoption else 'absent')):
        raise ValueError('Prepared Desktop snapshot differs from adoption proof')
    if managed_adoption:
        api.managed_adoption_rules(runtime, proof['rules'])
    else:
        api.adoption_rule_sources(runtime, proof['rules'])


def check_local_preferences(first_adoption, desktop, admission_view, descriptor):
    local_review = api.machine_desktop_review() or (first_adoption and first_adoption['review'])
    if local_review:
        for row in local_review['changes']:
            path = tuple(row['path'])
            if not desktop.equal(desktop.get(admission_view, path), row['after']):
                raise ValueError('Preserved Desktop state changed before preparation')
            desktop.put(admission_view, path, {'present': False})
    if desktop.requires_preservation(admission_view) and not descriptor:
        raise ValueError('Desktop registration needs preservation review before preparation')
    return local_review


def prepare_config_merge(context, runtime, inputs):
    descriptor, transition, adoption, first_adoption, project_review, managed_adoption = inputs
    canonical, original_bytes, original = preparation_config(context, runtime, adoption)
    parsed_original = tomllib.loads(original)
    desktop = api.module('desktop_preparation_guard', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    view = desktop_admission_view(parsed_original, desktop, adoption, transition, project_review)
    if first_adoption:
        check_adoption_snapshot(context, runtime, first_adoption['proof'], managed_adoption)
        if first_adoption['proof']['retire_legacy_notifier']:
            view.pop('notify')
    local_review = check_local_preferences(first_adoption, desktop, view, descriptor)
    merged = reviewed_config_merge(canonical, original, local_review, desktop)
    if project_review and 'runner_successor' in project_review:
        api.verify_runner_result(original, merged, project_review, runtime.parent, desktop)
    return merged, original_bytes


def reviewed_config_merge(canonical, original, local_review, desktop):
    merged = api.update_desktop_text(canonical, original)
    if (local_review and (api.ROOT / api.MACHINE_POLICY).exists()
            and api.read_json(api.ROOT / api.MACHINE_POLICY).get('instruction_update') is True):
        api.verify_instruction_prompts(tomllib.loads(canonical), tomllib.loads(merged), desktop,
                                   local_review['changes'])
    return merged


def projected_record(runtime, row, before, first_adoption, merged):
    name = row['name']
    strategy = row.get('strategy', 'symlink')
    if strategy == 'preserve':
        return before
    elif strategy == 'copy-managed':
        if (before['kind'] == 'directory' and not (runtime / '.dots-package.json').exists()
                and not (first_adoption and name == 'rules')):
            raise ValueError('An existing directory needs separate ownership review')
        return api.semantic(api.describe(api.ROOT / row['source']))
    else:
        raw = merged.encode() if name == 'config.toml' else api.SCOPE.read_regular(api.ROOT / row['source'])
        return {'kind': 'file', 'sha256': hashlib.sha256(raw).hexdigest(), 'size': len(raw)}


def backup_resource(runtime, backup, name, before, original_bytes, directory_identities):
    if before['kind'] == 'file':
        raw = original_bytes if name == 'config.toml' else api.SCOPE.read_regular(runtime / name)
        if hashlib.sha256(raw).hexdigest() != before['sha256'] or api.describe(runtime / name) != before:
            raise ValueError('Managed file changed during backup: ' + name)
        api.write(backup / name, raw, before['mode'])
    elif before['kind'] == 'directory' and 'files' in before:
        identity = api.copy_identity(runtime / name)
        api.copy_resource(runtime / name, backup / name)
        if (identity is None or api.copy_identity(runtime / name) != identity
                or api.describe(backup / name) != before):
            raise ValueError('Managed directory changed during backup')
        directory_identities[name] = identity


def prepare_backups(state, runtime, context, admission, first_adoption, merged, original_bytes):
    after, directory_identities = {}, {}
    backup = state / 'backups'
    backup.mkdir(mode=0o700)
    for row in admission.expected_map(deployed=True)['codex_projection']:
        name = row['name']
        before = context['before'][name]
        if api.describe(runtime / name) != before:
            raise ValueError('Target changed while preparing')
        after[name] = projected_record(runtime, row, before, first_adoption, merged)
        backup_resource(runtime, backup, name, before, original_bytes, directory_identities)
    return after, directory_identities


def persist_preparation(state, home, context, toolchain, lock_fd, after, directory_identities):
    (state / 'publisher-backups').mkdir(mode=0o700)
    plan = {'schema_version': 1, 'home': str(home), 'package_digest': context['package_digest'],
            'before': context['before'], 'expected': after, 'hook_toolchain': toolchain,
            'directory_identities': directory_identities}
    api.save(state / 'plan.json', plan)
    digest = hashlib.sha256(api.SCOPE.read_regular(state / 'plan.json')).hexdigest()
    api.sync_prepared_state(state, home, lock_fd)
    api.save(state / 'result.json', {'status': 'prepared', 'after': {}})
    api.sync_installation_directory(state)
    return {'schema_version': 1, 'status': 'prepared', 'plan_digest': digest, 'targets': len(after)}


def finish_prepare(state):
    context = api.SCOPE.context()
    home = Path(context['home'])
    admission = api.module('installation_preflight', api.ROOT / 'codex/scripts/admit-policy-fixture.py')
    with api.installation_lock(home) as lock_fd:
        toolchain = api.read_json(api.ROOT / 'codex/scripts/.hook-toolchain.json')
        api.verify_hook_toolchain({'hook_toolchain': toolchain})
        inputs = preparation_inputs(home, context, admission)
        runtime = home / '.codex'
        merged, original_bytes = prepare_config_merge(context, runtime, inputs)
        if (api.ROOT / api.PACKAGED_PUBLIC_CONFIG).exists() and context["mode"] == "machine":
            merged = stage_desktop_config(state, home, merged)
        after, identities = prepare_backups(state, runtime, context, admission, inputs.first_adoption, merged, original_bytes)
        return persist_preparation(state, home, context, toolchain, lock_fd, after, identities)


def validate_plan_fields(plan, context):
    fields = {'schema_version', 'home', 'package_digest', 'before', 'expected'}
    if (not isinstance(plan, dict) or not fields <= set(plan)
            or set(plan) - fields - {'hook_toolchain', 'directory_identities'}
            or type(plan['schema_version']) is not int or plan['schema_version'] != 1
            or plan['package_digest'] != context['package_digest'] or plan['home'] != context['home']
            or plan['before'] != context['before'] or set(plan['expected']) != set(plan['before'])):
        raise ValueError('Plan and package disagree')


def load_plan(state, digest, *, verified_context=None, package_root=None):
    context = api.SCOPE.context() if verified_context is None else verified_context
    if state != Path(context['state_dir']):
        raise ValueError('State directory does not belong to this package')
    raw = api.SCOPE.read_regular(state / 'plan.json')
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError('Plan digest mismatch')
    plan = json.loads(raw, object_pairs_hook=api.SCOPE.unique)
    validate_plan_fields(plan, context)
    api.SCOPE._load_sibling('installation_copy').validate_directory_pins(plan, api.COPY_DIRECTORIES)
    package_root = api.ROOT if package_root is None else package_root
    if 'hook_toolchain' in plan and plan['hook_toolchain'] != api.read_json(package_root / 'codex/scripts/.hook-toolchain.json'):
        raise ValueError('Plan and packaged hook toolchain identity disagree')
    return plan


def validate_recovery_metadata(result, state, plan):
    """Validate output-only recovery locations; never select an action from them."""
    recovery = api.SCOPE._load_sibling('installation_copy')
    recovery.validate_inverse_copies(result, plan)
    recovery.validate_retained_slots(result, state, plan)
    recovery.validate_staged_identity(result)


def load_result(state, plan, *, expected_digest=None, require_config_evidence=False):
    raw = api.SCOPE.read_regular(state / 'result.json')
    if expected_digest is not None and hashlib.sha256(raw).hexdigest() != expected_digest:
        raise ValueError('Rollback result digest mismatch')
    result = json.loads(raw, object_pairs_hook=api.SCOPE.unique)
    recovery = api.SCOPE._load_sibling('installation_copy')
    recovery.validate_result_fields(result)
    validate_recovery_metadata(result, state, plan)
    recovery.validate_exchange(result, plan, require_config_evidence, api.same)
    recovery.validate_records(result, plan, api.semantic, api.same)
    return result


def publish_desktop_review(path, raw):
    """Publish a complete proposal with no temporary hard link for readers to see."""
    with tempfile.TemporaryDirectory(prefix='.desktop-review-', dir=path.parent) as directory:
        staged = Path(directory) / path.name
        api.write(staged, raw)
        with contextlib.suppress(FileExistsError):
            api.rename_absent(staged, path)


def desktop_review_snapshot(state, plan, runtime):
    result = api.load_result(state, plan)
    original_record = plan['before']['config.toml']
    if result['status'] != 'applied' or original_record['kind'] not in {'file', 'absent'}:
        raise ValueError('Desktop review requires an applied installation with a file or absent baseline')
    current = {name: api.describe(runtime / name) for name in plan['before']}
    if (any(api.semantic(current[name]) != api.semantic(record) for name, record in result['after'].items()
            if name != 'config.toml') or current['config.toml']['kind'] != 'file'
            or current['config.toml']['mode'] != result['after']['config.toml']['mode']):
        raise ValueError('Desktop review cannot accept other managed changes')
    return current


def desktop_review_original(state, original_record):
    backup = state / 'backups/config.toml'
    if original_record['kind'] == 'absent':
        if os.path.lexists(backup):
            raise ValueError('Absent config baseline must not have a backup')
        original = ''
    else:
        original = api.SCOPE.read_regular(backup).decode()
    return original


def desktop_review_baseline(state, plan):
    original_record = plan['before']['config.toml']
    original = desktop_review_original(state, original_record)
    installed = api.update_desktop_text(
        api.SCOPE.read_regular(api.ROOT / 'codex/config.toml').decode(),
        original if original_record['kind'] == 'file' else api.SCOPE.read_regular(api.ROOT / 'codex/config.toml').decode())
    installed = prepared_desktop_text(state, installed)
    compat = api.module('desktop_review', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    if (compat.sha(installed.encode()) != plan['expected']['config.toml']['sha256']
            or original_record['kind'] == 'file' and compat.sha(original.encode()) != original_record['sha256']):
        raise ValueError('Desktop review baseline or backup changed')
    return original, installed, compat


def desktop_proposal(state, plan, digest, runtime):
    original, installed, compat = desktop_review_baseline(state, plan)
    observed = api.SCOPE.read_regular(runtime / 'config.toml').decode()
    changes = compat.delta(installed, observed, hook_source=str(runtime / 'hooks.json'))
    proposal = {'schema_version': 1, 'state_dir': str(state), 'home': plan['home'],
        'package_digest': plan['package_digest'], 'plan_digest': digest,
        'installed': installed, 'observed': observed, 'original': original,
        'rollback': compat.reviewed_rollback(original, installed, changes,
                                             baseline_kind=plan['before']['config.toml']['kind']), 'changes': changes}
    return proposal, compat


def publish_proposal(state, compat, review_digest, raw):
    legacy = state / 'desktop-review.json'
    if compat.review_path(state, review_digest) == legacy:
        if not os.path.lexists(legacy):
            api.publish_desktop_review(legacy, raw)
        try:
            legacy_matches = compat.sha(api.SCOPE.read_regular(legacy, compat.MAX_REVIEW_BYTES)) == review_digest
        except (FileNotFoundError, ValueError):
            legacy_matches = False
        if not legacy_matches:
            addressed = state / f'desktop-review-{review_digest}.json'
            if not os.path.lexists(addressed):
                api.publish_desktop_review(addressed, raw)


def save_proposal(state, plan, digest, proposal, compat, raw):
    review_digest = compat.sha(raw)
    legacy = state / 'desktop-review.json'
    publish_proposal(state, compat, review_digest, raw)
    compat.load(legacy, review_digest, state=state, plan_digest=digest, plan=plan)
    return {'schema_version': 1, 'status': 'proposal_only', 'review_sha256': review_digest,
            'changed_paths': [row['path'] for row in proposal['changes']]}


def prepare_desktop_review(state, digest, *, before_write=None):
    """Write a private proposal only; printing its digest is not acceptance."""
    plan = api.load_plan(state, digest)
    runtime = Path(plan['home']) / '.codex'
    current = desktop_review_snapshot(state, plan, runtime)
    proposal, compat = desktop_proposal(state, plan, digest, runtime)
    raw = (json.dumps(proposal, sort_keys=True, indent=2) + '\n').encode()
    if len(raw) > compat.MAX_REVIEW_BYTES:
        raise ValueError('Desktop review exceeds the private review size limit')
    if {name: api.describe(runtime / name) for name in plan['before']} != current:
        raise ValueError('Managed state changed while proposing Desktop compatibility')
    if before_write is not None:
        before_write(proposal)
    return save_proposal(state, plan, digest, proposal, compat, raw)


def reviewed_desktop(state, digest, plan, review_digest):
    if not review_digest:
        return None
    compat = api.module('desktop_review', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    return compat.load(state / 'desktop-review.json', review_digest,
                       state=state, plan_digest=digest, plan=plan)


def recovery_without_slot(runtime, before, result, rollback):
    if before['kind'] != 'absent':
        if not rollback or result.get('status') not in {'applying', 'failed'}:
            return None
        live = api.describe(runtime / 'config.toml')
        if live != before:
            raise ValueError('Runtime configuration changed without a staged generation receipt')
        return live, before
    live = api.describe(runtime / 'config.toml')
    if live != before:
        raise ValueError('First runtime configuration has no staged generation receipt')
    return live, before


def matches_staged_config(staged, expected, record):
    return (staged is not None and [record.get('device'), record.get('inode')] == staged
            and api.same(record, expected))


def check_recovery_slots(live, parked, before, is_staged, result, rollback, expected, slot):
    if live == before and is_staged(parked):
        return live, parked
    if is_staged(live) and parked == before:
        return live, parked
    restored_slot = result.get('rollback_retained_generation_path')
    if (rollback and restored_slot and api.semantic(live) == api.semantic(before) and parked == before
            and is_staged(api.describe(Path(restored_slot)))):
        return live, parked
    if api.same(live, expected) and parked != before:
        raise ValueError(f'Retained runtime configuration differs from the prepared generation: {slot}')
    raise ValueError(f'Staged runtime configuration identity differs; retained generation remains at {slot}')


def verify_config_recovery(runtime, plan, result, *, rollback=False):
    retained = result.get('retained_generation_path')
    before = plan['before']['config.toml']
    if retained is None:
        return recovery_without_slot(runtime, before, result, rollback)
    slot = Path(retained)
    staged = result.get('staged_config_identity')
    expected = dict(plan['expected']['config.toml'], mode=0o600)
    live = api.describe(runtime / 'config.toml')
    parked = api.describe(slot)

    is_staged = functools.partial(matches_staged_config, staged, expected)
    return check_recovery_slots(live, parked, before, is_staged, result, rollback, expected, slot)


def allowed_staging_policy(public, merged, compat):
    source, effective = tomllib.loads(public.decode()), tomllib.loads(merged)
    if compat.invalid_presentation(effective):
        raise ValueError('Invalid Desktop presentation preferences')
    paths = {(key,) for key in compat.DESKTOP_PRESENTATION_VALUES}
    review = api.effective_previous_review()
    if review:
        paths.update(tuple(row['path']) for row in review['changes'])
    if api.policy_transition():
        paths.update(api.TRANSITION_PRESERVED_PATHS)
    for path in sorted(paths):
        if compat.get(source, path)['present']:
            compat.put(source, path, compat.get(effective, path))
    review_runner_staging(source, effective, compat)
    return source


def review_runner_staging(source, effective, compat):
    policy = api.ROOT / api.MACHINE_POLICY
    if not policy.exists():
        return
    saved = api.read_json(policy)
    api.SCOPE._load_sibling('installation_machine').validate_policy(saved)
    if 'runner_policy' not in saved:
        return
    # Only the machine-reviewed providers can replace corresponding portable defaults.
    for name in api.runner_provider_names():
        path = ('mcp_servers', name)
        if compat.get(source, path)['present']:
            compat.put(source, path, compat.get(effective, path))


def stage_desktop_config(state, home, effective):
    public = api.SCOPE.read_regular(api.ROOT / api.PACKAGED_PUBLIC_CONFIG)
    generator = api.module('desktop_policy_preparation', api.ROOT / 'scripts/generate-codex-policy.py')
    slots = api.read_json(api.ROOT / 'codex/templates/policy-provenance.json')['permission_path_slots']
    compat = api.module('desktop_staging_compat', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    reviewed_public = allowed_staging_policy(public, effective, compat)
    edits, expected = generator.account_edits(public, effective, home, slots, absolute_paths=True,
                                             reviewed_public=reviewed_public)
    return write_desktop_settings(state, public, edits, expected)


def write_desktop_settings(state, public, edits, expected):
    app = Path('/Applications/ChatGPT.app')
    binary = app / 'Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'
    api.verify_desktop_signature(app)
    api.verify_desktop_signature(binary)
    writer = api.module('desktop_account_settings', api.ROOT / 'scripts/desktop-account-settings.py')
    prepared = writer.materialize(binary, public, edits, expected)
    api.write(state / 'prepared-desktop-config.toml', prepared)
    return prepared.decode()


def prepared_desktop_text(state, effective):
    if not (api.ROOT / api.PACKAGED_PUBLIC_CONFIG).exists() or api.SCOPE.context()['mode'] != 'machine':
        return effective
    staged = api.SCOPE.read_regular(state / 'prepared-desktop-config.toml').decode()
    if not equal_config_text(staged, effective):
        raise ValueError('Prepared Desktop config disagrees with reviewed policy')
    return staged


def equal_config_text(left, right):
    return json.dumps(tomllib.loads(left), sort_keys=True) == json.dumps(tomllib.loads(right), sort_keys=True)
