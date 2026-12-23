"""Exercise the browser CLI without opening a real browser or using a live profile."""

import json
import os
import runpy
import shlex
import signal
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from coverage_fixture import ROOT, fixture_python_no_bytecode


CHECK = ROOT / "scripts/check-browser.py"
DENIAL = "bootstrap_check_in org.chromium.Chromium.MachPortRendezvousServer.123: Permission denied (1100)"
DOM = "<html><head></head><body></body></html>"


class BrowserProbeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.binary = self.root / "fake chromium"

    def run_cli(self, *args, data="", exit_code=1):
        env = {"HOME": str(self.root), "TMPDIR": str(self.root), "PRIVATE_TEST": "hidden"}
        result = subprocess.run([*fixture_python_no_bytecode(ROOT), CHECK, *args], env=env, input=data,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, exit_code, result.stderr)
        self.assertNotIn("hidden", result.stdout + result.stderr)
        self.assertNotIn(str(self.root), result.stdout)
        self.assertFalse(list(self.root.glob("dots-browser-*")))
        return json.loads(result.stdout) if exit_code != 2 else None

    def fake(self, body):
        self.binary.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
        self.binary.chmod(0o700)

    def test_only_isolated_blank_page_succeeds(self):
        self.fake("""test "$PWD" = "$HOME"
test "$TMPDIR" = "$HOME"
test -z "${PRIVATE_TEST:-}"
test "$*" = "--headless --disable-background-networking --no-first-run --user-data-dir=$HOME/profile --dump-dom about:blank"
mkdir "$HOME/profile"
echo '<html><head></head><body></body></html>'""")
        result = self.run_cli("--chromium", self.binary, exit_code=0)
        self.assertEqual((result["status"], result["returncode"]), ("ok", 0))

    def test_mach_failure_beats_dom_and_suppresses_stderr(self):
        self.fake(f"echo '{DOM}'\necho 'hidden {DENIAL}' >&2\nexit 133")
        result = self.run_cli("--chromium", self.binary)
        self.assertEqual((result["status"], result["returncode"]), ("mach_registration_denied", 133))

    def test_timeout(self):
        self.fake("sleep 30")
        self.assertEqual(self.run_cli("--chromium", self.binary, "--timeout", "1")["status"], "timeout")

        for signum, expected in ((signal.SIGINT, -signal.SIGINT), (signal.SIGTERM, 128 + signal.SIGTERM)):
            with self.subTest(signum=signum):
                self.check_interrupt_cleanup(signum, expected)

    def check_interrupt_cleanup(self, signum, expected):
        # The probe gives the browser a fresh home and a separate session.
        pid_file = self.root / "pid"
        pid_file.unlink(missing_ok=True)
        self.fake(f'echo "$$" > {shlex.quote(str(pid_file))}\nkill -{int(signum)} "$PPID"\nexec sleep 4')
        env = {"HOME": str(self.root), "TMPDIR": str(self.root)}
        result = subprocess.run([*fixture_python_no_bytecode(ROOT), CHECK, "--chromium", self.binary],
                                env=env, capture_output=True, timeout=3)
        self.assertEqual(result.returncode, expected)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(pid_file.read_text()), 0)
        self.assertNotIn(b'"status": "timeout"', result.stdout)
        self.assertFalse(list(self.root.glob("dots-browser-*")))

    def test_cancellation_during_handler_restoration(self):
        execute = runpy.run_path(str(CHECK))["execute"]
        old_handler = object()
        active_handlers = {}

        def signal_handler(signum, handler):
            previous = active_handlers.get(signum, old_handler)
            if signum == signal.SIGTERM and handler is old_handler:
                previous(signum, None)
            active_handlers[signum] = handler
            return previous

        with patch.dict(execute.__globals__, launch=lambda *_: ("ok", 0)):
            with patch.object(signal, "signal", side_effect=signal_handler):
                with self.assertRaises(SystemExit) as exit_status:
                    execute([], str(self.root), 1)
        self.assertEqual(exit_status.exception.code, 128 + signal.SIGTERM)

    def test_cancellation_takes_precedence_over_launch_failure(self):
        execute = runpy.run_path(str(CHECK))["execute"]

        def interrupted_launch(*_args, **_kwargs):
            signal.raise_signal(signal.SIGTERM)
            raise OSError("synthetic launch failure")

        with patch.object(subprocess, "Popen", side_effect=interrupted_launch):
            with self.assertRaises(SystemExit) as exit_status:
                execute([], str(self.root), 1)
        self.assertEqual(exit_status.exception.code, 128 + signal.SIGTERM)

        with patch.object(subprocess, "Popen", side_effect=OSError("synthetic launch failure")):
            with self.assertRaisesRegex(OSError, "synthetic launch failure"):
                execute([], str(self.root), 1)

    def test_timeout_keeps_a_known_failure(self):
        self.fake(f"echo '{DENIAL}' >&2\nsleep 30")
        result = self.run_cli("--chromium", self.binary, "--timeout", "1")
        self.assertEqual(result["status"], "mach_registration_denied")

    def test_helpers_are_stopped_after_a_normal_exit(self):
        marker = self.root / "survived"
        self.fake(f"(sleep 1; : > '{marker}') >/dev/null 2>&1 &\necho '{DOM}'")
        self.run_cli("--chromium", self.binary, exit_code=0)
        time.sleep(2)
        self.assertFalse(marker.exists())

    def test_timeout_survives_a_helper_that_escapes_the_group(self):
        escape = "import os, time; os.fork() and os._exit(0); os.setsid(); time.sleep(8)"
        self.fake(f"'{fixture_python_no_bytecode(ROOT)[0]}' -c '{escape}'\nsleep 30")
        self.assertEqual(self.run_cli("--chromium", self.binary, "--timeout", "1")["status"], "timeout")

    def test_wrong_dom(self):
        self.fake("echo hidden")
        self.assertEqual(self.run_cli("--chromium", self.binary)["status"], "unexpected_dom")

    def test_missing_or_non_executable(self):
        self.assertEqual(self.run_cli("--chromium", self.binary)["status"], "missing")
        self.binary.touch(mode=0o600)
        self.assertEqual(self.run_cli("--chromium", self.binary)["status"], "not_executable")

    def test_offline_diagnosis_cannot_pass(self):
        for text, expected in [(DENIAL, "mach_registration_denied"),
                               ("IAB browser belongs to another task.", "iab_owner_conflict"),
                               ("Permission denied (1100)", "unknown_failure"), (DOM, "unknown_failure")]:
            with self.subTest(text=text):
                self.assertEqual(self.run_cli("--diagnose", data="hidden " + text)["status"], expected)

        limit = 1024 * 1024
        for offset, expected in [(limit - len(DENIAL), "mach_registration_denied"),
                                 (limit - len(DENIAL) + 1, "unknown_failure"),
                                 (limit, "unknown_failure")]:
            with self.subTest(offset=offset):
                result = self.run_cli("--diagnose", data=" " * offset + DENIAL)
                self.assertEqual(result["status"], expected)

    def test_reject_invalid_options(self):
        for args in [[], ["--chromium", "relative"], ["--diagnose", "--chromium", self.binary],
                     ["--chromium", self.binary, "--timeout", "0"]]:
            self.run_cli(*args, exit_code=2)
