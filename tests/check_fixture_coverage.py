"""Check coverage collection through the actual fixture launcher."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import coverage
from coverage_fixture import ROOT, fixture_installer, fixture_python_no_bytecode, fixture_python_shim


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
        self.repo = root / "fixture"
        self.copy_sources(original)
        self.data = root / "coverage" / "data"
        self.data.parent.mkdir()

    def copy_sources(self, original):
        source = original / RELATIVE_SCRIPT
        source.parent.mkdir(parents=True)
        source.write_text(PROGRAM)
        self.script = self.repo / RELATIVE_SCRIPT
        self.script.parent.mkdir(parents=True)
        shutil.copyfile(source, self.script)
        unused = source.with_name("unused.py")
        unused.write_text("value = 42\n")
        shutil.copyfile(unused, self.script.with_name(unused.name))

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

    def direct_command(self):
        with patch.dict(os.environ, DOTS_FIXTURE_COVERAGE_FILE=str(self.data)):
            with patch("coverage_fixture.__file__", str(self.launcher)):
                return fixture_python_no_bytecode(self.repo)

    def test_direct_script_keeps_flags_arguments_and_coverage(self):
        source = (
            "import sys\n"
            "assert sys.flags.dont_write_bytecode and not sys.flags.isolated and not sys.flags.no_site\n"
            "print(sys.argv[1:])\n"
            "raise SystemExit(17)\n"
        )
        self.script.write_text(source)
        (self.launcher.parents[1] / RELATIVE_SCRIPT).write_text(source)
        result = self.run_command(self.direct_command(), str(self.script), "two words", "--check")
        self.assertEqual((result.returncode, result.stderr), (17, ""))
        self.assertEqual(result.stdout, "['two words', '--check']\n")
        self.assertEqual(self.measured_lines(), set(range(1, 5)))

    def test_direct_modified_script_runs_natively_without_credit(self):
        self.script.write_text("import sys\nassert sys.flags.dont_write_bytecode\nraise SystemExit(19)\n")
        result = self.run_command(self.direct_command(), str(self.script))
        self.assertEqual(result.returncode, 19, result.stderr)
        self.assertFalse(list(self.data.parent.iterdir()))

    def test_direct_without_coverage_uses_native_command(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(fixture_python_no_bytecode(self.repo), [sys.executable, "-B"])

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

    def test_shim_dispatches_only_supported_command_forms(self):
        shim = self.repo / "python"
        dispatcher = [sys.executable, "-c", "raise SystemExit(23)"]
        with patch("coverage_fixture.fixture_python", return_value=dispatcher):
            shim.write_text(fixture_python_shim(self.repo))
        native = self.run_command(["/bin/sh", str(shim)], "-I", "-S", "-c", "raise SystemExit(17)")
        measured = self.run_command(["/bin/sh", str(shim)], "-I", "-S", str(self.script))
        self.assertEqual(native.returncode, 17, native.stderr)
        self.assertEqual(measured.returncode, 23, measured.stderr)

    def installer(self):
        wrapper = self.repo / "scripts/install-codex.py"
        wrapper.parent.mkdir()
        shutil.copyfile(ROOT / "scripts/install-codex.py", wrapper)
        for path in (ROOT / "codex/scripts").glob("*.py"):
            # The installer rejects group-writable siblings even under umask 002.
            copied = shutil.copyfile(path, self.script.parent / path.name)
            copied.chmod(0o600)
        return wrapper

    def test_installer_copies_are_private_under_group_writable_umask(self):
        previous = os.umask(0o002)
        try:
            self.installer()
        finally:
            os.umask(previous)
        sibling = self.script.parent / "installation_commands.py"
        self.assertEqual(sibling.stat().st_mode & 0o777, 0o600)

    def installer_lines(self, wrapper, *arguments):
        args = ["-B", str(wrapper), *arguments]
        regular = self.run_command([sys.executable], *args)
        with patch.dict(os.environ, DOTS_FIXTURE_COVERAGE_FILE=str(self.data)):
            measured = self.run_command(fixture_installer(self.repo), *arguments)
        self.assertEqual(measured.returncode, regular.returncode)
        self.assertEqual(measured.stdout, regular.stdout)
        self.assertEqual(measured.stderr, regular.stderr)
        return measured, self.combine_installer_data()

    def combine_installer_data(self):
        config = str(ROOT / ".coveragerc")
        shard = coverage.Coverage(data_file=str(self.data), config_file=config)
        shard.combine(strict=True)
        shard.save()
        report = coverage.Coverage(data_file=str(self.data.parent / "report"), config_file=config)
        report.combine([str(self.data)], strict=True, keep=True)
        data = report.get_data()
        wrapper = "scripts/install-codex.py"
        source = (ROOT / wrapper).read_text().splitlines()
        lines = set(data.lines(wrapper) or ())
        self.assertTrue(lines and max(lines) <= len(source))
        self.assertTrue(any(source[i - 1].startswith("os.execv(") for i in lines))
        return data

    def test_installer_exec_records_both_files_and_only_executed_branches(self):
        wrapper = self.installer()
        result, data = self.installer_lines(wrapper, "prepare", "--state-dir", str(self.repo / "state"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("source revision", result.stdout)
        self.assertTrue(data.lines("scripts/install-codex.py"))
        child = "codex/scripts/install-codex.py"
        self.assert_executed(data, child, "result = dispatch(args)", True)
        commands = "codex/scripts/installation_commands.py"
        self.assert_executed(data, commands, "Preparation needs explicit", True)
        self.assert_executed(data, commands, "return api.assemble(args)", False)

    def assert_executed(self, data, target, fragment, expected):
        source = (ROOT / target).read_text().splitlines()
        matches = [n for n, line in enumerate(source, 1) if fragment in line]
        self.assertEqual(len(matches), 1, (target, fragment))
        self.assertEqual(matches[0] in (data.lines(target) or ()), expected, fragment)

    def test_modified_installer_child_executes_without_credit(self):
        wrapper = self.installer()
        target = "codex/scripts/install-codex.py"
        (self.repo / target).write_text("raise SystemExit(23)\n")
        result, data = self.installer_lines(wrapper)
        self.assertEqual(result.returncode, 23)
        self.assertTrue(data.lines("scripts/install-codex.py"))
        self.assertNotIn(target, data.measured_files())

    def test_installer_keeps_native_flags_arguments_and_modified_wrapper_unmeasured(self):
        wrapper = self.installer()
        wrapper.write_text(
            "import sys\n"
            "print(sys.flags.dont_write_bytecode, sys.flags.isolated, sys.argv[1:])\n"
        )
        with patch.dict(os.environ, {}, clear=True):
            native = fixture_installer(self.repo)
        self.assertEqual(native, [sys.executable, "-B", str(wrapper)])
        with patch.dict(os.environ, DOTS_FIXTURE_COVERAGE_FILE=str(self.data)):
            result = self.run_command(fixture_installer(self.repo), "two words", "--check")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(result.stdout, "1 0 ['two words', '--check']\n")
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
