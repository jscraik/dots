"""Exercise readiness resources in real disposable managed Git worktrees."""
import hashlib
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('readiness_repository_scope', ROOT / 'codex/scripts/deployment_scope.py')
SCOPE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SCOPE)


class DesktopRepositoryFixture(unittest.TestCase):
    source_name = 'source'

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name).resolve() / 'home'
        self.source = self.home / 'dev' / self.source_name
        self.source.mkdir(parents=True)
        self.root = self.home / '.codex/worktrees/slot/repository'
        self.root.parent.mkdir(parents=True)
        environment = {'HOME': str(self.home), 'PATH': '/usr/bin:/bin',
                       'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null'}
        for args in (['init', '-q', str(self.source)],
                     ['-C', str(self.source), '-c', 'user.name=Fixture', '-c',
                      'user.email=fixture@example.invalid', 'commit', '--allow-empty', '-m', 'fixture'],
                     ['-C', str(self.source), 'worktree', 'add', '--detach', str(self.root), 'HEAD']):
            subprocess.run(['git', *args], env=environment, check=True, capture_output=True, timeout=15)
        (self.root / '.tmp').mkdir()
        self.scope = self.root / '.tmp/scope.txt'
        self.scope.write_text('src/example.py\n')
        self.receipt = self.root / '.tmp/receipt.json'
        self.data = {'mode': 'machine', 'home': str(self.home),
                     'state_dir': str(self.home / 'installation'), 'package_digest': 'fixture',
                     'session_evidence_root': str(self.home / 'sessions')}
        policy = {'projects': {str(self.home / 'dev'): {'trust_level': 'trusted'}}}
        for patcher in (mock.patch.object(SCOPE, 'context', return_value=self.data),
                        mock.patch.object(SCOPE, '_read_policy', return_value=policy),
                        mock.patch.object(SCOPE, 'native_temp_roots', return_value=[])):
            patcher.start()
            self.addCleanup(patcher.stop)

    def desktop_project(self):
        self.env = {'HOME': str(self.home), 'PATH': '/usr/bin:/bin', 'GIT_CONFIG_NOSYSTEM': '1'}
        target = self.root.with_name(self.source.name)
        self.run_git('worktree', 'move', str(self.root), str(target))
        self.root = target
        self.run_git('remote', 'add', 'origin', 'https://github.com/example/source.git')
        self.config = self.home / '.codex/config.toml'
        self.trust = f'[projects."{self.source}"]\ntrust_level = "trusted"\n'
        self.config.write_text(self.trust)
        for patcher in (mock.patch.dict(os.environ, self.env, clear=True),
                        mock.patch.object(SCOPE, 'native_only_roots', return_value=(self.source.parent,))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_git(self, *args):
        subprocess.run(['git', '-C', str(self.source), *args], check=True, env=self.env,
                       capture_output=True, timeout=15)

class RockitHubCheckoutTests(DesktopRepositoryFixture):
    source_name = 'rockithub'

    def test_lowercase_checkout_preserves_exact_rockithub_identity(self):
        self.desktop_project()
        slug = 'brAInwav-io/RockitHub'
        for url in (f'https://github.com/{slug}.git', f'git@github.com:{slug}.git'):
            self.run_git('remote', 'set-url', 'origin', url)
            self.assertEqual(SCOPE.hosted_readiness_binding(self.root), slug)
            identity = SCOPE.repository_identity(self.root, hosted_readiness=True)
            self.assertIsNotNone(identity)
            SCOPE.require_repository_identity(self.root, identity, hosted_readiness=True)

    def test_checkout_alias_is_limited_to_hosted_readiness(self):
        self.desktop_project()
        self.run_git('remote', 'set-url', 'origin', 'https://github.com/brAInwav-io/RockitHub.git')
        for binding in (SCOPE.create_readiness_repository, SCOPE.body_repair_binding):
            with self.assertRaisesRegex(ValueError, 'matching GitHub repository'):
                binding(self.root)

    def test_lowercase_checkout_rejects_other_mixed_case_origins(self):
        self.desktop_project()
        for slug in ('other/RockitHub', 'brAInwav-io/RockitHub-copy', 'brAInwav-io/ROCKITHUB'):
            self.run_git('remote', 'set-url', 'origin', f'https://github.com/{slug}.git')
            with self.assertRaisesRegex(ValueError, 'matching GitHub repository'):
                SCOPE.hosted_readiness_binding(self.root)


class RSearchCheckoutTests(DesktopRepositoryFixture):
    source_name = 'rsearch'

    def test_rsearch_alias_requires_exact_hosted_origin(self):
        self.desktop_project()
        slug = 'jscraik/rSearch'
        for url in (f'https://github.com/{slug}.git', f'git@github.com:{slug}.git'):
            self.run_git('remote', 'set-url', 'origin', url)
            self.assertEqual(SCOPE.hosted_readiness_binding(self.root), slug)
            identity = SCOPE.repository_identity(self.root, hosted_readiness=True)
            SCOPE.require_repository_identity(self.root, identity, hosted_readiness=True)
            for binding in (SCOPE.create_readiness_repository, SCOPE.body_repair_binding):
                with self.assertRaisesRegex(ValueError, 'matching GitHub repository'):
                    binding(self.root)

    def test_rsearch_alias_rejects_other_origins(self):
        self.desktop_project()
        for slug in ('other/rSearch', 'Jscraik/rSearch', 'jscraik/RSEARCH', 'jscraik/rSearch-copy'):
            self.run_git('remote', 'set-url', 'origin', f'https://github.com/{slug}.git')
            with self.assertRaisesRegex(ValueError, 'matching GitHub repository'):
                SCOPE.hosted_readiness_binding(self.root)


class ReadinessRepositoryTests(DesktopRepositoryFixture):
    def test_desktop_readiness_is_project_bound(self):
        self.desktop_project()
        other = {'path': str(self.home / 'dev/other'), 'repository': 'owner/other'}
        with mock.patch.object(SCOPE, 'create_readiness_project', return_value=other):
            self.assertEqual(SCOPE.create_readiness_repository(self.root), 'example/source')
        self.assertEqual(SCOPE.hosted_readiness_binding(self.root), 'example/source')
        self.assertEqual(SCOPE.body_repair_binding(self.root), 'example/source')
        with self.assertRaises(ValueError):
            SCOPE.repository_read(self.root, self.root / '.tmp/scope.txt')
        with self.assertRaises(ValueError):
            SCOPE.require_repository_path(self.root, self.root / '.tmp/r.json', output=True, body_repair=True)
        with self.assertRaises(ValueError):
            SCOPE.require_repository_path(self.root, self.source, create_readiness=True)

    def test_desktop_requires_current_explicit_trust(self):
        self.desktop_project()
        for config in ('', self.trust.replace('trusted', 'untrusted'),
                       self.trust.replace(str(self.source), str(self.source.parent)),
                       self.trust + f'[projects."{self.root}"]\ntrust_level = "untrusted"\n'):
            self.config.write_text(config)
            with self.assertRaises(ValueError):
                SCOPE.create_readiness_repository(self.root)

    def test_desktop_rejects_another_checkout_with_the_same_origin(self):
        self.desktop_project()
        other = self.home / 'other'
        subprocess.run(['git', 'init', '-q', str(other)], check=True, env=self.env, timeout=15)
        subprocess.run(['git', '-C', str(other), 'remote', 'add', 'origin',
                        'https://github.com/example/source.git'], check=True, env=self.env, timeout=15)
        with mock.patch.dict(os.environ, GIT_DIR=str(other / '.git'), GIT_WORK_TREE=str(other)):
            with self.assertRaisesRegex(ValueError, 'Git overrides'):
                SCOPE.hosted_readiness_binding(self.root)

    def test_desktop_rejects_origin_drift(self):
        self.desktop_project()
        identity = SCOPE.repository_identity(self.root, hosted_readiness=True)
        self.run_git('remote', 'set-url', 'origin', 'git@github.com:other/source.git')
        with self.assertRaises(ValueError):
            SCOPE.require_repository_identity(self.root, identity, hosted_readiness=True)
        self.run_git('remote', 'set-url', '--push', 'origin', 'https://github.com/example/source.git')
        with self.assertRaises(ValueError):
            SCOPE.body_repair_binding(self.root)

    def test_desktop_rejects_ambiguous_or_unrelated_origin(self):
        self.desktop_project()
        for url in ('https://example.invalid/owner/source.git', 'https://github.com/owner/other.git'):
            self.run_git('remote', 'set-url', 'origin', url)
            with self.assertRaises(ValueError):
                SCOPE.hosted_readiness_binding(self.root)
        self.run_git('remote', 'set-url', '--add', 'origin', 'https://github.com/example/source.git')
        with self.assertRaises(ValueError):
            SCOPE.create_readiness_repository(self.root)

    def test_contained_input_and_atomic_receipt_keep_general_roots_closed(self):
        exclude = self.source / '.git/info/exclude'
        exclude.write_text(exclude.read_text() + '\n/.tmp/pr-readiness.v1.json\n')
        with self.assertRaises(ValueError):
            SCOPE.require_path(self.root)
        self.assertEqual(SCOPE.repository_read(self.root, self.scope), b'src/example.py\n')
        self.assertEqual(SCOPE.repository_receipt(self.root, self.source / '.git/receipt'),
                         self.root / '.tmp/pr-readiness.v1.json')
        SCOPE.write_repository_receipt(self.root, self.receipt, b'{"status":"blocked"}')
        self.assertEqual(SCOPE.repository_read(self.root, self.receipt), b'{"status":"blocked"}')

    def check_grant_shapes(self):
        entries = SCOPE._load_sibling('deployment_repository').readiness_entries
        row = {'path': str(self.source), 'repository': 'owner/example'}
        for key in ('create_readiness_project', 'body_repair_project'):
            self.assertEqual(entries(row, key), [row])
            for invalid in ([], [row, row], [row, None]):
                with self.assertRaises(ValueError):
                    entries(invalid, key)
        with self.assertRaises(ValueError):
            entries([row], 'hosted_readiness_project')
        with mock.patch.object(SCOPE, 'readiness_project', return_value=[row]):
            with self.assertRaisesRegex(ValueError, 'Hosted readiness requires one checkout'):
                SCOPE.hosted_readiness_binding(self.root)

    def check_linked_source(self):
        first = {'path': str(self.source.parent / 'other'), 'repository': 'owner/other'}
        second = {'path': str(self.source), 'repository': 'owner/.github'}
        with mock.patch.object(SCOPE, 'native_only_path', side_effect=lambda p, r, d: p == self.source):
            with mock.patch.object(SCOPE, 'create_readiness_project', return_value=[first, second]):
                self.assertEqual(SCOPE.create_readiness_repository(self.root), 'owner/.github')
                with self.assertRaises(ValueError):
                    SCOPE.repository_read(self.root, self.scope, hosted_readiness=True)
            with mock.patch.object(SCOPE, 'create_readiness_project', return_value=[first]):
                with self.assertRaises(ValueError):
                    SCOPE.create_readiness_repository(self.root)

    def test_create_grant_admits_only_exact_checkout_and_receipt_resources(self):
        self.check_grant_shapes()
        self.check_linked_source()
        native_parent = self.source.parent

        def native_only(path, resolved, _):
            return path.is_relative_to(native_parent) or resolved.is_relative_to(native_parent)

        with mock.patch.object(SCOPE, 'native_only_path', side_effect=native_only), \
                mock.patch.object(SCOPE, 'create_readiness_project', return_value={'path': str(self.source), 'repository': 'owner/website'}):
            with self.assertRaises(ValueError):
                SCOPE.require_event_directory(self.root, data=self.data)
            with self.assertRaises(ValueError):
                SCOPE.repository_read(self.root, self.scope)
            with self.assertRaises(ValueError):
                SCOPE.require_path(self.source)
            identity = SCOPE.repository_identity(self.root, create_readiness=True)
            self.assertEqual(SCOPE.repository_read(self.root, self.scope, create_readiness=True),
                             b'src/example.py\n')
            SCOPE.write_repository_receipt(self.root, self.receipt, b'{}', identity, create_readiness=True)
            self.assertEqual(SCOPE.repository_read(self.root, self.receipt, create_readiness=True), b'{}')
            with self.assertRaises(ValueError):
                SCOPE.repository_read(self.root, self.receipt)
            with self.assertRaises(ValueError):
                SCOPE.require_repository_path(self.root, self.source, create_readiness=True)
            with self.assertRaises(ValueError):
                SCOPE.require_repository_path(self.root, self.root / '.git', create_readiness=True)

        for unrelated in (native_parent, native_parent / 'sibling'):
            with mock.patch.object(SCOPE, 'native_only_path', side_effect=native_only), \
                    mock.patch.object(SCOPE, 'create_readiness_project', return_value={'path': str(unrelated), 'repository': 'owner/website'}):
                with self.subTest(grant=unrelated), self.assertRaises(ValueError):
                    SCOPE.repository_identity(self.root, create_readiness=True)

    def test_body_repair_uses_the_sealed_machine_policy_digest(self):
        grant = {'path': str(self.source), 'repository': 'owner/website'}
        payload = json.dumps({'body_repair_project': grant}).encode()
        files = [{'path': 'codex/.machine-policy.json', 'sha256': hashlib.sha256(payload).hexdigest()}]
        with mock.patch.object(SCOPE, 'read_regular', return_value=payload) as read:
            self.assertEqual(SCOPE.body_repair_project({}), {})
            read.assert_not_called()
            self.assertEqual(SCOPE.body_repair_project({'files': files}), grant)
            read.return_value = b'{}'
            with self.assertRaisesRegex(ValueError, 'Deployment machine policy changed'):
                SCOPE.body_repair_project({'files': files})

    def test_body_repair_grant_is_read_only_and_operation_specific(self):
        origin = {'path': str(self.source), 'repository': 'owner/website'}
        sibling = {'path': str(self.source.parent / 'sibling'), 'repository': 'owner/other'}
        with mock.patch.object(SCOPE, 'native_only_path', side_effect=lambda path, resolved, _: (
                path.is_relative_to(self.source.parent) or resolved.is_relative_to(self.source.parent)
        )), mock.patch.object(SCOPE, 'body_repair_project', return_value=origin):
            self.assertEqual(SCOPE.body_repair_binding(self.root), 'owner/website')
            with mock.patch.object(SCOPE, 'body_repair_project', return_value=[sibling, origin]):
                self.assertEqual(SCOPE.body_repair_binding(self.root), 'owner/website')
                with self.assertRaises(ValueError):
                    SCOPE.require_repository_path(self.root, self.receipt, output=True, body_repair=True)
            with mock.patch.object(SCOPE, 'body_repair_project', return_value=[sibling]):
                with self.assertRaises(ValueError):
                    SCOPE.repository_read(self.root, self.scope, body_repair=True)
            self.assertEqual(SCOPE.repository_read(self.root, self.scope, body_repair=True),
                             b'src/example.py\n')
            with self.assertRaises(ValueError):
                SCOPE.repository_read(self.root, self.scope)
            for path in (self.source, self.root / '.git'):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    SCOPE.repository_read(self.root, path, body_repair=True)
            with self.assertRaisesRegex(ValueError, 'does not admit repository outputs'):
                SCOPE.require_repository_path(self.root, self.receipt, output=True, body_repair=True)
            with mock.patch.object(SCOPE, 'body_repair_project', return_value=origin | {
                    'path': str(self.source.parent / 'sibling')
            }), self.assertRaises(ValueError):
                SCOPE.repository_read(self.root, self.scope, body_repair=True)
            self.assertFalse(self.receipt.exists())

    def test_hosted_grant_admits_receipts_only_for_the_selected_checkout(self):
        grant = {'path': str(self.source), 'repository': 'owner/website'}
        with mock.patch.object(SCOPE, 'native_only_path', side_effect=lambda path, resolved, _: (
                path.is_relative_to(self.source.parent) or resolved.is_relative_to(self.source.parent)
        )), mock.patch.object(SCOPE, 'hosted_readiness_project', return_value=grant):
            identity = SCOPE.repository_identity(self.root, hosted_readiness=True)
            self.assertEqual(SCOPE.hosted_readiness_binding(self.root), 'owner/website')
            SCOPE.write_repository_receipt(self.root, self.receipt, b'{}', identity, hosted_readiness=True)
            self.assertEqual(SCOPE.repository_read(self.root, self.receipt, hosted_readiness=True), b'{}')
            for options in ({}, {'create_readiness': True}, {'body_repair': True}):
                with self.subTest(options=options), self.assertRaises(ValueError):
                    SCOPE.repository_read(self.root, self.scope, **options)
            with self.assertRaises(ValueError):
                SCOPE.repository_read(self.root, self.root / '.git', hosted_readiness=True)
        for candidate in (self.source.parent, self.source.parent / 'sibling'):
            with mock.patch.object(
                SCOPE, 'native_only_path', side_effect=lambda path, resolved, _: (
                    path.is_relative_to(self.source.parent) or resolved.is_relative_to(self.source.parent)
                )
            ), mock.patch.object(
                SCOPE, 'hosted_readiness_project', return_value=grant | {'path': str(candidate)}
            ), self.assertRaises(ValueError):
                SCOPE.hosted_readiness_binding(self.root)

    def test_hosted_grant_rechecks_the_sealed_policy_digest(self):
        grant = {'path': str(self.source), 'repository': 'owner/website'}
        payload = json.dumps({'hosted_readiness_project': grant}).encode()
        files = [{'path': 'codex/.machine-policy.json', 'sha256': hashlib.sha256(payload).hexdigest()}]
        with mock.patch.object(SCOPE, 'read_regular', return_value=payload) as read:
            self.assertEqual(SCOPE.hosted_readiness_project({}), {})
            read.assert_not_called()
            self.assertEqual(SCOPE.hosted_readiness_project({'files': files}), grant)
            read.return_value = b'{}'
            with self.assertRaisesRegex(ValueError, 'Deployment machine policy changed'):
                SCOPE.hosted_readiness_project({'files': files})

    def test_hosted_resources_select_only_ready_review_and_update(self):
        spec = importlib.util.spec_from_file_location('migration_scope', ROOT / 'codex/scripts/migration_scope.py')
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        with mock.patch.object(migration, 'deployment_module', return_value=SCOPE), mock.patch.object(
            SCOPE, 'hosted_readiness_binding', return_value='owner/website'
        ) as binding:
            admitted = {'update', 'ready', 'review_inspection', 'review_reconciliation'}
            for mode in (*sorted(admitted), 'create', 'close', 'reopen'):
                with self.subTest(mode=mode), migration.readiness_resources(mode):
                    active = mode in admitted
                    self.assertEqual('hosted_readiness' in migration._readiness_options(), active)
                    self.assertEqual(migration.hosted_readiness_repository(self.root),
                                     'owner/website' if active else None)
            self.assertEqual(migration._readiness_options(), {})
            self.assertEqual(binding.call_count, len(admitted))

    def test_outside_alias_hardlink_and_git_paths_are_refused(self):
        outside = self.home / 'private'
        outside.mkdir()
        (outside / 'sentinel').write_text('preserve')
        (self.root / 'alias').symlink_to(outside, target_is_directory=True)
        hardlink = self.root / '.tmp/hardlink.json'
        os.link(outside / 'sentinel', hardlink)
        for path in (outside / 'sentinel', self.root / 'alias/sentinel', hardlink,
                     self.root / '.git', self.root / '.tmp/../escape.json'):
            for output in (False, True):
                with self.subTest(path=path.name, output=output), self.assertRaises(ValueError):
                    SCOPE.require_repository_path(self.root, path, output=output)
        self.assertEqual((outside / 'sentinel').read_text(), 'preserve')

    def test_changed_metadata_and_missing_parent_refuse_receipt(self):
        marker = (self.root / '.git').read_text()
        (self.root / '.git').write_text('gitdir: /unselected/.git/worktrees/other\n')
        with self.assertRaises((ValueError, OSError)):
            SCOPE.write_repository_receipt(self.root, self.receipt, b'blocked')
        (self.root / '.git').write_text(marker)
        (self.root / '.tmp').rename(self.root / 'old-tmp')
        with self.assertRaises((ValueError, OSError)):
            SCOPE.write_repository_receipt(self.root, self.receipt, b'blocked')
        self.assertFalse(self.receipt.exists())

    def test_metadata_replacement_before_publication_keeps_receipt_absent(self):
        original = SCOPE.require_repository_path
        calls = []

        def replace_metadata(*args, **kwargs):
            calls.append(True)
            if len(calls) == 2:
                (self.root / '.git').write_text('gitdir: /unselected/.git/worktrees/other\n')
            return original(*args, **kwargs)

        with mock.patch.object(SCOPE, 'require_repository_path', side_effect=replace_metadata):
            with self.assertRaises((ValueError, OSError)):
                SCOPE.write_repository_receipt(self.root, self.receipt, b'blocked')
        self.assertFalse(self.receipt.exists())
        self.assertFalse(list((self.root / '.tmp').glob('.readiness-*')))

    def test_receipt_cleanup_closes_descriptor_when_unlink_fails(self):
        with (
            mock.patch.object(SCOPE.os, 'unlink', side_effect=PermissionError('cannot unlink')),
            mock.patch.object(SCOPE.os, 'close') as close,
            self.assertRaisesRegex(PermissionError, 'cannot unlink'),
        ):
            SCOPE._close_temporary_receipt(42, '.readiness-fixture')
        close.assert_called_once_with(42)

    def test_unsafe_receipt_leaves_and_stale_identity_are_refused(self):
        for kind in ('dangling', 'fifo', 'directory', 'writable'):
            path = self.root / '.tmp' / (kind + '.json')
            if kind == 'dangling':
                path.symlink_to(self.home / 'absent')
            elif kind == 'fifo':
                os.mkfifo(path)
            elif kind == 'directory':
                path.mkdir()
            else:
                path.write_text('preserve')
                path.chmod(0o666)
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                SCOPE.write_repository_receipt(self.root, path, b'blocked')
        identity = SCOPE.repository_identity(self.root)
        self.root.chmod(0o500)
        self.addCleanup(self.root.chmod, 0o700)
        with self.assertRaises(ValueError):
            SCOPE.require_repository_identity(self.root, identity)
        with self.assertRaises(ValueError):
            SCOPE.write_repository_receipt(self.root, self.receipt, b'blocked', identity)
        self.assertFalse(self.receipt.exists())
