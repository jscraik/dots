"""Exercise the Terminal verifier with synthetic tools, never real Electron."""

import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from test_browser_server import can_guard_fixture

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/verify-electron.py"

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

    def test_normal_exit_stops_remaining_processes(self):
        bounded = runpy.run_path(str(SCRIPT))["bounded"]
        with tempfile.TemporaryDirectory() as directory:
            for code in (0, 3):
                command = ["/bin/sh", "-c", f"(sleep 1 && touch late) & exit {code}"]
                done = bounded(command, directory, {"PATH": os.defpath}, subprocess.DEVNULL, 5)
                self.assertEqual(done.returncode, code)
            time.sleep(1.2)
            self.assertFalse((Path(directory) / "late").exists())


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

    def run_main(self, *options):
        """Call the CLI in this process, so that coverage can see it."""
        main = runpy.run_path(str(SCRIPT))["main"]
        # Preserve guard construction even when the host refuses nested Seatbelt.
        guarded = main.__globals__["guarded"]

        def fixture_command(command):
            wrapped = guarded(command)
            self.assertEqual(wrapped[0], "/usr/bin/sandbox-exec")
            self.assertEqual(wrapped[-len(command):], command)
            self.assertIn(command[0], ("npm", str(self.root / "node_modules/.bin/electron")))
            return command

        guard = {}
        if not can_guard_fixture():
            print("Electron fixture only: checking command construction without native Seatbelt.", file=sys.stderr)
            guard["guarded"] = fixture_command
        argv = [str(SCRIPT), "--project", str(self.root), "--head", self.head, *options]
        with (tempfile.TemporaryFile("w+") as stderr, contextlib.redirect_stdout(io.StringIO()) as stdout,
              contextlib.redirect_stderr(stderr), patch.object(sys, "platform", "darwin"),
              patch.object(sys, "argv", argv), patch.dict(os.environ, self.env, clear=True),
              patch.dict(main.__globals__, guard)):
            try:
                code = main()
            except SystemExit as stopped:
                code = stopped.code
            stderr.seek(0)
            return code, stdout.getvalue(), stderr.read()

    def probe(self, expected, status, *options):
        code, stdout, stderr = self.run_main(*options)
        self.assertEqual(code, expected, stderr)
        self.assertTrue(stdout.startswith("ELECTRON_RESULT="))
        report = json.loads(stdout.split("=", 1)[1])
        self.assertEqual(report["status"], status, stderr)
        self.assertNotIn(str(self.root), stdout)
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

    def test_stop_signals_kill_the_suite_and_keep_their_exit_code(self):
        for name, expected in (("INT", 2), ("HUP", 128 + signal.SIGHUP), ("TERM", 128 + signal.SIGTERM)):
            with self.subTest(signal=name):
                late = self.root / "late"
                self.tool("bin/npm", f"(sleep 1; touch '{late}') & kill -{name} $PPID; wait")
                self.commit()
                handler = signal.getsignal(signal.SIGTERM)
                self.assertEqual(self.probe(expected, "blocked")["stage"], "test:desktop")
                self.assertEqual(signal.getsignal(signal.SIGTERM), handler)
                time.sleep(1.2)
                self.assertFalse(late.exists())

    def test_signal_during_startup_waits_for_the_child(self):
        script = runpy.run_path(str(SCRIPT))
        real, started = subprocess.Popen, []

        def popen(*args, **kwargs):
            os.kill(os.getpid(), signal.SIGTERM)
            started.append(real(*args, **kwargs))
            return started[0]

        with patch.object(subprocess, "Popen", popen), self.assertRaises(SystemExit) as stopped:
            script["bounded"](["/bin/sleep", "30"], self.root, {"PATH": os.defpath}, subprocess.DEVNULL, 10)
        self.assertEqual(stopped.exception.code, 128 + signal.SIGTERM)
        self.assertEqual(started[0].returncode, -signal.SIGKILL)
