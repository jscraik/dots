"""Offline CLI policy checks and disposable command admission tests."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from coverage_fixture import fixture_python
from hook_fixture import HookFixture

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / 'scripts/check-cli-compatibility.py'
SOURCE = (ROOT / 'codex/config.toml').read_text()


class CliCompatibilityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.env = {'HOME': str(self.home), 'PATH': str(self.home)}

    def check(self, *args):
        command = [*fixture_python(ROOT), '-I', '-B', str(CHECK), *args]
        return subprocess.run(command,
                              cwd=self.home, env=self.env, capture_output=True,
                              text=True, timeout=15, check=False)

    def test_default_checks_portable_policy_without_tools(self):
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_capabilities_fail(self):
        path = self.home / 'config.toml'
        tokens = ('"api.cloudflare.com"', '"circleci.com"', '"tessl.io"', '"api.github.com"',
                  'WRANGLER_SEND_METRICS', '.wrangler/logs', '.codex/.env')
        candidates = [SOURCE.replace(token, '"removed"' if token.startswith('"') else 'removed')
                      for token in tokens]
        for table, grant in [('network.domains', '"*" = "allow"'),
                             ('workspace_roots', '"~/Library/Preferences" = true'),
                             ('filesystem', '"~/Library/Preferences/.wrangler/config" = "write"')]:
            header = f'[permissions.workspace-net.{table}]'
            candidates.append(SOURCE.replace(header, header + '\n' + grant))
        for profile in ('workspace-net', 'readonly-net'):
            for section, access in (('workspace_roots', 'true'), ('filesystem', '"write"')):
                header = f'[permissions.{profile}.{section}]'
                grant = f'"~/Library/Preferences/.wrangler/logs/../config" = {access}'
                candidates.append(SOURCE.replace(header, header + '\n' + grant))
        for index, candidate in enumerate(candidates):
            with self.subTest(index=index):
                path.write_text(candidate)
                result = self.check('--config', path)
                self.assertEqual(result.returncode, 1)
                self.assertTrue(result.stderr)

    def test_installed_absolute_roots(self):
        path = self.home / '.codex/config.toml'
        path.parent.mkdir()
        path.write_text(SOURCE.replace('~/', str(self.home) + '/'))
        self.assertEqual(self.check('--installed').returncode, 0)
        path.write_text('invalid')
        self.assertEqual(self.check('--installed').returncode, 1)

    def test_services_report_failures_without_echoing_output(self):
        for tool in ('op', 'gh', 'wrangler', 'ollama', 'docker', 'npm'):
            path = self.home / tool
            path.write_text('#!/bin/sh\necho private-marker\n')
            path.chmod(0o700)
        self.assertEqual(self.check('--services').returncode, 0)
        (self.home / 'op').write_text('#!/bin/sh\necho "account is not signed in" >&2\nexit 1\n')
        self.assertIn('account signed out', self.check('--services').stdout)
        (self.home / 'op').write_text('#!/bin/sh\necho "desktop app" >&2\nexit 1\n')
        (self.home / 'wrangler').write_text('#!/bin/sh\necho "Failed to write to log file"\n')
        result = self.check('--services')
        self.assertEqual(result.returncode, 1)
        self.assertIn('Desktop connection failed', result.stdout)
        self.assertIn('log write failed', result.stdout)
        self.assertNotIn('private-marker', result.stdout + result.stderr)

    def test_missing_binaries_fail(self):
        result = self.check('--versions')
        self.assertEqual(result.returncode, 1)
        self.assertIn('gh --version missing', result.stdout)
        isolated = self.check('--versions', '--tool', 'go')
        self.assertEqual(isolated.stdout.strip(), 'go version missing')
        self.assertNotEqual(self.check('--tool', 'go').returncode, 0)

    def test_direct_diagnostics_pass_both_hooks(self):
        fixture = HookFixture(self)
        self.addCleanup(fixture.assert_preserved, self)
        for command in ('gh auth status', 'wrangler whoami', 'op whoami', 'circleci --version',
                        'tessl --version', 'python3 -B scripts/check-cli-compatibility.py'):
            for hook in ('pre-tool-use-dispatch.sh', 'pre-tool-use-guard.sh'):
                with self.subTest(command=command, hook=hook):
                    result = fixture.run(hook, {'tool_input': {'command': command}})
                    self.assertEqual(result.returncode, 0, result.stderr)
                    reply = json.loads(result.stdout)
                    self.assertNotEqual(reply.get('decision'), 'block')
                    self.assertNotIn(reply.get('hookSpecificOutput', {}).get('permissionDecision'),
                                     ('ask', 'deny'))
