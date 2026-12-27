"""Check the browser server's path guard with disposable files and no browser."""

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from functools import cache
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/browser-server.py"
SPEC = importlib.util.spec_from_file_location("browser_server", SCRIPT)
SERVER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SERVER)


@cache
def can_guard_fixture():
    """Only synthetic process tests can run without a native guard."""
    if sys.platform != "darwin":
        print("Fixture only: native Seatbelt requires macOS.", file=sys.stderr)
        return False
    probe = subprocess.run(SERVER.guarded([], ["/usr/bin/true"]), capture_output=True, timeout=10)
    if probe.returncode == 71 and b"sandbox_apply: Operation not permitted" in probe.stderr:
        print("Fixture only: this host denied nested Seatbelt. Native protection is unverified.", file=sys.stderr)
        return False
    probe.check_returncode()
    return True


class BrowserServerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def write(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("dummy")
        return path

    def test_profile_passes_resolved_paths_as_parameters(self):
        target = self.write('odd "name)')
        link = self.root / "link"
        link.symlink_to(target)
        command = SERVER.guarded([link], ["true"])
        self.assertIn(f"DENY0={target}", command)
        self.assertNotIn(str(self.root), command[command.index("-p") + 1])

    @unittest.skipUnless(sys.platform == "darwin", "Seatbelt is macOS only")
    def test_denied_paths_are_unreadable_to_child_processes(self):
        secret, nested, plain = self.write("secret"), self.write("keys/id"), self.write("plain")
        denied = [secret, nested.parent]
        link = self.root / "link"
        link.symlink_to(secret)
        for path, readable in ((secret, False), (link, False), (nested, False), (plain, True)):
            command = SERVER.guarded(denied, ["/bin/sh", "-c", '/bin/cat "$0"', str(path)])
            result = subprocess.run(command, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode == 0, readable, result.stderr)
            self.assertEqual(result.stdout, "dummy" if readable else "")

    def test_default_secrets_ignore_the_home_variable(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.root)}):
            self.assertNotEqual(SERVER.account_home(), self.root)

    def run_main(self, platform):
        self.write("package.json")
        chromium = self.write("chromium")
        chromium.chmod(0o700)
        argv = ["browser-server", "--playwright", str(self.root), "--chromium", str(chromium)]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(SERVER.sys, "platform", platform), \
                mock.patch.object(SERVER.shutil, "which", return_value="/bin/node"), \
                mock.patch.object(SERVER.signal, "signal"), \
                mock.patch.object(SERVER, "serve", return_value=0) as serve:
            return SERVER.main(), serve

    def test_server_runs_node_under_the_guard(self):
        code, serve = self.run_main("darwin")
        command = serve.call_args.args[0]
        self.assertEqual((code, command[0]), (0, SERVER.SANDBOX_EXEC))
        self.assertIn("/bin/node", command)
        secret = os.path.realpath(SERVER.account_home() / ".codex/.env")
        self.assertIn(f"DENY0={secret}", command)

    def test_other_platforms_start_nothing(self):
        with mock.patch.object(SERVER.sys, "stderr"):
            code, serve = self.run_main("linux")
        self.assertEqual(code, 2)
        serve.assert_not_called()

    def test_serve_returns_the_child_status_with_a_minimal_environment(self):
        check = "import os, sys; sys.exit(3 if 'PRIVATE_TEST' not in os.environ else 4)"
        with mock.patch.dict(os.environ, {"PRIVATE_TEST": "hidden"}):
            self.assertEqual(SERVER.serve([sys.executable, "-c", check]), 3)

    def test_termination_exits_with_the_signal_status(self):
        with self.assertRaises(SystemExit) as stopped:
            SERVER.stop(15, None)
        self.assertEqual(stopped.exception.code, 143)

    @unittest.skipUnless(sys.platform == "darwin", "Seatbelt is macOS only")
    def test_termination_stops_the_running_script(self):
        self.write("package.json")
        node = self.write("node")
        node.write_text("#!/bin/sh\necho ready\nexec /bin/sleep 30\n")
        node.chmod(0o700)
        command = [sys.executable, "-B", SCRIPT, "--playwright", self.root, "--chromium", node]
        if not can_guard_fixture():
            print("Browser termination fixture only: no native path guard.", file=sys.stderr)
            # Exercise the same signal handler and child cleanup with the fixed
            # fixture executable only. Never start a real browser unguarded.
            program = (
                "import runpy, signal, sys; server = runpy.run_path(sys.argv[1]); "
                "signal.signal(signal.SIGTERM, server['stop']); "
                "sys.exit(server['serve']([sys.argv[2]]))"
            )
            command = [sys.executable, "-I", "-B", "-c", program, SCRIPT, node]
        env = os.environ | {"PATH": f"{self.root}{os.pathsep}{os.defpath}"}
        with subprocess.Popen(command, env=env, stdout=subprocess.PIPE, text=True) as script:
            self.addCleanup(script.kill)
            self.assertEqual(script.stdout.readline(), "ready\n")
            script.terminate()
            # The pipe closes only when the child holding it has stopped too.
            self.assertEqual(script.communicate(timeout=10)[0], "")
        self.assertEqual(script.returncode, 143)

    def test_rejects_a_missing_browser(self):
        self.write("package.json")
        result = subprocess.run(
            [sys.executable, "-B", SCRIPT, "--playwright", self.root,
             "--chromium", self.root / "absent"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 2)
        self.assertIn("--chromium must name an executable file", result.stderr)


if __name__ == "__main__":
    unittest.main()
