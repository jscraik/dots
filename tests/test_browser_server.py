"""Check the browser server's path guard with disposable files and no browser."""

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/browser-server.py"
SPEC = importlib.util.spec_from_file_location("browser_server", SCRIPT)
SERVER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SERVER)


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
