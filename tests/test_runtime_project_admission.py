"""Runtime project trust admits event directories, never helper resources."""
import hashlib
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_governance_port as governance



class RuntimeProjectAdmissionTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('runtime_admission',
            Path(__file__).resolve().parents[1] / 'codex/scripts/deployment_scope.py')
        self.scope = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.scope)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        (self.home / '.codex').mkdir()
        self.project = self.home / 'Documents/New project'
        self.project.mkdir(parents=True)
        self.config = self.home / '.codex/config.toml'
        self.config.write_text(f'[projects."{self.project}"]\ntrust_level = "trusted"\n')
        self.data = {'mode': 'machine', 'home': str(self.home),
                     'state_dir': str(self.home / 'installation'),
                     'session_evidence_root': str(self.home / 'sessions')}

    def admit(self, path):
        with mock.patch.object(self.scope, 'require_path', side_effect=ValueError('outside')):
            return self.scope.require_event_directory(path, data=self.data)

    def test_new_trusted_project_and_descendant(self):
        self.assertEqual(self.admit(self.project), self.project)
        child = self.project / 'src'
        child.mkdir()
        self.assertEqual(self.admit(child), child)
        with mock.patch.object(self.scope, 'native_only_roots', return_value=(child,)):
            self.assertEqual(self.admit(self.project), self.project)
            with self.assertRaisesRegex(ValueError, 'Native-only project'):
                self.admit(child)

    def test_untrusted_missing_and_rehearsal_rejected(self):
        self.config.write_text(f'[projects."{self.project}"]\ntrust_level = "untrusted"\n')
        with self.assertRaises(ValueError):
            self.admit(self.project)
        self.data['mode'] = 'rehearsal'
        with self.assertRaises(ValueError):
            self.admit(self.project)

    def test_prompt_cwd_admits_explicit_trusted_dev_projects_only(self):
        dev = self.home / 'dev'
        checkout = dev / 'SkillsBar'
        child = checkout / 'src'
        child.mkdir(parents=True)
        sibling = dev / 'Other'
        sibling.mkdir()
        self.config.write_text(f'[projects."{dev}"]\ntrust_level = "trusted"\n'
                               f'[projects."{checkout}"]\ntrust_level = "trusted"\n')
        with (mock.patch.object(self.scope, 'require_path', side_effect=ValueError('outside')),
              mock.patch.object(self.scope, 'native_only_roots', return_value=(dev,))):
            self.assertEqual(self.scope.require_event_directory(
                checkout, data=self.data, hook_cwd=True, desktop_cwd=True), checkout)
            for path in (dev, child, sibling):
                with self.assertRaisesRegex(ValueError, 'not a trusted project'):
                    self.scope.require_event_directory(path, data=self.data, hook_cwd=True, desktop_cwd=True)
            with self.assertRaisesRegex(ValueError, 'Native-only project'):
                self.scope.require_event_directory(checkout, data=self.data)

    def test_prompt_checkout_spelling_requires_same_dev_directory(self):
        checkout = self.home / 'dev/SkillsBar'
        checkout.mkdir(parents=True)
        legacy = self.home / 'Dev/SkillsBar'
        legacy.mkdir(parents=True, exist_ok=True)
        self.assertEqual(self.scope.trusted_desktop_checkout(checkout, legacy, self.home),
                         checkout.parent.samefile(legacy.parent))
        worktree = self.home / '.codex/worktrees/fixture/SkillsBar'
        require = self.scope.require_desktop_worktree_source
        for source, registered in ((checkout, legacy), (legacy, checkout)):
            grant = f'[projects."{registered}"]\ntrust_level = "trusted"\n'
            self.config.write_text(grant)
            if source.samefile(registered):
                require(source, worktree, self.home)
            else:
                with self.assertRaises(ValueError):
                    require(source, worktree, self.home)
            with mock.patch.object(Path, 'samefile', side_effect=[True, False]):
                with self.assertRaises(ValueError):
                    require(source, worktree, self.home)
            with mock.patch.object(Path, 'samefile', return_value=True):
                require(source, worktree, self.home)
                for denied in (source, worktree):
                    self.config.write_text(grant + f'[projects."{denied}"]\ntrust_level = "untrusted"\n')
                    with self.assertRaises(ValueError):
                        require(source, worktree, self.home)

    def test_managed_diff_rejects_staging_after_cached_check(self):
        path = Path(__file__).resolve().parents[1] / 'codex/scripts/helper_fixture_scope.py'
        spec = importlib.util.spec_from_file_location('verification', path)
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        run = subprocess.run
        env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
        env.update(HOME=str(self.home), GIT_CONFIG_NOSYSTEM='1')

        def git(*args):
            run(['git', *args], cwd=self.project, env=env, check=True, timeout=10)

        git('init', '-q')
        git('-c', 'user.name=Fixture', '-c', 'user.email=test@example.com',
            'commit', '-qm', 'empty', '--allow-empty')
        (self.project / 'late').write_text('trailing space \n')

        def stage_after_check(command, **kwargs):
            result = run(command, **kwargs)
            if '--cached' in command:
                git('add', '--', 'late')
            return result

        for include_worktree in (True, False):
            with self.subTest(include_worktree=include_worktree):
                git('read-tree', 'HEAD')
                helper.check_managed_diff(self.project, include_worktree=include_worktree)
                with mock.patch.object(helper.subprocess, 'run', side_effect=stage_after_check):
                    with self.assertRaisesRegex(ValueError, 'changed during verification'):
                        helper.check_managed_diff(self.project, include_worktree=include_worktree)

    def verify_desktop_mode(self, worktree, trust):
        path = Path(__file__).resolve().parents[1] / 'codex/scripts/helper_fixture_scope.py'
        spec = importlib.util.spec_from_file_location('verification', path)
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        with (mock.patch.object(self.scope, 'context', return_value=self.data),
              mock.patch.object(Path, 'cwd', return_value=worktree),
              mock.patch.object(helper, 'check_managed_diff') as diff):
            self.assertEqual(helper.verification_target(worktree, self.scope), 'desktop')
            diff.assert_called_once_with(worktree, include_worktree=False)
            diff.side_effect = lambda *args, **kwargs: self.config.write_text(
                trust + f'[projects."{worktree}"]\ntrust_level = "untrusted"\n')
            with self.assertRaises(ValueError):
                helper.verification_target(worktree, self.scope)
            self.config.write_text(trust)

    def test_linked_desktop_checkout_requires_trust_and_matching_git_metadata(self):
        source = self.home / 'dev/dots'
        worktree = self.home / '.codex/worktrees/example/dots'
        metadata = source / '.git/worktrees/dots41'
        for path in (metadata, worktree):
            path.mkdir(parents=True)
            for parent in (path, *path.parents):
                if parent == self.home:
                    break
                parent.chmod(0o700)
        (worktree / '.git').write_text(f'gitdir: {metadata}\n')
        (metadata / 'commondir').write_text('../..\n')
        backlink = metadata / 'gitdir'
        backlink.write_text(f'{worktree}/.git\n')
        self.data['package_digest'] = 'fixture'
        trust = f'[projects."{source}"]\ntrust_level = "trusted"\n'
        with (mock.patch.object(self.scope, '_read_policy', return_value={}),
              mock.patch.object(self.scope, 'helper_project_roots', return_value=[]),
              mock.patch.object(self.scope, 'native_only_roots', return_value=(source,))):
            check = self.scope.require_event_directory
            with self.assertRaises(ValueError):
                check(worktree, data=self.data, desktop_cwd=True)
            self.config.write_text(trust)
            self.assertEqual(check(worktree, data=self.data, desktop_cwd=True), worktree)
            self.verify_desktop_mode(worktree, trust)
            self.verify_desktop_mode(source, trust)
            wrapper = worktree / 'scripts/test-app-codex.sh'
            wrapper.parent.mkdir()
            wrapper.write_bytes((Path(__file__).resolve().parents[1] / 'scripts/test-app-codex.sh').read_bytes())
            wrapper.chmod(0o600)
            self.assertTrue(self.scope.desktop_test_wrapper(str(worktree), self.data))
            wrapper.write_text('exit 0')
            self.assertFalse(self.scope.desktop_test_wrapper(str(worktree), self.data))
            with self.assertRaises(ValueError):
                check(worktree, data=self.data)
            self.config.write_text(trust + f'[projects."{worktree}"]\ntrust_level = "untrusted"\n')
            with self.assertRaises(ValueError):
                check(worktree, data=self.data, desktop_cwd=True)
            self.config.write_text(trust)
            backlink.write_text(f'{source}/.git\n')
            with self.assertRaises(ValueError):
                check(worktree, data=self.data, desktop_cwd=True)

    def desktop_workspace(self):
        workspace = self.home / 'Documents/Codex/2026-12-11/desktop-chat'
        workspace.mkdir(parents=True)
        self.set_workspace_trust(workspace)
        self.enterContext(mock.patch.object(self.scope.sys, 'platform', 'darwin'))
        self.enterContext(mock.patch.object(self.scope, 'native_only_roots', return_value=(workspace.parent.parent,)))
        self.enterContext(mock.patch.object(self.scope, 'hook_event_directory', return_value=None))
        return workspace

    def set_workspace_trust(self, path, trust='trusted'):
        self.config.write_text(f'[projects."{path}"]\ntrust_level = "{trust}"\n')

    def restrict_workspace_resources(self, workspace):
        def outside_workspace(path, **_):
            if path.is_relative_to(workspace):
                raise ValueError('outside')
            return path

        self.enterContext(mock.patch.dict(os.environ, {}, clear=True))
        self.enterContext(mock.patch.object(self.scope, 'context', return_value=self.data))
        self.enterContext(mock.patch.object(self.scope, 'require_environment'))
        self.enterContext(mock.patch.object(self.scope, 'resource_roots'))
        self.enterContext(mock.patch.object(self.scope, 'require_path', side_effect=outside_workspace))

    def test_trusted_desktop_workspace_is_an_event_root_only(self):
        workspace = self.desktop_workspace()
        self.restrict_workspace_resources(workspace)
        event = {'cwd': str(workspace), 'hook_event_name': 'UserPromptSubmit'}
        self.scope.admit_event(event, cwd_scope='--prompt-cwd')
        self.scope.admit_event(event | {'hook_event_name': 'PostToolUse'})
        tool = event | {'hook_event_name': 'PreToolUse'}
        self.scope.admit_event(tool, cwd_scope='--pre-tool-cwd')
        with self.assertRaises(ValueError) as failure:
            self.scope.admit_event(tool | {'tool_input': {'cwd': str(workspace)}}, cwd_scope='--pre-tool-cwd')
        self.assertIn('field=tool_input.cwd;', failure.exception._dots_admission_diagnostic)
        with self.assertRaises(ValueError):
            self.admit(workspace)

    def check_desktop_event(self, path):
        return self.scope.require_event_directory(path, data=self.data, hook_cwd=True, desktop_cwd=True)

    def assert_invalid_workspace_records(self, workspace):
        root = workspace.parent.parent
        child = workspace / 'src'
        invalid = root / '2026-02-30/other'
        child.mkdir()
        invalid.mkdir(parents=True)
        for path, record, trust in ((workspace, root, 'trusted'), (workspace, workspace, 'untrusted'),
                                    (child, child, 'trusted'), (invalid, invalid, 'trusted')):
            self.set_workspace_trust(record, trust)
            with self.subTest(path=path, record=record), self.assertRaises(ValueError):
                self.check_desktop_event(path)

    def test_native_desktop_event_needs_exact_trust_and_safe_workspace(self):
        workspace = self.desktop_workspace()
        self.enterContext(mock.patch.object(self.scope, 'require_path', side_effect=ValueError('outside')))
        self.assert_invalid_workspace_records(workspace)
        self.set_workspace_trust(workspace)
        (workspace / '.git').mkdir()
        workspace.parent.chmod(0o770)
        with self.assertRaises(ValueError):
            self.check_desktop_event(workspace)
        with mock.patch.object(self.scope, 'hook_event_directory', return_value=str(workspace)):
            self.assertEqual(self.check_desktop_event(workspace), workspace)
            self.set_workspace_trust(workspace, 'untrusted')
            with self.assertRaises(ValueError):
                self.check_desktop_event(workspace)

    def test_macos_projectless_directory_is_admitted_only_for_stop_cwd(self):
        workspace = self.home / 'Documents/Codex/2026-12-11/desktop-chat'
        workspace.mkdir(parents=True)
        event = {'cwd': str(workspace), 'hook_event_name': 'Stop'}

        def without_workspace_access(path, **_):
            if path.is_relative_to(workspace):
                raise ValueError('outside')
            return path

        with (mock.patch.object(self.scope.sys, 'platform', 'darwin'),
              mock.patch.object(self.scope, 'context', return_value=self.data),
              mock.patch.object(self.scope, 'require_environment'),
              mock.patch.object(self.scope, 'resource_roots'),
              mock.patch.object(self.scope, 'require_path', side_effect=without_workspace_access)):
            self.scope.admit_event(event, cwd_scope='--stop-cwd')
            for scope, payload, field in (
                ('--stop-cwd', event | {'hook_event_name': 'SubagentStop'}, 'cwd'),
                ('--pre-tool-cwd', event, 'cwd'),
                ('--stop-cwd', event | {'tool_input': {'cwd': str(workspace)}}, 'tool_input.cwd'),
                ('--stop-cwd', event | {'transcript_path': str(workspace / 'transcript')}, 'transcript_path'),
            ):
                with self.subTest(scope=scope, field=field), self.assertRaises(ValueError) as failure:
                    self.scope.admit_event(payload, cwd_scope=scope)
                self.assertIn(f'field={field};', failure.exception._dots_admission_diagnostic)
            with (mock.patch.dict(self.scope.os.environ, {'CODEX_HOOK_USAGE_ROOT': str(workspace)}),
                  self.assertRaises(ValueError) as failure):
                self.scope.admit_event(event, cwd_scope='--stop-cwd')
            self.assertIn('field=CODEX_HOOK_USAGE_ROOT;', failure.exception._dots_admission_diagnostic)

    def test_macos_projectless_stop_rejects_unsafe_paths(self):
        workspace = self.home / 'Documents/Codex/2026-12-11/desktop-chat'
        workspace.mkdir(parents=True)
        link = workspace.with_name('linked-chat')
        link.symlink_to(workspace, target_is_directory=True)
        invalid_date = workspace.parent.with_name('2026-99-99') / workspace.name
        invalid_date.mkdir(parents=True)
        with (mock.patch.object(self.scope.sys, 'platform', 'darwin'),
              mock.patch.object(self.scope, 'require_event_directory', return_value=invalid_date) as normal):
            self.assertEqual(self.scope.require_stop_event_directory(invalid_date, self.data), invalid_date)
            normal.assert_called_once_with(invalid_date, data=self.data, hook_cwd=True, desktop_cwd=True)
        workspace.chmod(0o770)
        with (mock.patch.object(self.scope.sys, 'platform', 'darwin'),
              mock.patch.object(self.scope, 'require_path', side_effect=ValueError('outside'))):
            for path in (workspace, link, invalid_date, workspace.parent, workspace / 'child',
                         workspace.with_name('..')):
                with self.subTest(path=path), self.assertRaises((OSError, ValueError)):
                    self.scope.require_stop_event_directory(path, self.data)

    def test_prompt_checkout_prefers_exact_untrusted_record_over_legacy_spelling(self):
        checkout = self.home / 'dev/SkillsBar'
        checkout.mkdir(parents=True)
        legacy = self.home / 'Dev/SkillsBar'
        self.config.write_text(f'[projects."{legacy}"]\ntrust_level = "trusted"\n'
                               f'[projects."{checkout}/"]\ntrust_level = "untrusted"\n')
        with (mock.patch.object(self.scope, 'require_path', side_effect=ValueError('outside')),
              mock.patch.object(self.scope, 'native_only_roots', return_value=(checkout.parent,)),
              mock.patch.object(self.scope, 'trusted_desktop_checkout', return_value=True)):
            with self.assertRaisesRegex(ValueError, 'not a trusted project'):
                self.scope.require_event_directory(checkout, data=self.data, hook_cwd=True, desktop_cwd=True)

    def test_pre_tool_event_admits_trusted_shell_and_edit_working_directories(self):
        dev = self.home / 'dev'
        checkout, alternate, untrusted = (dev / name for name in ('SkillsBar', 'Other', 'Unknown'))
        for directory in (checkout, alternate, untrusted):
            directory.mkdir(parents=True)
        self.config.write_text(''.join(f'[projects."{path}"]\ntrust_level = "trusted"\n'
                                       for path in (checkout, alternate)))
        shell = {'cwd': str(checkout), 'tool_name': 'Bash',
                 'tool_input': {'command': 'pwd', 'workdir': str(alternate)}}
        edit = {'cwd': str(checkout), 'tool_name': 'apply_patch',
                'tool_input': {'cwd': str(checkout)}}
        self.data['package_digest'] = 'test'
        with (mock.patch.dict('os.environ', clear=True),
              mock.patch.object(self.scope, 'context', return_value=self.data),
              mock.patch.object(self.scope, 'require_environment'),
              mock.patch.object(self.scope, '_read_policy', return_value={}),
              mock.patch.object(self.scope, 'native_temp_roots', return_value=[]),
              mock.patch.object(self.scope, 'native_only_roots', return_value=(dev,))):
            for event in (shell, edit):
                self.assertEqual(self.scope.admit_event(event, cwd_scope='--pre-tool-cwd'), self.home)
            with self.assertRaisesRegex(ValueError, 'Native-only project'):
                self.scope.admit_event(shell, cwd_scope='--prompt-cwd')
            self.assertEqual(self.scope.admit_event({'cwd': str(checkout)}, cwd_scope='--stop-cwd'), self.home)
            with self.assertRaisesRegex(ValueError, 'Native-only project'):
                self.scope.admit_event(shell, cwd_scope='--stop-cwd')
            with self.assertRaisesRegex(ValueError, 'not a trusted project'):
                self.scope.admit_event(shell | {'tool_input': {'workdir': str(untrusted)}},
                                       cwd_scope='--pre-tool-cwd')
            with self.assertRaisesRegex(ValueError, 'Tool working directories disagree'):
                self.scope.admit_event(shell | {'tool_input': shell['tool_input'] | {'cwd': str(checkout)}},
                                       cwd_scope='--pre-tool-cwd')
            with self.assertRaisesRegex(ValueError, 'leaves the deployment policy scope'):
                self.scope.admit_event(edit | {'transcript_path': str(checkout / 'notes.txt')},
                                       cwd_scope='--pre-tool-cwd')

    def test_private_store_and_alias_rejected(self):
        private = self.home / '.codex/private'
        private.mkdir()
        self.config.write_text(f'[projects."{private}"]\ntrust_level = "trusted"\n')
        with self.assertRaises(ValueError):
            self.admit(private)
        alias = self.home / 'alias'
        alias.symlink_to(self.project)
        self.config.write_text(f'[projects."{alias}"]\ntrust_level = "trusted"\n')
        with self.assertRaises(ValueError):
            self.admit(alias)

    def test_runtime_trust_does_not_widen_resource_roots(self):
        self.data['package_digest'] = 'test'
        with mock.patch.object(self.scope, '_read_policy', return_value={}), mock.patch.object(
                self.scope, 'native_temp_roots', return_value=[]):
            with self.assertRaises(ValueError):
                self.scope.require_path(self.project, data=self.data)
            with self.assertRaises(ValueError):
                self.scope.require_path(self.project, data=self.data, output=True)

    def test_sealed_project_access_requires_trust_or_explicit_workspace_read_scope(self):
        self.data['package_digest'] = 'test'
        trusted = self.home / 'Trusted project'
        workspace = self.home / 'Workspace root'
        native_only = trusted / 'Native-only project'
        native_only.mkdir(parents=True)
        payload = self.home / 'installation/payload'
        machine_policy = payload / 'codex/.machine-policy.json'
        machine_policy.parent.mkdir(parents=True)
        raw = json.dumps({'native_only_projects': [str(native_only) + '/']}).encode()
        machine_policy.write_bytes(raw)
        machine_policy.chmod(0o400)
        self.data['files'] = [{'path': 'codex/.machine-policy.json',
                               'sha256': hashlib.sha256(raw).hexdigest()}]
        policy = {
            'projects': {str(self.project): {'trust_level': 'untrusted'},
                         str(trusted): {'trust_level': 'trusted'},
                         str(workspace): {'trust_level': 'untrusted'},
                         str(native_only): {'trust_level': 'trusted'}},
            'default_permissions': 'fixture',
            'permissions': {'fixture': {'workspace_roots': {str(workspace): True}}},
        }
        with (mock.patch.object(self.scope, 'ROOT', payload),
              mock.patch.object(self.scope, '_read_policy', return_value=policy),
              mock.patch.object(self.scope, 'native_temp_roots', return_value=[])):
            for output in (False, True):
                with self.subTest(output=output):
                    self.assertEqual(self.scope.require_path(trusted, data=self.data, output=output), trusted)
                    for excluded in (self.project, native_only, native_only / 'child.md'):
                        with self.assertRaisesRegex(ValueError, 'leaves the deployment policy scope'):
                            self.scope.require_path(excluded, data=self.data, output=output)
                    alternate_case = trusted / native_only.name.lower()
                    if alternate_case.exists():
                        self.assertEqual(alternate_case.stat().st_ino, native_only.stat().st_ino)
                        with self.assertRaisesRegex(ValueError, 'native-only project'):
                            self.scope.require_path(alternate_case / 'new.txt', data=self.data, output=output)
            alias = trusted / 'distinct-spelling'
            alias.mkdir()
            original_stat = Path.stat

            def stat_with_alias(path, *args, **kwargs):
                return original_stat(native_only if path == alias else path, *args, **kwargs)

            with mock.patch.object(Path, 'stat', stat_with_alias):
                self.assertTrue(self.scope.native_only_path(alias, alias, self.data))
            self.assertEqual(self.scope.require_path(workspace, data=self.data), workspace)
            with self.assertRaisesRegex(ValueError, 'leaves the deployment policy scope'):
                self.scope.require_path(workspace, data=self.data, output=True)
            self.data['files'][0]['sha256'] = '0' * 64
            with self.assertRaisesRegex(ValueError, 'Deployment machine policy changed'):
                self.scope.require_path(trusted, data=self.data)

    def test_native_only_probes_handle_non_directory_ancestors(self):
        file = self.home / 'archived'
        file.touch()
        missing = file / 'project'
        with mock.patch.object(self.scope, 'native_only_roots', return_value=(missing,)):
            self.assertFalse(self.scope.native_only_path(self.project, self.project, self.data))
            self.assertTrue(self.scope.native_only_path(missing, missing, self.data))
        with mock.patch.object(self.scope, 'native_only_roots', return_value=(self.project,)):
            self.assertFalse(self.scope.native_only_path(missing, missing, self.data))

    def test_missing_native_root_is_still_reserved(self):
        root = self.project / 'Reserved'
        with mock.patch.object(self.scope, 'native_only_roots', return_value=(root,)):
            folded = self.project / 'reserved' / 'report'
            self.assertTrue(self.scope.native_only_path(folded, folded, self.data))
            folded.parent.mkdir()
            if not root.exists():
                self.assertFalse(self.scope.native_only_path(folded, folded, self.data))
            sibling = self.project / 'reserved-other'
            self.assertFalse(self.scope.native_only_path(sibling, sibling, self.data))

    def test_missing_native_symlink_target_is_reserved(self):
        alias = self.project / 'Native'
        alias.symlink_to(self.project / 'Reserved', target_is_directory=True)
        alternate = self.project / 'reserved' / 'report'
        with mock.patch.object(self.scope, 'native_only_roots', return_value=(alias,)):
            self.assertTrue(self.scope.native_only_path(alternate, alternate, self.data))

    def test_output_admission_rechecks_retargeted_native_boundary(self):
        native = self.project / 'Native'
        original = self.project / 'Original'
        original.mkdir()
        native.symlink_to(original, target_is_directory=True)
        output = self.home / '.codex/state'
        output.mkdir()
        calls = 0

        def context():
            nonlocal calls
            calls += 1
            if calls == 2:
                native.unlink()
                native.symlink_to(output, target_is_directory=True)
            return self.data

        def record_output(path, *, _resolved_outputs=None, **_):
            if _resolved_outputs is not None:
                _resolved_outputs.setdefault(path, path.resolve())
            return path

        with (mock.patch.object(self.scope, 'context', side_effect=context),
              mock.patch.object(self.scope, 'require_environment'),
              mock.patch.object(self.scope, 'resource_roots'),
              mock.patch.object(self.scope, 'require_path', side_effect=record_output),
              mock.patch.object(self.scope, 'native_only_roots', return_value=(native,)),
              self.assertRaisesRegex(ValueError, 'Native-only output boundary changed')):
            self.scope.admit_event({})

    def test_inaccessible_native_only_identity_refuses_unrelated_session(self):
        session = Path(self.data['session_evidence_root'])
        session.mkdir()
        root = self.home / 'unsearchable' / 'project'
        stat = Path.stat

        def enforce_permissions(path, *args, **kwargs):
            if path == root:
                raise PermissionError('unsearchable ancestor')
            return stat(path, *args, **kwargs)

        with (mock.patch.object(Path, 'stat', enforce_permissions),
              mock.patch.object(self.scope, 'native_only_roots', return_value=(root,)),
              self.assertRaisesRegex(ValueError, 'Cannot verify native-only project identity')):
            self.scope.native_only_path(session, session, self.data)

    def test_unsafe_directory_and_broad_trust_rejected(self):
        self.project.chmod(0o777)
        with self.assertRaises(ValueError):
            self.admit(self.project)
        self.project.chmod(0o700)
        self.config.write_text(f'[projects."{self.home}"]\ntrust_level = "trusted"\n')
        with self.assertRaises(ValueError):
            self.admit(self.project)

    def test_retained_sessions_rejected_even_when_canonical_admits_them(self):
        sessions = self.home / 'sessions'
        sessions.mkdir()
        self.config.write_text(f'[projects."{sessions}"]\ntrust_level = "trusted"\n')
        with mock.patch.object(self.scope, 'require_path', return_value=sessions):
            with self.assertRaises(ValueError):
                self.scope.require_event_directory(sessions, data=self.data)


class EvidenceAliasValidationTests(unittest.TestCase):
    def fixture(self):
        fixture = governance.GovernancePortTests('test_complete_snapshot_and_negative_policy')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    def test_usage_alias_accepts_exact_physical_target(self):
        fixture = self.fixture()
        alias = fixture.home / 'dev/dots/codex/usage-data'
        target = fixture.home / 'private-storage/usage-data'
        target.mkdir(parents=True)
        alias.symlink_to(target)
        policy = fixture.root
        roots = policy['permissions'][policy['default_permissions']]['workspace_roots']
        roots.pop(str(alias))
        roots[str(target)] = True
        result = fixture.validate(governance.GEN.toml_document(policy))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_session_alias_still_requires_exact_declared_root(self):
        fixture = self.fixture()
        alias = fixture.home / '.local/share/codex-storage/sessions'
        alias.parent.mkdir(parents=True)
        target = fixture.home / 'private-storage/sessions'
        target.mkdir(parents=True)
        alias.symlink_to(target)
        policy = fixture.root
        roots = policy['permissions'][policy['default_permissions']]['workspace_roots']
        roots.pop(str(alias))
        roots[str(target)] = True
        result = fixture.validate(governance.GEN.toml_document(policy))
        self.assertEqual(result.returncode, 65, result.stdout + result.stderr)
        self.assertIn(f'must include {alias} for Codex session evidence access',
                      result.stdout + result.stderr)
