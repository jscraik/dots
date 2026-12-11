"""Verify the project-document inventory through its normal command."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CHECKER = Path(__file__).resolve().parents[1] / "scripts/check-project-docs.py"
ROOT_FILES = (
    "AGENTS.md", "README.md", "SECURITY.md", "CONTRIBUTING.md",
    "GLOSSARY.md", "ARCHITECTURE.md", "CODESTYLE.md", "LICENSE",
)


class ProjectDocsTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for name in ROOT_FILES:
            (self.root / name).write_text(f"# {name}\n", encoding="utf-8")

    def run_check(self, *options: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-B", str(CHECKER), "--json", *options],
            cwd=self.root, capture_output=True, timeout=15, check=False,
        )

    def git(self, *args: str) -> None:
        subprocess.run(
            ["git", *args], cwd=self.root, capture_output=True,
            timeout=15, check=True,
        )

    def test_root_passes_when_each_required_file_has_content(self) -> None:
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(json.loads(result.stdout)["findings"], [])

    def test_root_requires_codestyle_and_license(self) -> None:
        (self.root / "CODESTYLE.md").unlink()
        (self.root / "LICENSE").unlink()
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        findings = json.loads(result.stdout)["findings"]
        self.assertEqual([(finding["path"], finding["rule"]) for finding in findings], [
            ("CODESTYLE.md", "document-missing"),
            ("LICENSE", "document-missing"),
        ])

    def test_reports_each_missing_or_unusable_root_doc(self) -> None:
        (self.root / "SECURITY.md").unlink()
        (self.root / "CONTRIBUTING.md").write_text("  \n", encoding="utf-8")
        (self.root / "GLOSSARY.md").unlink()
        (self.root / "GLOSSARY.md").symlink_to(self.root / "README.md")
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        findings = json.loads(result.stdout)["findings"]
        self.assertEqual({(finding["path"], finding["rule"]) for finding in findings}, {
            ("CONTRIBUTING.md", "document-empty"),
            ("SECURITY.md", "document-missing"),
            ("GLOSSARY.md", "document-type"),
        })

    def test_selected_subfolder_requires_readme_and_agents(self) -> None:
        target = self.root / "src"
        target.mkdir()
        (target / "README.md").write_text("# Source\n", encoding="utf-8")
        result = self.run_check("src")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["findings"][0]["path"], "src/AGENTS.md")
        (target / "AGENTS.md").write_text("# Scope\n", encoding="utf-8")
        self.assertEqual(self.run_check("src").returncode, 0)

    def test_rejects_traversal_and_symlinked_directories(self) -> None:
        self.assertEqual(self.run_check("../other").returncode, 2)
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        result = self.run_check("alias")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["findings"][0]["rule"], "directory")

    def test_tracked_inventory_excludes_an_explicit_fixture_tree(self) -> None:
        self.git("-c", "init.defaultBranch=main", "init")
        for folder in ("src", "fixtures/generated"):
            target = self.root / folder
            target.mkdir(parents=True)
            (target / "example.txt").write_text("Source\n", encoding="utf-8")
        self.git("add", "src", "fixtures")
        result = self.run_check("--tracked", "--exclude", "fixtures")
        self.assertEqual(result.returncode, 1, result.stderr)
        findings = json.loads(result.stdout)["findings"]
        self.assertEqual({finding["path"] for finding in findings}, {"src/AGENTS.md", "src/README.md"})
