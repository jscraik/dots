"""Check installer deadlines without waiting for wall-clock timeouts."""
import importlib.util
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


class InstallerTimeoutTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parents[1]
        script = self.root / 'codex/scripts/install-codex.py'
        spec = importlib.util.spec_from_file_location('timeout_fixture', script)
        self.installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.installer)

    def run_child(self, mode, operation):
        marker = {'home': str(self.root), 'mode': mode}
        args = SimpleNamespace(operation=operation, plan_digest='a' * 64, desktop_review_sha256=None)
        with (mock.patch.object(self.installer, 'clean_environment', return_value={}),
              mock.patch.object(self.installer, 'protected_python_command', return_value=['fixture']),
              mock.patch.object(subprocess, 'run') as run):
            run.return_value = subprocess.CompletedProcess([], 0, '{}')
            self.installer._commands.run_prepared_child(args, self.root, marker, self.root, None)
            return run.call_args.kwargs['timeout']

    def test_machine_publication_has_time_for_validation_and_projection(self):
        for operation in ('apply', 'check', 'rollback'):
            with self.subTest(operation=operation):
                self.assertEqual(self.run_child('machine', operation), 7200)
                self.assertEqual(self.run_child('fixture', operation), 1200)
        self.assertEqual(self.run_child('machine', 'prepare-desktop-review'), 1200)

    def test_toolchain_timeout_still_stops_installation(self):
        with mock.patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('identity', 120)) as run:
            with self.assertRaises(subprocess.TimeoutExpired):
                self.installer.hook_toolchain_snapshot()
        self.assertEqual(run.call_args.kwargs['timeout'], 120)
