"""Check coverage collection through the actual fixture launcher."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import coverage


MODULE = Path(__file__).with_name("coverage_fixture.py")
RELATIVE_SCRIPT = Path("codex/scripts/example.py")
PROGRAM = """\
import sys
assert sys.flags.isolated and sys.flags.no_site
assert sys.argv[1:] == ['marker']
assert not any('site-packages' in value for value in sys.path)
print('isolated')
raise SystemExit(17)
"""


class FixtureCoverageCheck(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        original = root / "original"
        self.launcher = original / "tests/coverage_fixture.py"
        self.launcher.parent.mkdir(parents=True)
        shutil.copyfile(MODULE, self.launcher)
        source = original / RELATIVE_SCRIPT
        source.parent.mkdir(parents=True)
        source.write_text(PROGRAM)
        self.repo = root / "fixture"
        self.script = self.repo / RELATIVE_SCRIPT
        self.script.parent.mkdir(parents=True)
        shutil.copyfile(source, self.script)
        self.data = root / "coverage" / "data"
        self.data.parent.mkdir()

    def run_command(self, prefix: list[str], *args: str):
        return subprocess.run(
            [*prefix, *args],
            cwd=self.repo, env={"PATH": os.defpath}, capture_output=True,
            text=True, timeout=10, check=False,
        )

    def measured(self, *args: str):
        package = Path(coverage.__file__).resolve().parent.parent
        return self.run_command([
            sys.executable, "-I", "-S", "-B", str(self.launcher),
            "dispatch", str(self.repo), str(package), str(self.data),
        ], *args)

    def measured_lines(self):
        (collected,) = self.data.parent.glob("data.*")
        data = coverage.CoverageData(basename=str(collected))
        data.read()
        self.assertEqual(data.measured_files(), {RELATIVE_SCRIPT.as_posix()})
        return set(data.lines(RELATIVE_SCRIPT.as_posix()))

    def test_records_executed_isolated_source_without_changing_exit_status(self):
        args = ["-I", "-S", "-B", str(self.script), "marker"]
        original = self.run_command([sys.executable], *args)
        measured = self.measured(*args)
        self.assertEqual((original.returncode, original.stdout, original.stderr), (17, "isolated\n", ""))
        self.assertEqual((measured.returncode, measured.stdout, measured.stderr), (17, "isolated\n", ""))
        self.assertEqual(self.measured_lines(), set(range(1, 7)))

    def test_modified_fixture_retains_native_execution_and_earns_no_credit(self):
        self.script.write_text(PROGRAM.replace("isolated')", "changed')"))
        result = self.measured("-I", "-S", "-B", str(self.script), "marker")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (17, "changed\n", ""))
        self.assertFalse(list(self.data.parent.iterdir()))

    def test_nested_unittest_records_the_exact_fixture_source(self):
        test = self.repo / "test_example.py"
        test.write_text(
            "import runpy, sys, unittest\n"
            "class Check(unittest.TestCase):\n"
            "    def test_exit(self):\n"
            "        sys.argv[1:] = ['marker']\n"
            "        with self.assertRaises(SystemExit) as result:\n"
            f"            runpy.run_path({str(self.script)!r})\n"
            "        self.assertEqual(result.exception.code, 17)\n"
        )
        result = self.measured("-I", "-S", "-B", "-m", "unittest", "discover", "-s", ".")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.measured_lines(), set(range(1, 7)))


if __name__ == "__main__":
    unittest.main()
