"""Exercise the Terminal verifier with synthetic tools, never real Electron."""

import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/verify-electron.py"

# Other hosts can exercise the CLI with the same disposable synthetic tools.
# macOS still runs the actual Seatbelt guard.
PORTABLE_PROBE = """
import runpy
import sys
from unittest.mock import patch

main = runpy.run_path(sys.argv.pop(1))["main"]
with patch.object(sys, "platform", "darwin"), patch.dict(
    main.__globals__, {"guarded": lambda command: command}
):
    sys.exit(main())
"""


class ProcessDeadline(unittest.TestCase):
    def test_timeout_stops_child_before_it_can_write(self):
        bounded = runpy.run_path(str(SCRIPT))["bounded"]
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "late"
            command = ["/bin/sh", "-c", "(sleep 1 && touch late) & wait"]
            with self.assertRaises(subprocess.TimeoutExpired):
                bounded(command, directory, {"PATH": os.defpath}, subprocess.DEVNULL, 0.3)
            time.sleep(1)
            self.assertFalse(marker.exists())


class DesktopVerification(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.env = {"HOME": temp.name, "PATH": f"{self.root}/bin:{os.defpath}", "BROWSER_WS": "fixture"}
        self.git("init", "-q")
        self.write("package.json", '{"scripts":{"test:desktop":"fixture"}}')
        self.write("package-lock.json", '{"packages":{"node_modules/electron":{"version":"1.2.3"}}}')
        self.tool("node_modules/.bin/electron", 'test "$1" = --version && echo v1.2.3')
        self.tool("bin/npm", 'test "$*" = "run test:desktop" && test -z "$BROWSER_WS"')
        self.commit()

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(content)
        return path

    def tool(self, name, command):
        self.write(name, "#!/bin/sh\n" + command + "\n").chmod(0o700)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, env=self.env, text=True).strip()

    def commit(self):
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
        self.head = self.git("rev-parse", "HEAD")

    def probe(self, expected, status, *options):
        cmd = [sys.executable, "-I", "-B"]
        if sys.platform != "darwin":
            cmd.extend(["-c", PORTABLE_PROBE])
        cmd.extend([str(SCRIPT), "--project", str(self.root), "--head", self.head])
        result = subprocess.run(cmd + list(options), capture_output=True, env=self.env, text=True, timeout=20)
        self.assertEqual(result.returncode, expected, result.stderr)
        self.assertTrue(result.stdout.startswith("ELECTRON_RESULT="))
        report = json.loads(result.stdout.split("=", 1)[1])
        self.assertEqual(report["status"], status, result.stderr)
        self.assertNotIn(str(self.root), result.stdout)
        return report

    def test_clean_success(self):
        info = self.probe(0, "pass")
        self.assertEqual(info["suite_access"], "guarded")
        self.assertEqual((info["head"], info["stage"], info["electron"]), (self.head, "test:desktop", "v1.2.3"))

    def test_explicit_terminal_keeps_suite_and_propagates_failure(self):
        info = self.probe(0, "pass", "--trusted-terminal")
        self.assertEqual(info["suite_access"], "trusted-terminal")
        self.tool("bin/npm", "exit 17")
        self.commit()
        self.assertEqual(self.probe(17, "fail", "--trusted-terminal")["exit"], 17)

    def test_explicit_terminal_still_checks_version_and_clean_source(self):
        self.tool("node_modules/.bin/electron", "echo v9.9.9")
        self.commit()
        self.assertEqual(self.probe(2, "blocked", "--trusted-terminal")["stage"], "startup")
        self.write("untracked", "keep")
        self.assertEqual(self.probe(2, "blocked", "--trusted-terminal")["stage"], "preflight")

    def test_timeout_after_startup(self):
        self.tool("bin/npm", "echo 'locator.click: Timeout' >&2; exit 1")
        self.commit()
        self.assertEqual(self.probe(1, "fail")["stage"], "test:desktop")

    def test_startup_failure(self):
        self.tool("node_modules/.bin/electron", "exit 134")
        self.commit()
        self.assertEqual(self.probe(134, "fail")["stage"], "startup")

    def test_wrong_version(self):
        self.tool("node_modules/.bin/electron", "echo v9.9.9")
        self.commit()
        self.assertEqual(self.probe(2, "blocked")["stage"], "startup")

    def test_stale_commit(self):
        self.head = "0" * 40
        self.assertEqual(self.probe(2, "blocked")["stage"], "preflight")

    def test_untracked_work(self):
        self.write("new-file", "keep")
        self.probe(2, "blocked")
        self.assertEqual((self.root / "new-file").read_text(), "keep")

    def test_source_changed_during_test(self):
        self.tool("bin/npm", "echo changed >> package.json")
        self.commit()
        self.assertEqual(self.probe(2, "blocked")["exit"], 0)

    def test_missing_test(self):
        self.write("package.json", '{"scripts":{}}')
        self.commit()
        self.probe(2, "blocked")
