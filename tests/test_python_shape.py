"""Exercise the Python source-shape validator through its CLI."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


VALIDATOR = Path(__file__).resolve().parents[1] / "scripts/check-python-shape.py"


def fixture(code: str, lines: int = 150) -> str:
    return code + "# Fixture file-size boundary\n" * (lines - code.count("\n"))


class PythonShapeTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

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
        for length, result in ((149, b"149 lines"), (150, b""), (500, b""), (501, b"501 lines")):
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

    def test_narrow_small_file_exception(self) -> None:
        self.assert_outcome('"""Package marker."""\n', b"", "__init__.py")
        self.assert_outcome('from .domain import Item\n__all__ = ["Item"]\n', b"")
        self.assert_outcome("from .domain import Item as Item\n", b"")
        self.assert_outcome("from .domain import Item\n", b"min 150")
        self.assert_outcome("from .domain import Item as Item\nregister(Item)\n", b"min 150")
        self.assert_outcome('from .domain import Item\n__all__ = ["Missing"]\n', b"min 150")
        self.assert_outcome('from .domain import *\n__all__ = ["Item"]\n', b"min 150")
        self.assert_outcome('from .domain import Item\nregister(Item)\n__all__ = ["Item"]\n', b"min 150")
        self.assert_outcome("run = object()\n", b"min 150", "__init__.py")

    def test_annotated_exports_require_inert_literals_and_resolved_names(self) -> None:
        imports = "from .domain import Item\n"
        self.assert_outcome(imports + '__all__: list[str] = ["Item"]\n', b"")
        self.assert_outcome(imports + '__all__: list[str] = ["Missing"]\n', b"min 150")
        self.assert_outcome(imports + '__all__: list[str] = [str(Item)]\n', b"min 150")
        self.assert_outcome(imports + '__all__: register() = ["Item"]\n', b"min 150")

    def test_annotated_exports_reject_dynamic_or_shadowed_type_names(self) -> None:
        imports = "from .domain import Item\n"
        self.assert_outcome(imports + '__all__: tuple[str, ...] = ("Item",)\n', b"")
        self.assert_outcome(imports + '__all__: "list[str]" = ["Item"]\n', b"")
        self.assert_outcome(imports + '__all__: Item[str] = ["Item"]\n', b"min 150")
        self.assert_outcome(imports + '__all__: Item.dynamic = ["Item"]\n', b"min 150")
        self.assert_outcome(imports + 'from .types import Alias as list\n__all__: list[str] = ["Item"]\n', b"min 150")
        self.assert_outcome(imports + 'from .types import *\n__all__: list[str] = ["Item"]\n', b"min 150")

    def test_invalid_source_and_empty_selection_fail(self) -> None:
        self.assert_outcome("def \n", b"could not read or parse")
        result = self.run_check("--stdin0", stdin=b"")
        self.assertEqual(result.returncode, 2)

    def test_nul_paths_include_spaces(self) -> None:
        valid = self.write(fixture("def run(): return 1\n"), "with spaces.py")
        invalid = self.write("data = None\n")
        paths = bytes(valid) + b"\0" + bytes(invalid) + b"\0"
        result = self.run_check("--stdin0", stdin=paths)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn(bytes(valid), result.stdout)
        self.assertIn(bytes(invalid), result.stdout)

    def test_project_baseline_rejects_new_and_retired_findings(self):
        scripts = self.root / "scripts"
        scripts.mkdir()
        baseline = scripts / "python-shape-baseline.json"
        baseline.write_text(json.dumps({"old.py": ["1 lines (min 150)"]}))
        old = self.write("value = 1", "scripts/old.py")

        def check(code):
            result = subprocess.run([sys.executable, "-B", str(VALIDATOR), "--project"],
                                    cwd=self.root, capture_output=True, timeout=15, check=False)
            self.assertEqual(result.returncode, code, result.stderr + result.stdout)
            return result.stdout

        check(0)
        new = self.write("value = 2", "scripts/new.py")
        self.assertIn(b"new.py", check(1))
        new.write_text(fixture("value = 2\n"))
        old.write_text(fixture("value = 1\n"))
        self.assertIn(b"stale-baseline", check(1))
        baseline.write_text("{}")
        check(0)
        baseline.write_text("invalid")
        check(2)

    def test_dots_project_inventory(self):
        result = subprocess.run([sys.executable, "-B", str(VALIDATOR), "--project", "--json"],
                                cwd=VALIDATOR.parents[1], capture_output=True, timeout=15, check=False)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(json.loads(result.stdout)["files_checked"], len(list(VALIDATOR.parent.glob("*.py"))))

    def test_checker_obeys_its_own_limits(self) -> None:
        result = self.run_check(VALIDATOR)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_structured_result_identifies_checked_files_and_rule(self) -> None:
        good = self.write(fixture("def run(): return 1\n"), "good.py")
        bad = self.write("value = 1\n", "bad.py")
        result = self.run_check("--json", good, bad, good)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout), {
            "schema_version": 1, "files_checked": 2,
            "findings": [{
                "path": str(bad), "line": 1, "rule": "file-size",
                "message": "1 lines (min 150)",
            }],
        })
