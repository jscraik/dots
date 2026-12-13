"""Managed installation rollback."""
import hashlib
import os
import tempfile
from pathlib import Path

# Bound by the installer after it authenticates this module.
api = None


class InstallationRollback:
    """Keep recovery pins and the journal together for one locked rollback."""

    def __init__(self, state, digest, review_digest, plan, runtime):
        self.state = state
        self.digest = digest
        self.review_digest = review_digest
        self.plan = plan
        self.runtime = runtime

    def recover_publication(self):
        project_review = (api.read_json(api.ROOT / api.MACHINE_POLICY).get('project_review')
                          if (api.ROOT / api.MACHINE_POLICY).exists() else None)
        if project_review is not None and 'aikido_launcher' in project_review:
            api.verify_aikido_toolchain(project_review['aikido_launcher'], self.plan['hook_toolchain'], rollback=True)
        api.recover_rename_permissions(self.state, self.runtime)
        api.recover_copied_publication(self.state, self.runtime, self.plan['before'], self.plan['expected'])
        self.hook_recovery = api.verify_hook_recovery(self.state, self.runtime, self.plan)

    def select_plan(self):
        transition = api.policy_transition()
        self.usage_repair = transition.get('usage_directory_repair') if transition else None
        self.prepared_before = self.plan['before']
        if self.usage_repair is not None:
            # Preflight the exact inverse before restoring ANY managed target.
            api.SCOPE.usage_directory_pair(Path(self.plan['home']), self.usage_repair)
            self.plan = dict(self.plan, before=dict(self.plan['before'], **{'usage-data': self.usage_repair['old_link']}))
        self.result = api.load_result(self.state, self.plan, require_config_evidence=True)

    def check_config(self):
        self.config_recovery = None
        status = self.result['status']
        verify_applied_config = (self.review_digest is None and
            (self.plan['before']['config.toml']['kind'] == 'absent' or 'staged_config_identity' in self.result))
        if (status in {'applying', 'failed'}
                or status == 'restoring' and 'staged_config_identity' in self.result
                or verify_applied_config and status in {'applied', 'restoring'}):
            self.config_recovery = api.verify_config_recovery(self.runtime, self.plan, self.result, rollback=True)
        api.validate_rollback_predecessor(self.state, self.plan)

    def select_review(self):
        self.review = api.reviewed_desktop(self.state, self.digest, self.plan, self.review_digest)
        self.result_path = self.state / 'result.json'
        if self.review:
            if self.result['status'] != 'applied':
                raise ValueError('Desktop restoration needs the original applied receipt')
            api.verify_reviewed_config_slot(self.result, self.plan)
            self.result_path = self.state / ('desktop-' + self.review_digest + '-result.json')
            after = self.bind_review()
            if self.result_path.exists():
                # Reuse the same strict receipt parser for interrupted retries;
                # the original plan and result remain historical evidence.
                self.result = load_desktop_result(self.result_path, self.plan)
            else:
                self.result = {'status': 'applied', 'after': after}

    def bind_review(self):
        before = dict(self.plan['before'])
        before['config.toml'] = dict(before['config.toml'],
            kind='file', mode=before['config.toml'].get('mode', self.result['after']['config.toml']['mode']),
            sha256=hashlib.sha256(self.review['rollback'].encode()).hexdigest(),
            size=len(self.review['rollback'].encode()))
        after = dict(self.result['after'])
        after['config.toml'] = dict(after['config.toml'],
            sha256=hashlib.sha256(self.review['observed'].encode()).hexdigest(),
            size=len(self.review['observed'].encode()))
        self.plan = dict(self.plan, before=before, expected={name: api.semantic(row) for name, row in after.items()})
        return after

    def recover_copies(self):
        admission = api.module('rollback_copy_map', api.ROOT / 'codex/scripts/admit-policy-fixture.py')
        self.copy_rows = api.managed_copy_rows(admission)
        if os.path.lexists(api.copy_journal(self.state, True)):
            if self.result['status'] != 'restoring':
                raise ValueError('Managed copy recovery needs the original rollback receipt')
            api.recover_copied_publication(self.state, self.runtime, self.result['after'],
                {name: api.semantic(record) for name, record in self.plan['before'].items()}, rollback=True)
        self.recovery_metadata = {key: self.result[key] for key in (
            'retained_generation_path', 'rollback_retained_generation_path') if key in self.result}
        if self.config_recovery is not None and 'staged_config_identity' in self.result:
            self.recovery_metadata['staged_config_identity'] = self.result['staged_config_identity']

    def cancel_preparation(self):
        if self.result['status'] == 'prepared':
            self.observed = {name: api.describe(self.runtime / name) for name in self.plan['before']}
            if self.observed != self.prepared_before:
                raise ValueError('Prepared targets changed; no restoration attempted')
            if self.usage_repair is None:
                api.save(self.state / 'result.json', {'status': 'rolled_back', 'after': self.observed, 'recovering_partial_copies': True, 'inverse_copies': []})
                api.sync_installation_directory(self.state)
                return {'schema_version': 1, 'status': 'rolled_back', 'writes': 0}
            self.result = {'status': 'restoring', 'after': self.observed, 'recovering_partial_copies': True}

    def check_completed(self):
        if self.inverse_copies is None:
            raise ValueError('Completed rollback lacks its copy inventory')
        if 'hooks.json' in self.inverse_copies:
            api.verify_hook_recovery(self.state, self.runtime, self.plan, require_pin=True)
        changed = api.verify_parked_copies(self.state, self.runtime, self.plan, self.plan['before'], rollback=True,
            completed_rollback=True, retained_config=self.recovery_metadata.get('rollback_retained_generation_path'),
            inverse_copies=self.inverse_copies)
        if changed is not None:
            if str(changed) != self.recovery_metadata.get('rollback_retained_generation_path'):
                raise ValueError(f'Unrecorded changed config generation: {changed}')
            self.recovery_metadata['rollback_retained_generation_changed'] = True

    def check_journals(self):
        if self.result['status'] not in {'applied', 'restoring', 'rolled_back', 'applying', 'failed'}:
            raise ValueError('Invalid rollback state')
        self.observed = self.result['after']
        self.partial_apply = self.result['status'] in {'applying', 'failed'}
        self.recovering_partial_copies = self.partial_apply or self.result.get('recovering_partial_copies', False)
        self.verified_copies = {}
        self.inverse_copies = self.result.get('inverse_copies')
        if self.result['status'] == 'rolled_back':
            self.check_completed()
        if self.result['status'] in {'applied', 'restoring', 'rolled_back'}:
            api.verify_parked_copies(self.state, self.runtime, self.plan, self.copy_rows,
                require_forward_journals=not self.recovering_partial_copies, required_forward_copies=self.inverse_copies or ())

    def interrupted_copies(self):
        if self.partial_apply:
            self.verified_copies = {name: api.verify_copy_generation(
                self.state, self.runtime / name, self.plan['before'][name], self.plan['expected'][name],
                prepared_identity=self.plan.get('directory_identities', {}).get(name)) for name in self.copy_rows}
            self.observed = {name: (self.verified_copies[name][1] if name in self.verified_copies else api.describe(self.runtime / name))
                        for name in self.plan['before']}
            if any(api.semantic(record) != api.semantic(self.plan['before'][name]) and
                   not api.same(record, self.plan['expected'][name]) for name, record in self.observed.items()):
                raise ValueError('Interrupted targets changed; backup retained')

    def resumed_copies(self):
        self.current = {name: api.describe(self.runtime / name) for name in self.plan['before']}
        if self.result['status'] == 'restoring':
            already_restored = {name for name in self.inverse_copies or ()
                                if api.semantic(self.current[name]) == api.semantic(self.plan['before'][name])}
            api.verify_parked_copies(self.state, self.runtime, self.plan, self.plan['before'], rollback=True, inverse_copies=already_restored)
        if self.recovering_partial_copies and self.result['status'] == 'restoring':
            # Only copies that still need restoration must retain their exact forward generation.
            self.verified_copies = {name: api.verify_copy_generation(
                self.state, self.runtime / name, self.plan['before'][name], self.plan['expected'][name]) for name in self.copy_rows
                if api.semantic(self.current[name]) != api.semantic(self.plan['before'][name])}

    def check_generations(self):
        for name, generation in self.verified_copies.items():
            if (api.copy_identity(self.runtime / name), self.current[name]) != generation:
                raise ValueError(f'Managed copy changed before restoration: {name}')
        if self.config_recovery is not None and self.current['config.toml'] != self.config_recovery[0]:
            raise ValueError('Staged runtime configuration changed before restoration')
        if self.hook_recovery is not None and self.current['hooks.json'] != self.hook_recovery[0]:
            raise ValueError('Hook generation changed before restoration')

    def check_parked_config(self):
        self.forward_config = self.recovery_metadata.get('retained_generation_path')
        original_config = self.plan['before']['config.toml']
        self.parked_predecessor = (self.forward_config is not None and original_config['kind'] == 'file' and not self.review
                              and api.describe(Path(self.forward_config)) == original_config)
        if (self.parked_predecessor and self.current['config.toml'] != original_config
                and api.semantic(self.current['config.toml']) == api.semantic(original_config)):
            raise ValueError(f'Predecessor config inode remains parked at {self.forward_config}')

    def check_backups(self):
        for name, before in self.plan['before'].items():
            if api.semantic(self.current[name]) != api.semantic(before) and api.semantic(self.current[name]) != api.semantic(self.observed[name]):
                raise ValueError('Newer managed state detected; backup retained')
        for name, before in self.plan['before'].items():
            if api.semantic(self.current[name]) != api.semantic(before) and not (self.review and name == 'config.toml'):
                api.verify_managed_backup(self.state, name, before)

    def record_intent(self):
        if self.inverse_copies is None:
            # Capture only copies this rollback must displace. Keep this intent across interruptions.
            journalled = set(self.copy_rows) | ({'config.toml', 'hooks.json'} & self.plan['before'].keys())
            self.inverse_copies = sorted(name for name in journalled
                if api.semantic(self.current[name]) != api.semantic(self.plan['before'][name]))
        self.observed = self.current  # Bind exchanges to this verified generation, including prior rollback copies.
        self.save_restoring()

    def save_restoring(self):
        record = {'status': 'restoring', 'after': self.observed, 'inverse_copies': self.inverse_copies, **self.recovery_metadata}
        if self.recovering_partial_copies:
            record['recovering_partial_copies'] = True
        api.save(self.result_path, record)
        api.sync_installation_directory(self.state)

    def restore_targets(self):
        self.repair = api.module('restoration_exchange', api.ROOT / 'codex/scripts/repair-runtime-config-drift.py')
        for name, before in reversed(list(self.plan['before'].items())):
            self.restore_target(name, before)

    def check_target(self, name, target):
        original = api.copy_identity(target)
        actual = api.describe(target)
        if name in self.verified_copies and (original, actual) != self.verified_copies[name]:
            raise ValueError(f'Managed copy changed during restoration: {name}')
        if name == 'hooks.json' and self.hook_recovery is not None and api.verify_hook_recovery(self.state, self.runtime, self.plan) != self.hook_recovery:
            raise ValueError('Hook generation changed during restoration')
        if name == 'config.toml' and self.config_recovery is not None:
            if api.verify_config_recovery(self.runtime, self.plan, self.result, rollback=True) != self.config_recovery:
                raise ValueError('Staged runtime configuration changed during restoration')
        return original, actual

    def needs_restore(self, name, before, actual, reuse_config):
        if api.semantic(actual) == api.semantic(before):
            if reuse_config and actual != before:
                raise ValueError(f'Predecessor config inode remains parked at {self.forward_config}')
            return False
        if actual != self.observed[name]:
            raise ValueError('Target changed during restoration')
        return True

    def record_retired_config(self, path):
        self.recovery_metadata['rollback_retained_generation_path'] = str(path)
        self.save_restoring()

    def retire_target(self, name, target, original):
        if name == 'config.toml':
            api.retire_created_target(target, self.state, self.observed[name], identity=original,
                                  before_move=self.record_retired_config)
        elif name == 'hooks.json' and self.hook_recovery is not None:
            api.retire_created_target(target, self.state, self.observed[name], identity=original,
                                  recovery_slot=self.state / 'publisher-backups/hooks-generation.json')
        else:
            api.retire_created_target(target, self.state, self.observed[name], identity=original)

    def restore_usage(self):
        if api.SCOPE.usage_directory_pair(Path(self.plan['home']), self.usage_repair) != 'migrated':
            raise ValueError('Usage repair changed before restoration')
        api.SCOPE.exchange_usage_directory(Path(self.plan['home']), self.usage_repair)
        if api.SCOPE.usage_directory_pair(Path(self.plan['home']), self.usage_repair) != 'original':
            raise ValueError('Usage restoration readback failed')

    def select_replacement(self, name, before, reuse_config):
        reuse_hook = name == 'hooks.json' and self.hook_recovery is not None and self.hook_recovery[1] == before
        if reuse_hook:
            staging = self.state / 'publisher-backups'
            staged = staging / 'hooks-generation.json'
        elif reuse_config:
            staged = Path(self.forward_config)
        else:
            staging = Path(tempfile.mkdtemp(prefix='.restore-', dir=self.state))
            staged = staging / name
            self.stage_backup(name, before, staged)
        return staged, reuse_hook

    def stage_backup(self, name, before, staged):
        if before['kind'] == 'symlink':
            staged.symlink_to(before['link'])
        elif before['kind'] == 'file':
            raw = (self.review['rollback'].encode() if self.review and name == 'config.toml'
                   else api.SCOPE.read_regular(self.state / 'backups' / name))
            if hashlib.sha256(raw).hexdigest() != before['sha256']:
                raise ValueError('Managed backup changed')
            api.write(staged, raw, before['mode'])
        elif before['kind'] == 'directory' and 'files' in before:
            api.copy_resource(self.state / 'backups' / name, staged)
            if api.describe(staged) != before:
                raise ValueError('Managed directory backup changed')
        else:
            raise ValueError('Runtime directories are never replaced')

    def record_exchange(self, name, target, before, actual, original, staged, reuse_config, reuse_hook):
        staging = staged.parent
        retain_config = name == 'config.toml' and actual['kind'] == 'file'
        if retain_config:
            self.recovery_metadata['rollback_retained_generation_path'] = str(staged)
            self.save_restoring()
        if api.copy_identity(target) != original or api.describe(target) != actual:
            raise ValueError('Target changed before restoration exchange')
        replacement = ([before['device'], before['inode']] if reuse_config or reuse_hook
                       else api.copy_identity(staged))
        api.sync_installation_directory(staging)
        api.record_copied_publication(self.state, staging, name, original, replacement, rollback=True,
                                  config_slot=staged.name if reuse_config else None)

    def exchange(self, name, before, staged, target, reuse):
        with api.renameable_directories(self.state, staged, target):
            if reuse and api.describe(staged) != before:
                raise ValueError(f'Parked predecessor changed before restoration: {staged}')
            if name == 'config.toml' and self.config_recovery is not None:
                if api.verify_config_recovery(self.runtime, self.plan, self.result, rollback=True) != self.config_recovery:
                    raise ValueError('Staged runtime configuration changed before exchange')
            if name == 'hooks.json' and self.hook_recovery is not None and api.verify_hook_recovery(self.state, self.runtime, self.plan) != self.hook_recovery:
                raise ValueError('Hook generation changed before restoration exchange')
            self.repair._exchange_paths(staged, target)

    def confirm_exchange(self, name, before):
        if name == 'config.toml' and self.config_recovery is not None:
            api.verify_config_recovery(self.runtime, self.plan, self.recovery_metadata, rollback=True)
        api.recover_copied_publication(self.state, self.runtime, {name: self.observed[name]},
                                  {name: api.semantic(before)}, rollback=True)

    def restore_target(self, name, before):
        target = self.runtime / name
        original, actual = self.check_target(name, target)
        reuse_config = name == 'config.toml' and self.parked_predecessor
        if not self.needs_restore(name, before, actual, reuse_config):
            return
        if before['kind'] == 'absent':
            return self.retire_target(name, target, original)
        if name == 'usage-data' and self.usage_repair is not None:
            return self.restore_usage()
        staged, reuse_hook = self.select_replacement(name, before, reuse_config)
        self.record_exchange(name, target, before, actual, original, staged, reuse_config, reuse_hook)
        self.exchange(name, before, staged, target, reuse_config or reuse_hook)
        self.confirm_exchange(name, before)

    def readback(self):
        if self.config_recovery is not None:
            api.verify_config_recovery(self.runtime, self.plan, self.recovery_metadata, rollback=True)
        if self.hook_recovery is not None or 'hooks.json' in self.inverse_copies:
            api.verify_hook_recovery(self.state, self.runtime, self.plan, require_pin='hooks.json' in self.inverse_copies)
        restored = {name: api.describe(self.runtime / name) for name in self.plan['before']}
        if any(api.semantic(restored[name]) != api.semantic(before) for name, before in self.plan['before'].items()):
            raise ValueError('Restoration readback failed')
        api.verify_parked_copies(self.state, self.runtime, self.plan, self.copy_rows,
            require_forward_journals=not self.recovering_partial_copies, required_forward_copies=self.inverse_copies)
        api.verify_parked_copies(self.state, self.runtime, self.plan, self.plan['before'], rollback=True,
                             retained_config=self.recovery_metadata.get('rollback_retained_generation_path'),
                             inverse_copies=self.inverse_copies)
        return restored

    def complete(self):
        restored = self.readback()
        completed = {'status': 'rolled_back', 'after': restored, 'inverse_copies': self.inverse_copies, **self.recovery_metadata}
        if self.recovering_partial_copies:
            completed['recovering_partial_copies'] = True
        api.save(self.result_path, completed)
        api.sync_installation_directory(self.state)

    def check_targets(self):
        self.check_journals()
        self.interrupted_copies()
        self.resumed_copies()
        self.check_generations()
        self.check_parked_config()
        self.check_backups()

    def run(self):
        self.recover_publication()
        self.select_plan()
        self.check_config()
        self.select_review()
        self.recover_copies()
        cancelled = self.cancel_preparation()
        if cancelled:
            return cancelled
        self.check_targets()
        self.finish()
        return {'schema_version': 1, 'status': 'rolled_back', 'plan_digest': self.digest, **self.recovery_metadata}

    def finish(self):
        if self.result['status'] == 'rolled_back':
            api.sync_installation_directory(self.state)
            return
        self.record_intent()
        self.restore_targets()
        self.complete()


def restore_selected(state, digest, review_digest=None):
    plan = api.load_plan(state, digest)
    runtime = Path(plan['home']) / '.codex'
    with api.installation_lock(Path(plan['home'])):
        return InstallationRollback(state, digest, review_digest, plan, runtime).run()


def load_desktop_result(path, plan):
    result = api.read_json(path)
    fields = {'status', 'after'}
    if (not isinstance(result, dict) or not fields <= set(result)
            or set(result) - fields - {'rollback_retained_generation_path', 'inverse_copies'}
            or result['status'] not in {'restoring', 'rolled_back'}
            or not isinstance(result['after'], dict) or set(result['after']) != set(plan['before'])):
        raise ValueError('Invalid Desktop recovery receipt')
    api.validate_recovery_metadata(result, path.parent, plan)
    for name, row in result['after'].items():
        if (api.semantic(row) != api.semantic(plan['before'][name])
                and (result['status'] != 'restoring' or api.semantic(row) != plan['expected'][name])):
            raise ValueError('Desktop recovery receipt disagrees with the reviewed targets')
    return result
