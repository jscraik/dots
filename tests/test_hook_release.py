"""Exercise bounded hook publication and recovery on a disposable runtime."""

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


def disposable_home():
    root = Path("/tmp").resolve()
    preferred = Path(tempfile.gettempdir()).resolve()
    return tempfile.TemporaryDirectory(dir=preferred if preferred.is_relative_to(root) else root)


def load_release():
    source = Path(__file__).resolve().parents[1] / 'scripts/install-codex-hooks.py'
    spec = importlib.util.spec_from_file_location('hook_release_test', source)
    release = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(release)
    return release


class HookReleaseTests(unittest.TestCase):
    def setUp(self):
        self.release = load_release()
        self.home = Path(self.enterContext(disposable_home())).resolve()
        self.runtime = self.home / '.codex'
        self.runtime.mkdir()
        self.state = self.home / 'release'
        self.staging = self.state / self.release.STAGING
        self.staging.mkdir(parents=True)
        locks = self.home / '.local/state/dots'
        locks.mkdir(parents=True)
        (locks / 'installation.lock').touch(mode=0o600)
        helpers = self.home / 'fixture-helpers'
        helpers.mkdir()
        helpers_to_copy = (p.name for p in (self.release.ROOT / 'codex/scripts').glob('runtime_repair_*.py'))
        for name in ('repair-runtime-config-drift.py', 'migration_scope.py', 'desktop_compatibility.py', *helpers_to_copy):
            shutil.copyfile(self.release.ROOT / 'codex/scripts' / name, helpers / name)
        with mock.patch.dict(os.environ, {'HOME': str(self.home), 'DOTS_TEST_HOME': str(self.home)}, clear=True):
            helper = self.release.INSTALLER.module(
                'fixture_exchange', helpers / 'repair-runtime-config-drift.py')
        self.exchange = helper._exchange_paths

    def test_source_rejects_policy_or_registration_changes(self):
        for name in ('codex/config.toml', 'codex/templates/hooks.json', 'codex/rules/default.rules'):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'unrelated source change'):
                self.release.selected_changes({'files': []}, {'files': [{'path': name}]})

    def test_selected_historical_checkout_must_be_registered(self):
        self.assertEqual(self.release.registered_worktree(self.release.ROOT), self.release.ROOT)
        with self.assertRaisesRegex(ValueError, 'registered worktree'):
            self.release.registered_worktree(self.home)

    def test_historical_checkout_cannot_replace_receipt_identity(self):
        (self.state / 'hook-plan.json').write_text('{"revision":"signed"}')
        with mock.patch.object(self.release, 'verified_source') as source:
            with self.assertRaisesRegex(ValueError, 'digest mismatch'):
                self.release.load_release(self.home, self.state, 'wrong', source_root=self.home)
            source.assert_not_called()

    def stage(self):
        for parent, text in ((self.runtime, 'old'), (self.staging, 'new')):
            for name in ('hooks', 'scripts'):
                target = parent / name
                target.mkdir()
                (target / 'fixture').write_text(text)
            (parent / self.release.REFERENCE).write_text(text)
        self.plan = {edge: {name: self.release.snapshot(parent / name) for name in self.release.TARGETS}
                     for edge, parent in (('before', self.runtime), ('after', self.staging))}
        self.plan['revision'] = 'fixture'

    def test_apply_and_rollback_preserve_newer_desktop_config(self):
        self.stage()
        config = self.runtime / 'config.toml'
        config.write_text('# active config\n')
        inode = config.stat().st_ino
        self.assertEqual(self.release.publish(self.home, self.state, self.plan, 'apply', self.exchange)['status'], 'applied')
        config.write_text('# independently changed\n')
        self.assertEqual(self.release.publish(self.home, self.state, self.plan, 'check', self.exchange)['status'], 'applied')
        self.assertEqual(self.release.publish(self.home, self.state, self.plan, 'rollback', self.exchange)['status'], 'rolled_back')
        self.assertEqual(config.read_text(), '# independently changed\n')
        self.assertEqual(config.stat().st_ino, inode)
        self.assertEqual((self.runtime / 'hooks/fixture').read_text(), 'old')
        self.assertEqual((self.runtime / self.release.REFERENCE).read_text(), 'old')

    def test_staging_change_refuses_before_any_exchange(self):
        self.stage()
        (self.staging / 'scripts/fixture').write_text('changed')
        with self.assertRaisesRegex(ValueError, 'changed outside the release'):
            self.release.publish(self.home, self.state, self.plan, 'apply', self.exchange)
        self.assertEqual((self.runtime / 'hooks/fixture').read_text(), 'old')

    def test_mount_number_drift_keeps_publication_blocked(self):
        self.stage()
        self.release.publish(self.home, self.state, self.plan, 'apply', self.exchange)
        for edge in ('before', 'after'):
            for row in self.plan[edge].values():
                row['identity'][0] += 100
                if 'device' in row['record']:
                    row['record']['device'] += 100
        with self.assertRaisesRegex(ValueError, 'release is intact but filesystem device changed'):
            self.release.publish(self.home, self.state, self.plan, 'check', self.exchange)
        with self.assertRaisesRegex(ValueError, 'changed outside the release'):
            self.release.publish(self.home, self.state, self.plan, 'rollback', self.exchange)
        (self.runtime / 'hooks/fixture').write_text('updated')
        with self.assertRaisesRegex(ValueError, 'changed outside the release'):
            self.release.publish(self.home, self.state, self.plan, 'check', self.exchange)

    def test_device_recovery_can_rollback_and_restore_without_touching_consent(self):
        self.stage()
        config = self.runtime / 'config.toml'
        config.write_text('[hooks.state.fixture]\nenabled = false\n')
        before = self.release.snapshot(config)
        self.release.publish(self.home, self.state, self.plan, 'apply', self.exchange)
        old_device = self.plan['before']['hooks']['identity'][0]
        self.plan = self.release.rebind_plan(self.plan, old_device, old_device + 100)
        receipt = self.release.record_device_recovery(self.home, self.state, self.plan, 'original')
        pin = receipt['device_recovery_sha256']
        with self.assertRaisesRegex(ValueError, 'does not match this release'):
            self.release.load_device_recovery(self.state, self.plan, 'other', pin)
        recovered = self.release.load_device_recovery(self.state, self.plan, 'original', pin)
        for action, status in (('check', 'applied'), ('rollback', 'rolled_back'), ('apply', 'applied')):
            result = self.release.publish(self.home, self.state, recovered, action, self.exchange)
            self.assertEqual(result['status'], status)
            self.assertEqual(self.release.snapshot(config), before)

    def test_check_cli_preserves_runtime_on_wrong_digest(self):
        self.stage()
        self.release.publish(self.home, self.state, self.plan, 'apply', self.exchange)
        root = self.home / 'source'
        shutil.copytree(self.release.ROOT / 'codex/scripts', root / 'codex/scripts')
        (root / 'scripts').mkdir()
        for name in ('install-codex.py', 'install-codex-hooks.py', 'hook_publication.py'):
            shutil.copyfile(self.release.ROOT / 'scripts' / name, root / 'scripts' / name)
        # Substitute machine identity and sealed-package dependencies only in this disposable copy.
        with (root / 'scripts/install-codex-hooks.py').open('a') as fixture:
            fixture.write("""
from unittest.mock import Mock
SCOPE.target_home = lambda home, mode: home
verified_source = Mock(return_value={})
INSTALLER.read_json = Mock(return_value={})
INSTALLER.sealed_state = Mock(return_value={'before': {'config.toml': {'kind': 'absent'}}})
INSTALLER.hook_toolchain_snapshot = Mock(return_value={})
INSTALLER.module = Mock()
release_source = Mock()
verify_policy_files = Mock()
verify_targets = Mock()
verify_registration = Mock()
""")
        raw = json.dumps(self.plan | dict(home=str(self.home), previous=str(self.home),
                                         previous_marker='1' * 64, previous_package='old', package='new')).encode()
        (self.state / 'hook-plan.json').write_bytes(raw)
        for digest, code in ((hashlib.sha256(raw).hexdigest(), 0), ('0' * 64, 1)):
            result = subprocess.run([sys.executable, '-B', 'scripts/install-codex.py', 'check',
                                     '--state-dir', str(self.state), '--plan-digest', digest],
                                    cwd=root, env={'HOME': str(self.home), 'PATH': os.environ['PATH']},
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, code, result.stderr + result.stdout)
            output = json.loads(result.stdout)
            self.assertEqual(output['status'], 'blocked' if code else 'applied')
            if code:
                self.assertIn('Hook release plan digest mismatch', output['reason'])
            for name in self.release.TARGETS:
                self.assertEqual(self.release.snapshot(self.runtime / name), self.plan['after'][name])

        old = self.plan['before']['hooks']['identity'][0]
        legacy = self.release.rebind_plan(self.plan, old, old + 100)
        raw = json.dumps(legacy | dict(home=str(self.home), previous=str(self.home),
                                       previous_package='old', package='new')).encode()
        (self.state / 'hook-plan.json').write_bytes(raw)
        command = [sys.executable, '-B', 'scripts/install-codex.py', 'check',
                   '--state-dir', str(self.state), '--plan-digest', hashlib.sha256(raw).hexdigest()]
        for flags, expected in ((['--record-device-recovery'], 'recorded'), ([], 'blocked')):
            result = subprocess.run(command + flags, cwd=root, env={'HOME': str(self.home), 'PATH': os.environ['PATH']},
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0 if flags else 1, result.stderr + result.stdout)
            self.assertEqual(json.loads(result.stdout)['status'], expected, result.stdout)

    def test_retry_syncs_already_exchanged_directories(self):
        self.stage()
        sync = self.release.INSTALLER
        with (mock.patch.object(sync, 'renameable_directories'),
              mock.patch.object(sync, 'sync_installation_directory', side_effect=OSError('sync failed'))):
            with self.assertRaisesRegex(OSError, 'sync failed'):
                self.release.publish(self.home, self.state, self.plan, 'apply', self.exchange)
        self.assertEqual((self.runtime / 'hooks/fixture').read_text(), 'new')
        events = []

        def exchange(source, target):
            events.append(('exchange', target.name))
            self.exchange(source, target)

        with mock.patch.object(sync, 'sync_installation_directory', side_effect=events.append):
            self.release.publish(self.home, self.state, self.plan, 'apply', exchange)
        index = events.index(('exchange', 'scripts'))
        self.assertEqual(events[:2], [self.runtime, self.staging])
        self.assertGreaterEqual(index, 2)

    def test_device_recovery_requires_one_device_change(self):
        self.stage()
        old = self.plan['before']['hooks']['identity'][0]
        stale = self.release.rebind_plan(self.plan, old, old + 100)
        self.release.publish(self.home, self.state, self.plan, 'apply', self.exchange)
        stale['before']['scripts']['identity'][0] += 1
        with self.assertRaisesRegex(ValueError, 'inconsistent device identity'):
            self.release.record_device_recovery(self.home, self.state, stale, 'original')
        self.assertEqual(list(self.state.glob('hook-device-recovery-*.json')), [])

    def test_full_update_recognises_overlay_before_reading_full_receipts(self):
        (self.runtime / self.release.REFERENCE).write_bytes(self.release.reference_bytes(self.state))
        (self.state / self.release.INSTALLER.HOOK_RELEASE_PLAN).write_text('{}')
        with self.assertRaisesRegex(ValueError, 'Roll back the active hook release'):
            self.release.INSTALLER.verify_previous(self.home)

    def test_rollback_recovers_interrupted_publication(self):
        self.stage()
        (self.staging / 'hooks').chmod(0o500)
        self.plan['after']['hooks'] = self.release.snapshot(self.staging / 'hooks')

        def interrupt(staged, target):
            if target.name == 'scripts':
                raise RuntimeError('interrupted second exchange')
            self.exchange(staged, target)

        with self.assertRaisesRegex(RuntimeError, 'interrupted second exchange'):
            self.release.publish(self.home, self.state, self.plan, 'apply', interrupt)
        self.assertEqual((self.runtime / 'hooks/fixture').read_text(), 'new')
        self.assertEqual((self.runtime / self.release.REFERENCE).read_text(), 'old')
        device = self.plan['before']['hooks']['identity'][0]
        stale = self.release.rebind_plan(self.plan, device, device + 100)
        journal = self.state / 'rename-modes.json'
        paths = [str(parent / 'hooks') for parent in (self.staging, self.runtime)]
        record = self.plan['after']['hooks']
        entry = {'paths': paths, 'device': device + 100, 'inode': record['identity'][1],
                 'mode': record['record']['mode']}
        journal.write_text(json.dumps({'schema_version': 1, 'entries': [entry]}))
        journal.chmod(0o600)
        (self.runtime / 'hooks').chmod(0o700)
        original = (self.runtime / 'hooks/fixture').read_bytes()
        (self.runtime / 'hooks/fixture').write_text('unexpected')
        with self.assertRaisesRegex(ValueError, 'changed outside the release'):
            self.release.record_device_recovery(self.home, self.state, stale, 'original')
        self.assertTrue(journal.exists())
        (self.runtime / 'hooks/fixture').write_bytes(original)
        live = self.runtime / 'hooks'
        for recorded in (device + 100, device):
            entry['device'] = recorded
            journal.write_text(json.dumps({'schema_version': 1, 'entries': [entry]}))
            journal.chmod(0o600)
            live.chmod(0o701)
            with self.assertRaisesRegex(ValueError, 'recovery target changed'):
                self.release.publish(self.home, self.state, stale, 'check', self.exchange)
            self.assertEqual(live.stat().st_mode & 0o777, 0o701)
            self.assertTrue(journal.exists())
            live.chmod(0o700)
            with self.assertRaisesRegex(ValueError, 'release is intact but filesystem device changed'):
                self.release.publish(self.home, self.state, stale, 'check', self.exchange)
            self.assertEqual(live.stat().st_mode & 0o777, 0o500)
            self.assertFalse(journal.exists())
        # A later interrupted retry recorded a different intermediate device.
        entry['device'] = device + 200
        state_id = [entry['device'], self.state.stat().st_ino]
        journal.write_text(json.dumps({'schema_version': 2, 'state_identity': state_id, 'entries': [entry]}))
        journal.chmod(0o600)
        live.chmod(0o700)
        receipt = self.release.record_device_recovery(self.home, self.state, stale, 'original')
        self.assertFalse(journal.exists())
        self.assertEqual((self.runtime / 'hooks').stat().st_mode & 0o777, 0o500)
        recovered = self.release.load_device_recovery(self.state, stale, 'original', receipt['device_recovery_sha256'])
        self.assertEqual(self.release.publish(self.home, self.state, recovered, 'rollback', self.exchange)['status'], 'rolled_back')
        self.assertEqual((self.runtime / 'hooks/fixture').read_text(), 'old')


class HookReleaseBackupTests(unittest.TestCase):
    def setUp(self):
        fixture = disposable_home()
        self.home = Path(self.enterContext(fixture)).resolve()
        self.prior = self.home / "prior"
        self.backup = self.prior / "backups/config.toml"
        self.backup.parent.mkdir(parents=True)
        self.backup.write_bytes(b'model = "fixture"\n')
        self.state = self.home / "successor"
        self.release = load_release()

    def marker(self):
        content = self.backup.read_bytes()
        record = {
            "kind": "file",
            "sha256": hashlib.sha256(content).hexdigest(),
            "size": len(content),
        }
        return {
            "before": {"config.toml": record},
            "files": [],
            "package_digest": "fixture",
        }

    def release_patches(self, marker):
        return mock.patch.multiple(
            self.release,
            verified_source=mock.Mock(return_value={}),
            active_predecessor=mock.Mock(return_value=(self.prior, marker)),
            release_source=mock.Mock(return_value=[]),
            snapshot=mock.Mock(return_value={"identity": [1, 1], "record": {}}),
            verify_targets=mock.DEFAULT,
            verify_registration=mock.DEFAULT,
            materialize=mock.Mock(return_value={"package_digest": "fixture"}),
            verify_policy_files=mock.DEFAULT,
        )

    def installer_patches(self):
        return mock.patch.multiple(
            self.release.INSTALLER,
            sealed_state=mock.Mock(return_value={"package_digest": "fixture"}),
            copy_resource=mock.DEFAULT,
            sync_installation_directory=mock.DEFAULT,
        )

    def prepare(self, marker):
        with self.release_patches(marker), self.installer_patches():
            return self.release.prepare(self.home, self.state, "fixture", "1" * 64)

    def normalize(self, marker):
        installer = self.release.INSTALLER
        context = {"before": marker["before"], "state_dir": str(self.state)}
        original = 'model = "fixture"\n'
        with (
            mock.patch.object(
                installer, "effective_previous_review", return_value=None
            ),
            mock.patch.object(installer.SCOPE, "context", return_value=context),
            mock.patch.object(installer, "update_desktop_text", return_value=original),
        ):
            return installer.normalized_desktop_update(original, original)

    def write_load_state(self, source):
        self.state.mkdir()
        self.release.retain_config_backup(self.state, self.backup.read_bytes())
        (self.state / 'origin.json').write_text(json.dumps(source))
        toolchain = self.state / 'payload/codex/scripts/.hook-toolchain.json'
        toolchain.parent.mkdir(parents=True)
        toolchain.write_text(json.dumps({'tool': 'fixture'}))
        plan = {'home': str(self.home), 'revision': 'fixture', 'previous': str(self.prior),
                'previous_marker': '1' * 64, 'previous_package': 'old',
                'package': 'new', 'before': {}, 'after': {}}
        path = self.state / self.release.INSTALLER.HOOK_RELEASE_PLAN
        path.write_text(json.dumps(plan))
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def load_patches(self, source):
        return mock.patch.multiple(
            self.release, verified_source=mock.Mock(return_value=source),
            release_source=mock.Mock(return_value=[]), verify_policy_files=mock.DEFAULT,
            verify_targets=mock.DEFAULT, verify_registration=mock.DEFAULT,
        )

    def installer_load_patches(self, marker):
        return mock.patch.multiple(
            self.release.INSTALLER, sealed_state=mock.Mock(return_value=marker),
            hook_toolchain_snapshot=mock.Mock(return_value={'tool': 'fixture'}),
        )

    def load_candidate(self, marker, source, digest, operation='check'):
        with self.load_patches(source), self.installer_load_patches(marker):
            return self.release.load_release(self.home, self.state, digest, operation=operation)

    def source(self):
        return {'root': str(self.home / 'source'), 'revision': 'fixture', 'tree': 'fixture', 'files': []}

    def test_prepared_successor_retains_the_config_baseline(self):
        marker = self.marker()
        self.prepare(marker)
        plan = self.state / self.release.INSTALLER.HOOK_RELEASE_PLAN
        self.assertEqual(json.loads(plan.read_bytes())["previous_marker"], "1" * 64)
        self.assertEqual(self.normalize(marker), ('model = "fixture"\n', None))

    def test_transition_is_rejected_before_successor_creation(self):
        marker = self.marker()
        marker["files"] = [{"path": "codex/.policy-transition.json"}]
        with self.assertRaisesRegex(ValueError, "policy transition"):
            self.prepare(marker)
        self.assertFalse(self.state.exists())

    def test_legacy_plan_can_only_roll_back(self):
        plan = {"previous_package": "old"}
        with mock.patch.object(self.release.INSTALLER, "sealed_state") as seal:
            for action in ("apply", "check"):
                with self.assertRaisesRegex(ValueError, "marker"):
                    self.release.predecessor_seal(self.home, self.prior, plan, action)
            self.release.predecessor_seal(self.home, self.prior, plan, "rollback")
            seal.assert_called_once_with(self.prior, self.home, package_digest="old", marker_digest=None)

    def sealed_fixture(self):
        payload = self.prior / "payload"
        path = payload / "codex/.deployment.json"
        path.parent.mkdir(parents=True)
        package = self.release.SCOPE.identity([])
        marker = dict(home=str(self.home), state_dir=str(self.prior), files=[], package_digest=package)
        path.write_text(json.dumps(marker))
        payload.chmod(0o500)
        self.addCleanup(payload.chmod, 0o700)
        path.parent.chmod(0o500)
        self.addCleanup(path.parent.chmod, 0o700)
        return path, dict(previous_package=package, previous_marker=hashlib.sha256(path.read_bytes()).hexdigest())

    def test_each_operation_rechecks_the_reviewed_marker(self):
        path, plan = self.sealed_fixture()
        scope = self.release.INSTALLER.SCOPE
        with mock.patch.object(scope, "validate_marker_shape"):
            self.release.predecessor_seal(self.home, self.prior, plan, "check")
        path.write_bytes(path.read_bytes() + b" ")
        for operation in ("apply", "check", "rollback"):
            with self.subTest(operation=operation), mock.patch.object(scope, "validate_marker_shape"):
                with self.assertRaisesRegex(ValueError, "package changed"):
                    self.release.predecessor_seal(self.home, self.prior, plan, operation)

    def test_changed_predecessor_backup_blocks_preparation(self):
        marker = self.marker()
        self.backup.write_bytes(b'model = "altered"\n')
        with self.assertRaisesRegex(ValueError, "backup"):
            self.prepare(marker)
        self.assertFalse(self.state.exists())

    def test_missing_predecessor_backup_blocks_preparation(self):
        marker = self.marker()
        self.backup.unlink()
        with self.assertRaisesRegex(ValueError, "backup is missing"):
            self.prepare(marker)
        self.assertFalse(self.state.exists())

    def test_absent_initial_configuration_needs_no_backup(self):
        marker = self.marker()
        marker["before"]["config.toml"] = {"kind": "absent"}
        self.prepare(marker)
        self.assertFalse((self.state / "backups").exists())
        self.assertEqual(self.normalize(marker), ('model = "fixture"\n', None))

    def test_load_rejects_a_changed_successor_backup(self):
        marker, source = self.marker(), self.source()
        digest = self.write_load_state(source)
        copied = self.state / 'backups/config.toml'
        copied.chmod(0o600)
        copied.write_bytes(b'model = "altered"\n')
        for operation in ('apply', 'check'):
            with self.subTest(operation=operation), self.assertRaisesRegex(ValueError, 'backup changed'):
                self.load_candidate(marker, source, digest, operation)

    def test_load_rejects_a_missing_successor_backup(self):
        marker, source = self.marker(), self.source()
        digest = self.write_load_state(source)
        (self.state / 'backups/config.toml').unlink()
        with self.assertRaisesRegex(ValueError, 'backup is missing'):
            self.load_candidate(marker, source, digest)

    def test_load_accepts_an_intact_successor_backup(self):
        marker, source = self.marker(), self.source()
        digest = self.write_load_state(source)
        self.assertEqual(self.load_candidate(marker, source, digest)['home'], str(self.home))

    def test_rollback_load_allows_a_changed_successor_backup(self):
        marker, source = self.marker(), self.source()
        digest = self.write_load_state(source)
        copied = self.state / 'backups/config.toml'
        copied.chmod(0o600)
        copied.write_bytes(b'model = "altered"\n')
        self.assertEqual(self.load_candidate(marker, source, digest, 'rollback')['home'], str(self.home))
