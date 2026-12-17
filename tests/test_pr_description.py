"""Exercise Dots commit and push checks in disposable Git repositories."""
import importlib.util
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


def example_draft():
    lines = []
    for line in (ROOT / TEMPLATE).read_text().splitlines():
        if line.startswith("- Command:"):
            line += " `git diff --check` -> pass"
        elif line.startswith("- ") and line.endswith(":"):
            line += " Tested the CLI."
        lines.append(line)
    return "\n".join(lines) + "\n"


DRAFT = example_draft()


class MarkdownTest(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("description", ROOT / CHECK)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.template = (ROOT / TEMPLATE).read_text()

    def test_template_identity(self):
        for directory in (ROOT / ".github", ROOT, ROOT / "docs"):
            if directory.is_dir():
                self.assertFalse(any(p.stem.casefold() == "pull_request_template" for p in directory.iterdir()))
        blob = subprocess.check_output(["git", "hash-object", TEMPLATE], cwd=ROOT, text=True)
        self.assertEqual(blob.strip(), "c38d70261023f9663b25682ec97ccc9ff5d1214e")

    def test_accepted_drafts(self):
        self.module.validate(DRAFT, self.template)
        self.module.validate(DRAFT.replace("[ ]", "[x]"), self.template)
        self.module.validate(DRAFT.replace("- Command:", "- Command: `ruff check` -> pass\n- Command:"), self.template)
        self.module.validate("> ## Evidence\n> Example only\n\n" + DRAFT, self.template)

    def test_advisory_fields_are_optional(self):
        for label in ("PR structure", "Evidence categories", "PR artifacts"):
            row = f"- {label}: Tested the CLI."
            self.assertIn(row, DRAFT)
            self.module.validate(DRAFT.replace(row, ""), self.template)
            self.module.validate(DRAFT.replace(row, f"- {label}:"), self.template)
        with self.assertRaises(ValueError):
            self.module.validate(DRAFT.replace("- Before: Tested the CLI.", ""), self.template)

    def test_rejected_drafts(self):
        for invalid in (DRAFT.replace("## Summary", "## Summary\n- Command: `git status` -> pass"),
                        DRAFT.replace("The branch is dedicated", "Something else"),
                        DRAFT.replace("- Problem and who it affects:", "- Problem:"),
                        DRAFT.replace("- Change and intended outcome:", "- Problem and who it affects:"),
                        DRAFT.replace("- Before: Tested the CLI.", "- Before:"),
                        "".join("    " + line for line in DRAFT.splitlines(True)),
                        DRAFT.replace("## Evidence", "### Evidence"),
                        DRAFT.replace("- Command:", "> - Command:"),
                        DRAFT.replace("## Summary", "## Summary\n## Summary"),
                        DRAFT.replace("Tested the CLI.", "<!-- blank -->")):
            with self.subTest(body=invalid), self.assertRaises(ValueError):
                self.module.validate(invalid, self.template)


class DescriptionTest(unittest.TestCase):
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
        for relative in (CHECK, TEMPLATE, "prek.toml", "scripts/agent-ownership.py", "scripts/check-python-shape.py"):
            (self.root / relative).parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(ROOT / relative, self.root / relative)
        self.body = self.root / ".tmp/pr-description.md"
        self.body.parent.mkdir()
        self.call("git", "add", CHECK, TEMPLATE, "prek.toml", "scripts/agent-ownership.py", "scripts/check-python-shape.py")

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
                     DRAFT.replace("## Summary", "## Other"), DRAFT.replace("Tested the CLI.", "TBD"),
                     DRAFT.replace("Command:", "Skipped:"), "```\n" + DRAFT + "```",
                     DRAFT + "\n## Summary\nDuplicate", DRAFT.replace(" -> pass", " -> blocked"),
                     DRAFT.replace("git diff --check", "  "), DRAFT.replace("pass", "blocked ( )"),
                     DRAFT.replace("pass", "not run (TBD)"), DRAFT.replace("## Reviewer focus", "## Other")):
            self.body.write_text(body)
            self.call(sys.executable, CHECK, "review", ok=False)

    def assert_reordered_draft_rejected(self):
        summary, impact = DRAFT.split("## Impact and risk", 1)
        self.body.write_text("## Impact and risk" + impact + summary)
        self.assertIn("section order", self.call(sys.executable, CHECK, "review", ok=False))

    def test_markdown_structure(self):
        self.assert_reordered_draft_rejected()
        for body in ("".join("    " + line for line in DRAFT.splitlines(True)),
                     "".join("> " + line for line in DRAFT.splitlines(True)),
                     DRAFT.replace("## Evidence", "### Evidence"),
                     DRAFT.replace("## Reviewer focus", "## Reviewer focus\n## Extra"),
                     DRAFT.replace("## Readiness", "## Evidence\n## Readiness"),
                     DRAFT.replace("Tested the CLI.", "<!-- empty -->"),
                     DRAFT.replace("- Before:", "    - Before:")):
            with self.subTest(body=body):
                self.body.write_text(body)
                self.call(sys.executable, CHECK, "review", ok=False)
        self.body.write_text("> ## Evidence\n> Example only\n\n" + DRAFT)
        self.call(sys.executable, CHECK, "review")

    def test_review(self):
        self.body.write_text(DRAFT)
        self.call(sys.executable, CHECK, "commit", ok=False)
        (self.root / TEMPLATE).write_text((ROOT / TEMPLATE).read_text() + "\n## Extra\n")
        self.call(sys.executable, CHECK, "review")
        self.call(sys.executable, CHECK, "commit")
        self.body.write_text(DRAFT + "Additional evidence\n")
        self.call(sys.executable, CHECK, "commit", ok=False)
        self.body.write_text(DRAFT)
        (self.root / "example").write_text("change")
        self.call("git", "add", "example")
        self.call(sys.executable, CHECK, "commit", ok=False)
        self.call("git", "add", TEMPLATE)
        shutil.copyfile(ROOT / TEMPLATE, self.root / TEMPLATE)
        self.assertIn("Complete the Extra section", self.call(sys.executable, CHECK, "review", ok=False))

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
        # The direct prek integration must check the outgoing tree even with a changed index.
        self.call("prek", "install", "--hook-type", "pre-commit", "--hook-type", "pre-push")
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
        (self.root / TEMPLATE).write_text((ROOT / TEMPLATE).read_text() + "\n## Extra\n")
        self.call("git", "add", TEMPLATE)
        self.call("git", "push", remote, "HEAD")
