"""Exercise worker readiness containment without a privileged installation."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from importlib.metadata import distribution
from types import SimpleNamespace
from unittest import mock


SCRIPTS = Path(__file__).resolve().parents[1] / 'codex/scripts'


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WorkerReadinessTests(unittest.TestCase):
    def setUp(self):
        shared = load('deployment_scope_shared', 'deployment_scope.py')
        with mock.patch.dict(sys.modules, {'deployment_scope_shared': shared}):
            self.scope = load('worker_readiness_scope', 'worker_readiness_scope.py')
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.parent = Path(temporary.name).resolve()
        git_environment = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
        git_environment.update(HOME=str(self.parent), GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
        isolated = mock.patch.dict(os.environ, git_environment, clear=True)
        isolated.start()
        self.addCleanup(isolated.stop)
        self.checkout = self.parent / 'checkout'
        self.checkout.mkdir()
        self.receipt = self.checkout / self.scope.RECEIPT
        self.receipt.parent.mkdir(mode=0o700)
        subprocess.run(['git', 'init', '-q', str(self.checkout)], check=True)
        (self.checkout / '.gitignore').write_text('.tmp/\n')
        self.git('remote', 'add', 'origin', 'https://github.com/example/sdk.git')
        admitted = mock.patch.object(self.scope, 'context', return_value={
            'checkout': str(self.checkout), 'repository': 'example/sdk',
        })
        admitted.start()
        self.addCleanup(admitted.stop)

    def git(self, *args):
        subprocess.run(['git', *args], cwd=self.checkout, check=True)

    def test_contained_receipt_uses_git_ignore_and_atomic_writer(self):
        identity = self.scope.repository_identity(self.checkout)
        path = self.scope.repository_receipt(self.checkout, self.parent / 'fallback')
        self.assertEqual(path, self.receipt)
        self.scope.write_repository_receipt(self.checkout, path, b'proof\n', identity)
        self.assertEqual(path.read_bytes(), b'proof\n')
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        (self.checkout / '.gitignore').unlink()
        with self.assertRaisesRegex(ValueError, 'Git ignore rule'):
            self.scope.repository_receipt(self.checkout, self.parent / 'fallback')

    def test_launcher_forwards_guarded_create_receipt_check_without_scope(self):
        tools = self.parent / 'tools'
        with mock.patch.dict(sys.modules, {
            'deployment_scope': self.scope,
            'validate_hook_toolchain': SimpleNamespace(runtime_resolve=lambda: tools),
        }):
            launcher = load('worker_entry', 'worker-readiness-entry.py')
        args = ['pr-readiness.py', '--phase', 'create', '--repo-root', str(self.checkout),
                '--check-receipt', '--json', '--expected-repo', 'example/sdk',
                '--expected-base', 'main', '--expected-head', 'worker/fix']
        with (
            mock.patch.object(sys, 'argv', args),
            mock.patch.dict(os.environ, {'HOME': str(self.parent)}, clear=True),
            mock.patch.object(os, 'execve') as execve,
        ):
            launcher.main()
        command = execve.call_args.args[1]
        self.assertNotIn('--scope-file', command)
        self.assertEqual(command[command.index('--repo-root') + 1], str(self.checkout))
        self.assertEqual(command[command.index('--check-receipt') + 1:], args[7:])

    def update_fixture(self):
        tools = self.parent / 'tools'
        with mock.patch.dict(sys.modules, {
            'deployment_scope': self.scope,
            'validate_hook_toolchain': SimpleNamespace(runtime_resolve=lambda: tools),
        }):
            launcher = load('worker_entry', 'worker-readiness-entry.py')
        args = SimpleNamespace(
            write_receipt=True, scope_file=str(self.receipt.with_name('scope.txt')),
            expected_repo='example/sdk', expected_pr=3, expected_base='main',
            expected_head='worker/fix', expected_head_sha='a' * 40,
            expected_base_sha='b' * 40, receipt=None,
        )
        payload = {
            'status': 'pass', 'phase': 'update', 'schema_version': 'pr-readiness/v1',
            'repo': {
                'head_sha': args.expected_head_sha, 'remote_head_sha': args.expected_head_sha,
                'base_sha': args.expected_base_sha, 'remote_base_sha': args.expected_base_sha,
                'branch': args.expected_head, 'base_branch': args.expected_base,
            },
            'lanes': {
                'pull_request': {'details': {'number': args.expected_pr}},
                'scope': {'details': {'declared_paths': ['README.md'], 'changed_paths': ['README.md']}},
            },
        }
        return launcher, tools, args, payload

    def test_update_result_requires_exact_head_base_pr_and_declared_scope(self):
        launcher, _, args, payload = self.update_fixture()
        launcher.verify_update_result(json.dumps(payload), args)
        invalid = (
            ('repo', 'head_sha', 'c' * 40),
            ('repo', 'remote_base_sha', 'c' * 40),
            ('pull_request', 'number', 4),
            ('scope', 'declared_paths', ['README.md', 'extra.md']),
        )
        for group, key, value in invalid:
            with self.subTest(group=group, key=key):
                tampered = json.loads(json.dumps(payload))
                target = tampered['repo'] if group == 'repo' else tampered['lanes'][group]['details']
                target[key] = value
                with self.assertRaisesRegex(ValueError, 'exact requested target or scope'):
                    launcher.verify_update_result(json.dumps(tampered), args)

    def test_update_exports_only_after_hosted_recheck(self):
        launcher, tools, args, payload = self.update_fixture()
        proof = json.dumps(payload)
        command = ['python3', 'pr-readiness.py']
        with (
            mock.patch.object(launcher, 'validate_update_request'),
            mock.patch.dict(os.environ, {'GH_TOKEN': 'fixture-read', 'SIGNING_KEY': 'fixture-signing'}),
            mock.patch.object(subprocess, 'run', side_effect=[
                SimpleNamespace(returncode=0, stdout=proof),
                SimpleNamespace(returncode=2, stdout=''),
            ]) as run,
            mock.patch('builtins.print') as output,
        ):
            with self.assertRaisesRegex(ValueError, 'hosted recheck'):
                launcher.run_update(command, args, self.checkout, tools)
            output.assert_not_called()
        self.assertIn('--write-receipt', run.call_args_list[0].args[0])
        self.assertIn('--check-receipt', run.call_args_list[1].args[0])
        for call in run.call_args_list:
            command = call.args[0]
            self.assertEqual(command[command.index('--expected-pr') + 1], str(args.expected_pr))
        self.assertNotIn('SIGNING_KEY', run.call_args_list[0].kwargs['env'])

    def test_update_exports_a_matching_verified_receipt(self):
        launcher, tools, args, payload = self.update_fixture()
        proof = json.dumps(payload)
        with (
            mock.patch.object(launcher, 'validate_update_request'),
            mock.patch.dict(os.environ, {'GH_TOKEN': 'fixture-read'}),
            mock.patch.object(subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=proof)),
            mock.patch('builtins.print') as output,
        ):
            launcher.run_update(['python3', 'pr-readiness.py'], args, self.checkout, tools)
            output.assert_called_once_with(proof, end='')

    def test_update_can_recheck_without_rewriting(self):
        launcher, tools, args, payload = self.update_fixture()
        args.write_receipt = False
        proof = json.dumps(payload)
        with (
            mock.patch.object(launcher, 'validate_update_request'),
            mock.patch.dict(os.environ, {'GH_TOKEN': 'fixture-read'}),
            mock.patch.object(subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=proof)) as run,
            mock.patch('builtins.print') as output,
        ):
            launcher.run_update(['python3', 'pr-readiness.py'], args, self.checkout, tools)
            run.assert_called_once()
            self.assertIn('--check-receipt', run.call_args.args[0])
            self.assertNotIn('--write-receipt', run.call_args.args[0])
            output.assert_called_once_with(proof, end='')

    def test_update_gate_loads_only_its_protected_siblings_in_isolated_python(self):
        launcher, _, _, _ = self.update_fixture()
        protected = self.parent / 'protected'
        protected.mkdir()
        (protected / 'policy_fixture.py').write_text('VERDICT = "protected"\n')
        (self.checkout / 'policy_fixture.py').write_text('VERDICT = "candidate"\n')
        (protected / 'pr-readiness.py').write_text(
            'import sys\nfrom policy_fixture import VERDICT\n'
            'assert sys.flags.isolated and sys.flags.no_site\nprint(VERDICT)\n'
        )
        tools = self.parent / 'tools'
        tools.mkdir()
        (tools / 'python3').symlink_to(sys.executable)
        with mock.patch.object(launcher, '__file__', str(protected / 'worker-readiness-entry.py')):
            command = launcher.gate_command(tools, self.checkout, 'update')
        result = subprocess.run(command, cwd=self.checkout, capture_output=True,
                                text=True, check=True, timeout=5)
        self.assertEqual(result.stdout.strip(), 'protected')

    def test_update_gate_parses_a_reply_using_only_the_protected_toolchain(self):
        launcher, _, _, _ = self.update_fixture()
        protected = self.parent / 'protected'
        protected.mkdir()
        tools = protected / 'bin'
        tools.mkdir()
        (tools / 'python3').symlink_to(sys.executable)
        version = f'python{sys.version_info.major}.{sys.version_info.minor}'
        site = protected / 'python' / 'lib' / version / 'site-packages'
        site.mkdir(parents=True)
        markdown = distribution('markdown-it-py')
        metadata = next(item.parent for item in markdown.files if item.name == 'METADATA')
        for installed, name in ((markdown, metadata), (markdown, 'markdown_it'),
                                (distribution('mdurl'), 'mdurl')):
            shutil.copytree(installed.locate_file(name), site / name)
        shutil.copyfile(SCRIPTS / 'pr-readiness.py', protected / 'readiness_impl.py')
        (protected / 'migration_scope.py').write_text(
            'require_policy_scope = require_policy_environment = lambda: None\n'
            'require_policy_path = require_policy_output = lambda *args: None\n'
            'readiness_repository = lambda: "example/sdk"\n'
        )
        (protected / 'pr-readiness.py').write_text(
            'from pathlib import Path\nimport runpy, sys\n'
            'module = runpy.run_path(str(Path(__file__).with_name("readiness_impl.py")))\n'
            'print(module["_coderabbit_reply_statement"](sys.stdin.read()))\n'
        )
        (self.checkout / 'markdown_it.py').write_text('raise RuntimeError("candidate package ran")\n')
        with mock.patch.object(launcher, '__file__', str(protected / 'worker-readiness-entry.py')):
            command = launcher.gate_command(tools, self.checkout, 'update')
        statement = f'No findings for {"a" * 40}.'
        reply = (
            '<!-- This is an auto-generated reply by CodeRabbit -->\n\n'
            f'`@example`\n\n{statement}\n\n_You are interacting with an AI system._'
        )
        for body, expected in ((reply, statement), (reply + '\n\nRate limit exceeded.', '')):
            with self.subTest(expected=expected):
                result = subprocess.run(command, cwd=self.checkout, input=body, capture_output=True,
                                        text=True, check=True, timeout=5)
                self.assertEqual(result.stdout.strip(), expected)

    def test_update_does_not_export_a_gate_that_failed_review(self):
        launcher, tools, args, payload = self.update_fixture()
        payload['status'] = 'fail'
        payload['lanes']['reviews'] = {'status': 'blocked', 'evidence': 'Review is missing'}
        with (
            mock.patch.object(launcher, 'validate_update_request'),
            mock.patch.dict(os.environ, {'GH_TOKEN': 'fixture-read'}),
            mock.patch.object(subprocess, 'run', return_value=SimpleNamespace(
                returncode=1, stdout=json.dumps(payload),
            )) as run,
            mock.patch('builtins.print') as output,
        ):
            with self.assertRaisesRegex(ValueError, 'did not admit'):
                launcher.run_update(['python3', 'pr-readiness.py'], args, self.checkout, tools)
            output.assert_not_called()
        self.assertEqual(run.call_count, 1)

    def test_update_rejects_a_stale_requested_head_before_running_dots(self):
        launcher, tools, args, _ = self.update_fixture()
        with mock.patch.object(subprocess, 'run', return_value=SimpleNamespace(
            returncode=0, stdout='c' * 40 + '\n',
        )) as run:
            with self.assertRaisesRegex(ValueError, 'target differs'):
                launcher.run_update(['python3', 'pr-readiness.py'], args, self.checkout, tools)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][0], '/usr/bin/git')
        self.assertEqual(run.call_args.args[0][-3:], ['rev-parse', '--verify', 'HEAD'])

    def test_create_installation_refuses_update_before_dispatch(self):
        launcher, tools, _, _ = self.update_fixture()
        argv = ['pr-readiness.py', '--phase', 'update', '--write-receipt']
        with (
            mock.patch.object(sys, 'argv', argv),
            mock.patch.object(launcher, 'check_installation', return_value=(self.checkout, tools)),
            mock.patch.object(launcher, 'run_update') as dispatch,
            mock.patch('sys.stderr'),
        ):
            with self.assertRaises(SystemExit) as error:
                launcher.main()
            self.assertEqual(error.exception.code, 2)
            dispatch.assert_not_called()

    def test_rejects_wrong_checkout_receipt_alias_and_origin(self):
        with self.assertRaisesRegex(ValueError, 'bound checkout'):
            self.scope.require_repository_path(self.parent, self.parent)
        for path in (self.parent / 'other.json', self.receipt.with_name('other.json')):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.scope.require_repository_path(self.checkout, path, output=True)
        target = self.parent / 'untouched'
        target.write_text('preserve')
        os.symlink(target, self.receipt)
        with self.assertRaisesRegex(ValueError, 'symlinks'):
            self.scope.require_repository_path(self.checkout, self.receipt, output=True)
        self.assertEqual(target.read_text(), 'preserve')
        self.git('remote', 'set-url', 'origin', 'https://github.com/example/other.git')
        with self.assertRaisesRegex(ValueError, 'origin differs'):
            self.scope.repository_identity(self.checkout)
