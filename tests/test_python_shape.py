"""Exercise the Python source-shape validator through its CLI."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


VALIDATOR = Path(__file__).resolve().parents[1] / "scripts/check-python-shape.py"


def fixture(code: str, lines: int = 150) -> str:
    return code + "# Fixture file-size boundary\n" * (lines - code.count("\n"))


class PythonShapeTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("DOTS_RERUN_PROBE") == "1", "requires DOTS_RERUN_PROBE=1")
    def test_intentional_smarter_testing_rerun_probe(self) -> None:
        self.fail("Expected failure on the isolated Smarter Testing verification branch")

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()

    def write(self, source: str, name: str = "module.py") -> Path:
        file = self.root / name
        file.write_text(source, encoding="utf-8")
        return file

    def run_check(self, *args: str | Path, stdin: bytes | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-B", str(VALIDATOR), *map(str, args)],
            input=stdin, capture_output=True, timeout=15, check=False,
        )

    def assert_outcome(self, code: str, expected: bytes, name: str = "module.py") -> None:
        result = self.run_check(self.write(code, name))
        self.assertEqual(result.returncode, int(bool(expected)), result.stdout + result.stderr)
        self.assertEqual(result.stderr, b"")
        if expected:
            self.assertIn(expected, result.stdout)
        else:
            self.assertEqual(result.stdout, b"")

    def test_file_size_boundaries(self) -> None:
        for length, result in ((1, b""), (149, b""), (150, b""), (500, b""), (501, b"501 lines")):
            with self.subTest(length=length):
                self.assert_outcome(fixture("def run(): return 1\n", length), result)

    def test_function_uses_declaration_and_physical_lines(self) -> None:
        header = "@decorator\nasync def run():\n"
        source = header + "\n" * 13 + "    return 1\n"
        self.assert_outcome(fixture(source), b"")
        self.assert_outcome(fixture(source.replace("\n    return", "\n\n    return")), b"16 lines (max 15)")

    def test_nested_blocks_and_elif(self) -> None:
        body = (
            "def run():\n"
            "    if a:\n        return 1\n"
            "    elif b:\n"
            "        with ctx():\n"
            "            for x in items:\n"
            "                return x\n"
        )
        self.assert_outcome(fixture(body), b"")
        nested = body.replace("                return x", "                if x:\n                    return x")
        self.assert_outcome(fixture(nested), b"has depth 4")

    def test_nested_function_nesting_is_measured_in_its_own_scope(self) -> None:
        source = (
            "def outer():\n    if ready:\n"
            "        def inner():\n            with ctx():\n"
            "                for item in items:\n                    if item:\n"
            "                        return item\n"
            "        return inner\n"
        )
        self.assert_outcome(fixture(source), b"")

    def test_short_files_still_enforce_lambda_size(self) -> None:
        self.assert_outcome("value = lambda: 1\n", b"")
        self.assert_outcome("value = lambda: (\n" + "\n" * 14 + "1)\n", b"function-size")

    def test_complexity_boundary_on_explicit_and_nul_paths(self) -> None:
        header = "def choose(value):  # noqa: C901\n"
        branches = [f"    if value == {i}: return {i}\n" for i in range(10)]
        self.assert_outcome(header + "".join(branches[:-1]), b"")
        path = self.write(header + "".join(branches))
        for result in (self.run_check(path), self.run_check("--stdin0", stdin=bytes(path) + b"\0")):
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn(b"C901", result.stdout)

    def test_missing_ruff_blocks_validation(self) -> None:
        result = self.run_check("--ruff", self.root / "missing", self.write("value = 1\n"))
        self.assertEqual(result.returncode, 2)

    def test_invalid_source_and_empty_selection_fail(self) -> None:
        self.assert_outcome("def \n", b"could not read or parse")
        result = self.run_check("--stdin0", stdin=b"")
        self.assertEqual(result.returncode, 2)

    def test_nul_paths_include_spaces(self) -> None:
        valid = self.write(fixture("def run(): return 1\n"), "with spaces.py")
        invalid = self.write("data =\n")
        paths = bytes(valid) + b"\0" + bytes(invalid) + b"\0"
        result = self.run_check("--stdin0", stdin=paths)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn(bytes(valid), result.stdout)
        self.assertIn(bytes(invalid), result.stdout)

    def test_project_inventory_has_no_exemptions(self):
        result = subprocess.run(
            [sys.executable, "-B", str(VALIDATOR), "--all", "--json"],
            cwd=VALIDATOR.parents[1], capture_output=True, timeout=120, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        report = json.loads(result.stdout)
        self.assertEqual(report["findings"], [])
        self.assertGreater(report["files_checked"], len(list(VALIDATOR.parent.glob("*.py"))))
        self.assertFalse((VALIDATOR.parent / "python-shape-baseline.json").exists())

    def test_checker_obeys_its_own_limits(self) -> None:
        result = self.run_check(VALIDATOR)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_structured_result_identifies_checked_files_and_rule(self) -> None:
        good = self.write(fixture("def run(): return 1\n"), "good.py")
        bad = self.write(fixture("value = 1\n", 501), "bad.py")
        result = self.run_check("--json", good, bad, good)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout), {
            "schema_version": 1, "files_checked": 2,
            "findings": [{
                "path": str(bad), "line": 1, "rule": "file-size",
                "message": "501 lines (max 500)",
            }],
        })
