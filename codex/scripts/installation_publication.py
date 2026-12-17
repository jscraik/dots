"""Managed installation publication."""
import hashlib
import os
import stat
import subprocess
import sys
from pathlib import Path

# Bound by the installer after it authenticates this module.
api = None


def recover_publication(state, runtime, plan):
    project_review = (api.read_json(api.ROOT / api.MACHINE_POLICY).get('project_review')
                      if (api.ROOT / api.MACHINE_POLICY).exists() else None)
    if project_review is not None and 'aikido_launcher' in project_review:
        # The predecessor toolchain must still be recoverable at publication.
        api.verify_aikido_toolchain(project_review['aikido_launcher'], plan['hook_toolchain'])
    api.recover_rename_permissions(state, runtime)
    api.recover_copied_publication(state, runtime, plan['before'], plan['expected'])
    result = api.load_result(state, plan)
    return project_review, result


def check_prepared_adoption(plan):
    context = api.SCOPE.context()
    if (api.ROOT / api.HELPER_ADOPTION).exists():
        api.checked_helper_overlay(Path(plan['home']), context['mode'], api.read_json(api.ROOT / api.HELPER_ADOPTION))
    api.verify_machine_predecessor(Path(plan['home']), context)
    if (api.ROOT / api.FIRST_ADOPTION).exists():
        proof = api.read_json(api.ROOT / api.FIRST_ADOPTION)['proof']
        if 'previous_plan_sha256' in proof:
            api.managed_adoption_predecessor(Path(plan['home']), proof)


def check_prepared_project(state, project_review, plan):
    if project_review is not None:
        origin = api.read_json(state / 'origin.json')
        if (origin['revision'] != project_review['source_revision']
                or project_review.get('reviewed_source_tree', origin['tree']) != origin['tree']):
            raise ValueError('Reviewed project trust source differs from its prepared revision')
        api.verify_previous(Path(plan['home']), project_review=project_review)


def verify_publication_origin(state, runtime, plan, result, project_review):
    if result['status'] not in {'prepared', 'applying', 'failed'}:
        raise ValueError('Prepare a new plan after restoration')
    descriptor_path = api.ROOT / 'codex/.previous-desktop-review.json'
    transition = api.policy_transition()
    if (api.ROOT / api.MACHINE_POLICY).exists() and os.path.lexists(runtime / 'AGENTS.override.md'):
        raise ValueError('Global instruction override needs review before applying')
    if result['status'] == 'prepared':
        check_prepared_adoption(plan)
        check_prepared_project(state, project_review, plan)
    else:
        api.validate_rollback_predecessor(state, plan)
    check_publication_reviews(plan, result, transition, descriptor_path)


def check_publication_reviews(plan, result, transition, descriptor_path):
    if transition:
        api.validate_policy_transition(Path(plan['home']), transition,
            api.SCOPE.read_regular(api.ROOT / 'codex/config.toml').decode(),
            check_runtime=result['status'] == 'prepared')
    if descriptor_path.exists():
        descriptor = api.read_json(descriptor_path)
        api.load_previous_review(descriptor, Path(plan['home']))
        if result['status'] == 'prepared' and not transition:
            api.verify_previous(Path(plan['home']), descriptor)


def check_publication_target(runtime, name, before, plan):
    actual = api.describe(runtime / name)
    # Config and hooks have dedicated recovery receipts.
    expected = plan['expected'][name]
    unchanged_hook = name == 'hooks.json' and api.same(before, expected)
    if actual != before and (unchanged_hook or not api.same(actual, expected)):
        raise ValueError('Target changed after preparation; no repair attempted')


def admit_copy_targets(state, runtime, plan, copy_rows):
    admitted_copies = {}
    for name, before in plan['before'].items():
        if name in copy_rows:
            admitted_copies[name] = api.verify_copy_generation(
                state, runtime / name, before, plan['expected'][name],
                prepared_identity=plan.get('directory_identities', {}).get(name))
        else:
            check_publication_target(runtime, name, before, plan)
        api.verify_managed_backup(state, name, before)
    return admitted_copies


def original_config(target, plan, config_recovery):
    config_before = api.describe(target)
    initial_config = plan['before']['config.toml']
    if config_before != initial_config and (config_recovery is None or config_before != config_recovery[0]):
        raise ValueError('Runtime configuration changed without a staged generation receipt')
    original = api.SCOPE.read_regular(target) if config_before['kind'] == 'file' else None
    if (original is not None and hashlib.sha256(original).hexdigest() != config_before['sha256']
            or api.describe(target) != config_before):
        raise ValueError('Runtime configuration changed before publication')
    return config_before, original


def publication_config(state, canonical, original, plan, repair):
    merged = api.update_desktop_text(canonical.decode(),
        canonical.decode() if original is None else original.decode())
    merged = api.prepared_desktop_text(state, merged)
    if merged is None or not api.same({'kind': 'file', 'sha256': hashlib.sha256(
            merged.encode()).hexdigest(), 'size': len(merged.encode())}, plan['expected']['config.toml']):
        raise ValueError('Prepared canonical policy or Desktop state changed')
    repair._validate_canonical_snapshot(canonical.decode())
    validation_text, _ = api.normalized_desktop_update(merged, canonical.decode())
    repair._validate_runtime_snapshot(validation_text)
    api.verify_hook_toolchain(plan)
    return merged


class ConfigExchange:
    def __init__(self, state, runtime, result):
        self.state = state
        self.target = runtime / 'config.toml'
        self.retained = Path(result['retained_generation_path']) if 'retained_generation_path' in result else None
        self.staged_identity = result.get('staged_config_identity')
        self.diagnostic = None

    def metadata(self):
        if self.retained is None:
            return {}
        return {'retained_generation_path': str(self.retained), 'staged_config_identity': self.staged_identity}

    def mark_applying(self):
        api.save(self.state / 'result.json', {'status': 'applying', 'after': {}} | self.metadata())

    def record_slot(self, path, identity):
        self.diagnostic = path
        api.sync_installation_directory(path.parent)
        api.sync_installation_directory(self.target.parent)
        self.retained, self.staged_identity = path, list(identity)
        self.mark_applying()
        api.sync_installation_directory(self.state)

    def publish(self, plan, recovery, canonical, files):
        config_before, original = original_config(self.target, plan, recovery)
        merged = publication_config(self.state, canonical, original, plan, files.repair)
        if original != merged.encode():
            self.write_config(original, merged, canonical, config_before, files.repair)
        elif self.retained is not None:
            files.verify_retained(self.retained, 'config.toml', 'configuration')
        if self.retained is not None:
            api.sync_installation_directory(self.retained.parent)
            api.sync_installation_directory(self.target.parent)

    def write_config(self, original, merged, canonical, config_before, repair):
        expected_identity = (tuple(config_before[key] for key in
            ('device', 'inode', 'mode', 'mtime_ns')) if original is not None else None)
        self.retained = repair._write_repair(self.target, merged, expected=original,
            expected_identity=expected_identity, unchanged=((api.ROOT / 'codex/config.toml', canonical),),
            record_staged_identity=self.record_slot)

    def record_failure(self, exc):
        failed_result = {'status': 'failed', 'after': {}} | self.metadata()
        recovery_path = self.diagnostic or self.retained
        try:
            api.save(self.state / 'result.json', failed_result)
        except OSError as receipt_error:
            location = f'; recovery file: {recovery_path}' if recovery_path is not None else ''
            raise ValueError(f'Installation failed: {exc}{location}; failed receipt could not be saved: {receipt_error}') from exc
        if recovery_path is not None:
            raise ValueError(f'Installation failed; retained generation remains at {recovery_path}: {exc}') from exc


class PublicationFiles:
    def __init__(self, plan):
        self.plan = plan
        self.generations = {}
        self.repair = api.module('installation_repair', api.ROOT / 'codex/scripts/repair-runtime-config-drift.py')

    def stable_file_record(self, path):
        actual = api.describe(path)
        generation, content = self.repair._repair_file_snapshot(path)
        device, inode, mode, size, mtime, _ = generation
        pinned = {'kind': 'file', 'device': device, 'inode': inode, 'mode': stat.S_IMODE(mode),
                  'size': size, 'mtime_ns': mtime, 'sha256': hashlib.sha256(content).hexdigest()}
        if actual != pinned:
            raise ValueError('Runtime file generation changed during readback')
        self.generations[path] = generation
        return pinned

    def verify_retained(self, path, name, label):
        before = self.plan['before'][name]
        if before['kind'] == 'absent':
            parked = api.describe(path)
            self.generations[path] = None
        else:
            parked = self.stable_file_record(path)
        if parked != before:
            raise ValueError(f'Retained runtime {label} differs from the prepared generation')

    def observe(self, state, runtime, exchange):
        plan = self.plan
        stable_names = ('config.toml', 'hooks.json')
        if exchange.retained is not None:
            self.verify_retained(exchange.retained, 'config.toml', 'configuration')
        previous_hooks = plan['before']['hooks.json']
        exchanged_hooks = previous_hooks['kind'] == 'file' and not api.same(previous_hooks, plan['expected']['hooks.json'])
        if exchanged_hooks or previous_hooks['kind'] == 'absent':
            self.verify_retained(state / 'publisher-backups/hooks-generation.json', 'hooks.json', 'hooks')
        observed = {name: self.stable_file_record(runtime / name) for name in stable_names}
        observed.update({name: api.describe(runtime / name) for name in plan['expected'] if name not in stable_names})
        check_published_hooks(state, observed, previous_hooks, exchanged_hooks)
        check_published_config(plan, observed, exchange)
        return observed

    def verify_copies(self, state, runtime, copied, observed):
        plan = self.plan
        for name, generation in copied.items():
            stamps = {}
            verified = api.verify_copy_generation(state, runtime / name, plan['before'][name], plan['expected'][name],
                                              prepared_identity=generation[0], generations=stamps)
            if (verified != generation or observed[name] != generation[1]
                    or list(stamps[runtime / name][:2]) != verified[0]
                    or any(api.file_generation(path) != stamp for path, stamp in stamps.items())):
                raise ValueError(f'Managed copy changed before readback: {name}')
            self.generations.update(stamps)
        for path, generation in self.generations.items():
            if api.file_generation(path) != generation:
                raise ValueError('Runtime file changed after verified readback: ' + path.name)


def check_published_hooks(state, observed, previous_hooks, exchanged_hooks):
    if exchanged_hooks or previous_hooks['kind'] == 'absent':
        hook_identity = api.read_json(state / 'publisher-backups/hooks-generation-identity.json')
        if ([observed['hooks.json'][key] for key in ('device', 'inode')] != hook_identity
                or observed['hooks.json']['mode'] != 0o600):
            raise ValueError('Published runtime hook identity differs after exchange')
    elif observed['hooks.json'] != previous_hooks:
        raise ValueError('Unchanged runtime hook generation differs from preparation')


def check_published_config(plan, observed, exchange):
    initial_config = plan['before']['config.toml']
    if (exchange.retained is not None or initial_config['kind'] == 'absent') and [
            observed['config.toml'][key] for key in ('device', 'inode')] != exchange.staged_identity:
        raise ValueError('Staged runtime configuration identity differs after exchange')
    if exchange.staged_identity is None and observed['config.toml'] != initial_config:
        raise ValueError('Unchanged runtime configuration generation differs from preparation')
    expected_mode = (initial_config['mode'] if api.same(initial_config, plan['expected']['config.toml'])
                     else 0o600)
    if observed['config.toml']['mode'] != expected_mode:
        raise ValueError('Published runtime configuration mode differs from the prepared mode')
    if any(not api.same(observed[name], expected) for name, expected in plan['expected'].items()):
        raise ValueError('Managed readback failed')


def publish_admitted_copies(state, plan, files, copies):
    copy_rows, admitted_copies = copies
    return {name: api.publish_copy(state, row, plan['expected'][name], plan['before'][name], files.repair,
                                 admitted=admitted_copies[name])
              for name, row in copy_rows.items()}


def publish_installation(exchange, runtime, plan, fd, recovery, admission, copies):
    state = exchange.state
    api.sync_installation_directory(state)
    # A migration changes canonical resource paths; it is not a
    # selective drift repair. Reuse its validated atomic publisher.
    canonical = admission.preflight(api.ROOT / 'codex/projection-map.json')
    files = PublicationFiles(plan)
    exchange.publish(plan, recovery, canonical, files)
    copied = publish_admitted_copies(state, plan, files, copies)
    api.sync_installation_directory(runtime)
    api.projector(state, '--repair', lock_fd=fd)
    observed = files.observe(state, runtime, exchange)
    files.verify_copies(state, runtime, copied, observed)
    return observed


def publication_inputs(state, runtime, plan, result):
    admission = api.module('installation_preflight', api.ROOT / 'codex/scripts/admit-policy-fixture.py')
    copy_rows = api.managed_copy_rows(admission)
    copies = copy_rows, admit_copy_targets(state, runtime, plan, copy_rows)
    config_recovery = api.verify_config_recovery(runtime, plan, result)
    verify_hook_recovery(state, runtime, plan)
    return admission, copies, config_recovery


def apply_prepared(state, runtime, plan, result, fd):
    admission, copies, config_recovery = publication_inputs(state, runtime, plan, result)
    exchange = ConfigExchange(state, runtime, result)
    exchange.mark_applying()
    try:
        observed = publish_installation(exchange, runtime, plan, fd, config_recovery, admission, copies)
        api.save(state / 'result.json', {'status': 'applied', 'after': observed} | exchange.metadata())
        api.sync_installation_directory(state)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        exchange.record_failure(exc)
        raise
    return exchange.retained


def apply(state, digest):
    plan = api.load_plan(state, digest)
    api.verify_hook_toolchain(plan)
    runtime = Path(plan['home']) / '.codex'
    with api.installation_lock(Path(plan['home'])) as fd:
        project_review, result = recover_publication(state, runtime, plan)
        if result['status'] == 'applied':
            checked = api.check(state, digest)
            api.sync_installation_directory(state)
            return checked
        verify_publication_origin(state, runtime, plan, result, project_review)
        retained_generation = apply_prepared(state, runtime, plan, result, fd)
    return {'schema_version': 1, 'status': 'applied', 'plan_digest': digest,
        'retained_generation_path': (str(retained_generation)
            if retained_generation is not None and plan['before']['config.toml']['kind'] != 'absent' else None)}


def check_applied_records(result, plan, runtime, review):
    after = dict(result['after'])
    if review:
        after['config.toml'] = dict(after['config.toml'],
            sha256=hashlib.sha256(review['observed'].encode()).hexdigest(),
            size=len(review['observed'].encode()))
    if (result['status'] != 'applied' or set(result['after']) != set(plan['before'])
            or any(api.semantic(api.describe(runtime / name)) != api.semantic(record) for name, record in after.items())):
        raise ValueError('Installed state changed or is incomplete')


def check_projection(state, review_digest, review):
    if review:
        # The normal projector still checks every resource. Only its config
        # reader receives the explicit content pin, never a blanket skip flag.
        with api.desktop_check_environment(state, review_digest):
            api.projector(state, '--check')
    else:
        api.projector(state, '--check')


def check_recovery(state, runtime, plan, result, review):
    if 'staged_config_identity' in result:
        if not review:
            api.verify_config_recovery(runtime, plan, result)
        else:
            verify_reviewed_config_slot(result, plan)
    verify_hook_recovery(state, runtime, plan)
    admission = api.module('checked_copy_map', api.ROOT / 'codex/scripts/admit-policy-fixture.py')
    api.verify_parked_copies(state, runtime, plan, api.managed_copy_rows(admission), require_forward_journals=True)


def recovered_snapshot(state, home, plan, result, proof):
    """Read an interrupted publication as input only. Never rewrite its receipt."""
    if (result['status'] != 'failed' or 'staged_config_identity' not in result
            or not result.get('retained_generation_path') or plan['home'] != str(home)
            or 'studio' not in proof or 'reviewed_source_tree' not in proof):
        raise ValueError('Recovery requires a reviewed failed Studio exchange')
    runtime = home / '.codex'
    for name, before in plan['before'].items():
        api.verify_managed_backup(state, name, before)
    check_recovery(state, runtime, plan, result, proof)
    records = {name: api.describe(runtime / name) for name in plan['expected']}
    return checked_snapshot(plan, result, records, proof)


def checked_snapshot(plan, result, records, proof):
    import json
    pin = hashlib.sha256(json.dumps([result, records], sort_keys=True).encode()).hexdigest()
    if proof['failed_snapshot_sha256'] != pin or set(records) != set(plan['expected']):
        raise ValueError('Interrupted publication snapshot changed')
    for name, actual in records.items():
        if name != 'config.toml' and not api.same(actual, plan['expected'][name]):
            raise ValueError('Incomplete publication: ' + name)
    config = records['config.toml']
    if config['mode'] != 0o600 or config['sha256'] != proof['observed_config_sha256']:
        raise ValueError('Interrupted configuration differs from review')
    return records | {'config.toml': dict(plan['expected']['config.toml'], mode=0o600)}


def check_review(state, digest, plan, review_digest):
    if review_digest:
        return api.reviewed_desktop(state, digest, plan, review_digest), review_digest
    review = api.temporary_review(state, plan)
    return review, ('temporary-' + hashlib.sha256(review['observed'].encode()).hexdigest() if review else None)


def check(state, digest, review_digest=None):
    plan = api.load_plan(state, digest)
    api.verify_hook_toolchain(plan)
    result = api.load_result(state, plan, require_config_evidence=True)
    runtime = Path(plan['home']) / '.codex'
    review, review_digest = check_review(state, digest, plan, review_digest)
    check_applied_records(result, plan, runtime, review)
    check_projection(state, review_digest, review)
    check_recovery(state, runtime, plan, result, review)
    if (review or {}).get('temporary_projects') and api.temporary_review(state, plan) != review:
        raise ValueError('Temporary Desktop project changed during verification')
    return {'schema_version': 1, 'status': 'applied', 'plan_digest': digest,
        'temporary_projects': (review or {}).get('temporary_projects', 0),
        'retained_generation_path': (result.get('retained_generation_path')
            if plan['before']['config.toml']['kind'] != 'absent' else None)}


def restore(state, digest, review_digest=None):
    previous_scope = sys.modules.get('migration_scope')
    migration = api.module('rollback_migration_scope', api.ROOT / 'codex/scripts/migration_scope.py')
    migration._DEPLOYMENT_MODULE = api.SCOPE
    sys.modules['migration_scope'] = migration
    try:
        return api.restore_selected(state, digest, review_digest)
    finally:
        api.SCOPE._ROLLBACK_ADMISSION = None
        if previous_scope is None:
            sys.modules.pop('migration_scope', None)
        else:
            sys.modules['migration_scope'] = previous_scope


def verify_reviewed_config_slot(result, plan):
    if ('staged_config_identity' in result
            and api.describe(Path(result['retained_generation_path'])) != plan['before']['config.toml']):
        raise ValueError('Retained runtime configuration differs from the prepared generation')


def hook_recovery_pin(pin_path, require_pin):
    pin = None
    if os.path.lexists(pin_path):
        pin = api.read_json(pin_path)
        if type(pin) is not list or len(pin) != 2 or any(type(value) is not int or value < 0 for value in pin):
            raise ValueError(f'Invalid staged hook identity at {pin_path}')
    if require_pin and pin is None:
        raise ValueError(f'Missing displaced hook identity at {pin_path}')
    return pin


def check_hook_slots(slot, live, parked, before, expected, pin):
    if before['kind'] == 'absent' and live == parked == before and pin is None:
        return live, parked
    expected = dict(expected, mode=0o600)

    def is_staged(record):
        return api.same(record, expected) and [record.get('device'), record.get('inode')] == pin

    if live == before and (is_staged(parked) or pin is None and api.same(parked, expected)):
        return live, parked
    if parked == before and is_staged(live):
        return live, parked
    raise ValueError(f'Hook generation conflict preserved at {slot}')


def verify_hook_recovery(state, runtime, plan, *, require_pin=False):
    slot = state / 'publisher-backups/hooks-generation.json'
    pin_path = slot.with_name('hooks-generation-identity.json')
    before = plan['before']['hooks.json']
    expected = plan['expected']['hooks.json']
    live, parked = api.describe(runtime / 'hooks.json'), api.describe(slot)
    pin = hook_recovery_pin(pin_path, require_pin)
    if parked['kind'] == 'absent' and before['kind'] != 'absent':
        required = before['kind'] == 'file' and not api.same(before, expected) and api.same(live, expected)
        if pin is not None or required:
            raise ValueError(f'Pinned hook recovery slot is missing: {slot}')
        return None
    return check_hook_slots(slot, live, parked, before, expected, pin)
