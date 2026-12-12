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


def load_release():
    source = Path(__file__).resolve().parents[1] / 'scripts/install-codex-hooks.py'
    spec = importlib.util.spec_from_file_location('hook_release_test', source)
    release = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(release)
    return release


class HookReleaseTests(unittest.TestCase):
    def setUp(self):
        self.release = load_release()
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=Path('/tmp').resolve()))).resolve()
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
        for name in ('repair-runtime-config-drift.py', 'migration_scope.py', 'desktop_compatibility.py'):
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
        for name in ('install-codex.py', 'install-codex-hooks.py'):
            shutil.copyfile(self.release.ROOT / 'scripts' / name, root / 'scripts' / name)
        # Substitute machine identity and sealed-package dependencies only in this disposable copy.
        with (root / 'scripts/install-codex-hooks.py').open('a') as fixture:
            fixture.write("""
from unittest.mock import Mock
SCOPE.target_home = lambda home, mode: home
verified_source = Mock(return_value={})
INSTALLER.read_json = Mock(return_value={})
INSTALLER.sealed_state = Mock(return_value={})
INSTALLER.hook_toolchain_snapshot = Mock(return_value={})
INSTALLER.module = Mock()
release_source = Mock()
verify_policy_files = Mock()
verify_targets = Mock()
verify_registration = Mock()
""")
        raw = json.dumps(self.plan | dict(home=str(self.home), previous=str(self.home),
                                         previous_package='old', package='new')).encode()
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
