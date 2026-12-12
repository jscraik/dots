"""Exercise Dots commit and push checks in disposable Git repositories."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CHECK = "scripts/check-pr-description.py"
TEMPLATE = "codex/instructions/PULL_REQUEST_TEMPLATE.md"
DRAFT = """## Summary
Reject incomplete drafts before committing.
## Impact and risk
- **Boundaries:** Dots worktree only.
- **Merge risk and recovery:** Revert the hook configuration.
## Evidence
- **Behaviour:** Empty drafts now fail.
- **Validation:** Tested the CLI.
- Command: `git diff --check` -> pass
- **Limitations:** Local repository only.
## Reviewer focus
Check stale drafts after staging.
## Readiness
- **Receipts:** No publication requested.
- **Guarded body refresh:** No remote changes requested.
- **Hosted checks and independent review:** Pending publication.
- **Unresolved findings:** Awaiting review.
"""


class DescriptionTest(unittest.TestCase):
    def test_github_template_matches_the_local_check(self):
        source = (ROOT / TEMPLATE).read_text()
        link = "agents/16-git-and-release.md#provider-generated-pr-descriptions"
        self.assertEqual(source.replace(link, "../codex/instructions/" + link),
                         (ROOT / ".github/PULL_REQUEST_TEMPLATE.md").read_text())

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.root = self.home / "repo"
        self.root.mkdir()
        self.env = {"HOME": str(self.home), "PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1"}
        self.call("git", "init", "-b", "example")
        self.call("git", "config", "user.name", "Test")
        self.call("git", "config", "user.email", "test@example.invalid")
        self.prepare()

    def prepare(self):
        for relative in (CHECK, TEMPLATE, "prek.toml"):
            (self.root / relative).parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(ROOT / relative, self.root / relative)
        self.body = self.root / ".tmp/pr-description.md"
        self.body.parent.mkdir()
        self.call("git", "add", CHECK, TEMPLATE, "prek.toml")

    def test_push_from_subdirectory(self):
        self.body.write_text(DRAFT)
        self.call(sys.executable, self.root / CHECK, "review", cwd=self.body.parent)
        self.call("git", "commit", "-m", "test: record candidate")
        self.env["PRE_COMMIT_TO_REF"] = self.call("git", "rev-parse", "HEAD").strip()
        self.call(sys.executable, self.root / CHECK, "push", cwd=self.body.parent)

    def call(self, *args, ok=True, cwd=None):
        result = subprocess.run(args, cwd=cwd or self.root, env=self.env, text=True,
                                capture_output=True, timeout=30, check=False)
        self.assertEqual(result.returncode == 0, ok, result.stderr + result.stdout)
        return result.stdout if ok else result.stdout + result.stderr

    def test_unfinished(self):
        self.call(sys.executable, CHECK, "review", ok=False)
        for body in ("", (ROOT / TEMPLATE).read_text(), DRAFT.replace("Tested the CLI.", "<!-- todo -->"),
                     DRAFT.replace("## Summary", "## Other"), DRAFT.replace("Empty drafts now fail.", "TBD"),
                     DRAFT.replace("Command:", "Skipped:"), "```\n" + DRAFT + "```",
                     DRAFT + "\n## Summary\nDuplicate", DRAFT.replace(" -> pass", " -> blocked"),
                     DRAFT.replace("git diff --check", "  "), DRAFT.replace("pass", "blocked ( )"),
                     DRAFT.replace("pass", "not run (TBD)"), DRAFT.replace("## Reviewer focus", "## Other")):
            self.body.write_text(body)
            self.call(sys.executable, CHECK, "review", ok=False)

    def test_review(self):
        self.body.write_text(DRAFT)
        self.call(sys.executable, CHECK, "commit", ok=False)
        self.call(sys.executable, CHECK, "review")
        self.call(sys.executable, CHECK, "commit")
        self.body.write_text(DRAFT + "Additional evidence\n")
        self.call(sys.executable, CHECK, "commit", ok=False)
        self.body.write_text(DRAFT)
        (self.root / "example").write_text("change")
        self.call("git", "add", "example")
        self.call(sys.executable, CHECK, "commit", ok=False)

    def test_symlink(self):
        self.body.symlink_to(ROOT / TEMPLATE)
        self.assertIn("regular local file", self.call(sys.executable, CHECK, "review", ok=False))

    def test_changed_branch_and_tracked_body(self):
        self.body.write_text(DRAFT)
        self.call(sys.executable, CHECK, "review")
        self.call("git", "branch", "-m", "another")
        self.call(sys.executable, CHECK, "commit", ok=False)
        self.call("git", "add", ".tmp/pr-description.md")
        self.assertIn("untracked", self.call(sys.executable, CHECK, "review", ok=False))

    @unittest.skipUnless(shutil.which("prek"), "requires prek")
    def test_git_hooks(self):
        self.call("prek", "install")
        commit = ("git", "commit", "-m", "test: exercise local hooks")
        self.assertIn("PR description blocked", self.call(*commit, ok=False))
        self.body.write_text(DRAFT)
        self.call(sys.executable, CHECK, "review")
        self.call(*commit)
        self.assertIn("outgoing Git ref", self.call(sys.executable, CHECK, "push", ok=False))
        self.env["PRE_COMMIT_TO_REF"] = "HEAD^{tree}"
        self.call(sys.executable, CHECK, "push", ok=False)
        del self.env["PRE_COMMIT_TO_REF"]
        remote = str(self.home / "bare.git")
        self.call("git", "init", "--bare", remote)
        self.body.write_text(DRAFT + "Changed\n")
        self.assertIn("PR description blocked", self.call("git", "push", remote, "HEAD", ok=False))
        self.assertEqual(self.call("git", "ls-remote", remote), "")
        self.body.write_text(DRAFT)
        self.call("git", "push", remote, "HEAD")
