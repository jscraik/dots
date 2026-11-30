"""Exercise worker readiness containment without a privileged installation."""

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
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
