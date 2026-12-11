"""Exercise bounded hook publication and recovery on a disposable runtime."""

import importlib.util
import os
import shutil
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

    def test_full_update_recognises_overlay_before_reading_full_receipts(self):
        (self.runtime / self.release.REFERENCE).write_bytes(self.release.reference_bytes(self.state))
        (self.state / self.release.INSTALLER.HOOK_RELEASE_PLAN).write_text('{}')
        with self.assertRaisesRegex(ValueError, 'Roll back the active hook release'):
            self.release.INSTALLER.verify_previous(self.home)

    def test_rollback_recovers_interrupted_publication(self):
        self.stage()
        def interrupt(staged, target):
            if target.name == 'scripts':
                raise RuntimeError('interrupted second exchange')
            self.exchange(staged, target)

        with self.assertRaisesRegex(RuntimeError, 'interrupted second exchange'):
            self.release.publish(self.home, self.state, self.plan, 'apply', interrupt)
        self.assertEqual((self.runtime / 'hooks/fixture').read_text(), 'new')
        self.assertEqual((self.runtime / self.release.REFERENCE).read_text(), 'old')
        self.assertEqual(self.release.publish(self.home, self.state, self.plan, 'rollback', self.exchange)['status'], 'rolled_back')
        self.assertEqual((self.runtime / 'hooks/fixture').read_text(), 'old')
