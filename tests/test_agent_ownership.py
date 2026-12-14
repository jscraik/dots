"""Exercise the cooperative writer contract with disposable Git checkouts."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from coverage_fixture import fixture_python


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/agent-ownership.py"


class OwnershipTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.env = {"PATH": os.environ["PATH"], "HOME": temp.name, "GIT_CONFIG_NOSYSTEM": "1"}
        self.git("init", "-q", "-b", "task")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "user.name", "Fixture")
        self.git("commit", "--allow-empty", "-qm", "base")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, env=self.env, check=True)

    def start(self, *args, cwd=None):
        return subprocess.Popen(
            [*fixture_python(SCRIPT.parents[1]), "-I", "-B", str(SCRIPT), *args],
            cwd=cwd or self.root, env=self.env, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )

    def cli(self, *args, ok=True, cwd=None):
        process = self.start(*args, cwd=cwd)
        out, err = process.communicate(timeout=15)
        self.assertEqual(process.returncode, 0 if ok else 1, (args, out, err))
        if not ok:
            self.assertIn("ownership check failed", err)
        return json.loads(out) if out else None

    def test_simultaneous_claims_have_one_winner(self):
        workers = [self.start("claim", owner, "src") for owner in ("first", "second")]
        outputs = [proc.communicate(timeout=15) for proc in workers]
        self.assertEqual(sorted(proc.returncode for proc in workers), [0, 1], outputs)
        self.assertIn(self.cli("status")["owner"], ("first", "second"))

    def test_linked_checkout_and_transfer(self):
        other = self.root / "linked"
        self.git("worktree", "add", "-qb", "other", other)
        self.cli("claim", "alpha", "src")
        self.cli("claim", "beta", "docs", cwd=other, ok=False)
        self.cli("guard", cwd=other, ok=False)
        self.cli("release", "alpha", cwd=other, ok=False)
        self.cli("offer", "alpha", "beta")
        self.cli("guard", ok=False)
        self.cli("accept", "gamma", ok=False)
        self.cli("accept", "beta", cwd=other, ok=False)
        self.cli("accept", "beta")
        self.cli("check", "beta", "src/a")
        self.cli("release", "alpha", ok=False)
        self.cli("release", "beta")
        self.assertIsNone(self.cli("status"))

    def test_pending_owner_and_dirty_handoff(self):
        self.cli("claim", "a", "src")
        self.cli("offer", "a", "b")
        self.cli("release", "a", ok=False)
        self.cli("claim", "c", "src", ok=False)
        self.cli("cancel", "b", ok=False)
        (self.root / "src").write_text("pending")
        self.cli("accept", "b", ok=False)
        self.cli("guard", ok=False)
        self.cli("cancel", "a")
        self.cli("offer", "a", "b")
        self.git("add", "src")
        self.cli("accept", "b", ok=False)
        self.cli("cancel", "a")
        self.cli("offer", "a", "b")
        (self.root / "src").write_text("edited")
        self.cli("accept", "b", ok=False)
        self.cli("cancel", "a")
        self.cli("release", "a")

    def test_recover_unavailable_writer(self):
        other = self.root / "linked"
        self.git("worktree", "add", "-qb", "other", other)
        self.cli("claim", "alpha", "src", cwd=other)
        active = self.cli("status", "--recovery")
        self.cli("release", "alpha", cwd=other)
        self.cli("claim", "alpha", "src", cwd=other)
        current = self.cli("status", "--recovery")
        self.assertEqual(active["claim"], current["claim"])
        recover = ("recover", "--confirm-authorized-no-writer")
        self.cli(*recover, json.dumps(active), ok=False)
        self.cli("offer", "alpha", "beta", cwd=other)
        self.git("worktree", "remove", other)
        pending = self.cli("status", "--recovery")
        missing_confirmation = self.start("recover", json.dumps(pending))
        missing_confirmation.communicate(timeout=15)
        self.assertEqual(missing_confirmation.returncode, 2)
        self.cli("release", "alpha", ok=False)
        self.cli("accept", "beta", ok=False)
        self.cli(*recover, json.dumps(current), ok=False)
        self.assertEqual(self.cli("status", "--recovery"), pending)
        self.assertIsNone(self.cli(*recover, json.dumps(pending)))
        self.cli("claim", "beta", "docs")
        self.cli("check", "beta", "docs")

    def test_staged_paths_and_stale_head(self):
        self.cli("guard")
        self.cli("claim", "a", "src")
        (self.root / "src").mkdir()
        (self.root / "src/a").write_text("test")
        self.git("add", "src/a")
        self.cli("guard")
        self.git("commit", "-qm", "advance")
        self.cli("check", "a", "src/a", ok=False)
        self.cli("release", "a")
        self.cli("claim", "next", "dest")
        self.git("mv", "src/a", "dest")
        self.cli("guard", ok=False)

    def test_reject_ambiguous_or_unassigned_paths(self):
        (self.root / "alias").symlink_to("src")
        for path in ("", "a/../b", "/tmp", "./a", ".git/config", "alias/file"):
            self.cli("claim", "a", path, ok=False)
        self.cli("claim", "a", "src")
        self.cli("check", "a", "src2/test", ok=False)
        self.cli("check", "a", "SRC/test", ok=False)
        self.cli("check", "other", "src", ok=False)
        self.cli("offer", "a", "a", ok=False)

    def test_corrupt_record_stays_blocking(self):
        record = self.root / ".git/dots-agent-owner.json"
        for invalid in ("{", "[]", "{}", '{"owner":"test"}'):
            record.write_text(invalid)
            self.cli("guard", ok=False)
            self.cli("claim", "a", "src", ok=False)
            self.assertEqual(record.read_text(), invalid)
