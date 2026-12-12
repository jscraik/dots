"""Measure unchanged Python copies launched by disposable test fixtures."""

import importlib.util
import os
import runpy
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIRS = ("scripts", "codex/scripts")
PYTHON_FLAGS = {"-B", "-E", "-I", "-O", "-OO", "-P", "-s", "-S", "-u"}


def fixture_python(repo: Path) -> list[str]:
    """Return the normal interpreter or the opt-in fixture launcher."""
    data = os.environ.get("DOTS_FIXTURE_COVERAGE_FILE")
    if data is None:
        return [sys.executable]
    spec = importlib.util.find_spec("coverage")
    if spec is None or not spec.origin or not Path(data).is_absolute():
        raise RuntimeError("Fixture coverage needs the pinned package and an absolute data path")
    package_dir = Path(spec.origin).resolve().parent.parent
    return [
        sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve()),
        "dispatch", str(repo.resolve()), str(package_dir), data,
    ]


def script_index(args: list[str]) -> int:
    for index, value in enumerate(args):
        if value not in PYTHON_FLAGS:
            return index
    return len(args)


def same_source(path: Path, canonical: Path) -> bool:
    try:
        return (
            not path.is_symlink()
            and path.is_file()
            and canonical.is_file()
            and path.read_bytes() == canonical.read_bytes()
        )
    except OSError:
        return False


def fixture_script(repo: Path, args: list[str], index: int) -> bool:
    if index == len(args) or args[index].startswith("-"):
        return False
    requested = Path(args[index])
    if not requested.is_absolute():
        return False
    path = requested.resolve()
    if path.suffix != ".py" or not any(
        path.is_relative_to(repo / directory) for directory in SOURCE_DIRS
    ):
        return False
    relative = path.relative_to(repo)
    return "tests" not in relative.parts and same_source(path, ROOT / relative)


def dispatch(repo: Path, package: str, data: str, args: list[str]) -> None:
    index = script_index(args)
    unittest_module = args[index:index + 2] == ["-m", "unittest"] and Path.cwd().resolve() == repo
    if unittest_module or fixture_script(repo, args, index):
        args = [
            *args[:index], str(Path(__file__).resolve()), "measure",
            str(repo), package, data, *args[index:],
        ]
    os.execv(sys.executable, [sys.executable, *args])


def matching_sources(repo: Path) -> dict[Path, Path]:
    matches = {}
    for directory in SOURCE_DIRS:
        for canonical in (ROOT / directory).rglob("*.py"):
            relative = canonical.relative_to(ROOT)
            path = repo / relative
            if "tests" not in relative.parts and same_source(path, canonical):
                matches[path] = relative
    return matches


def import_coverage(package: str):
    sys.path.insert(0, package)
    try:
        import coverage
    finally:
        sys.path.pop(0)
    return coverage


def verified_lines(measured, matches: dict[Path, Path]) -> dict[str, set[int]]:
    lines = {}
    for filename in measured.measured_files():
        path = Path(filename)
        relative = matches.get(path)
        if relative is not None and same_source(path, ROOT / relative):
            lines[relative.as_posix()] = set(measured.lines(filename) or ())
    return lines


def execute_script(args: list[str]) -> None:
    if args[:2] == ["-m", "unittest"]:
        if not sys.flags.safe_path:
            sys.path[0] = str(Path.cwd())
        sys.argv = args[1:]
        runpy.run_module("unittest", run_name="__main__", alter_sys=True)
        return
    if not sys.flags.safe_path:
        sys.path[0] = str(Path(args[0]).resolve().parent)
    sys.argv = args
    runpy.run_path(args[0], run_name="__main__")


def measure(repo: Path, package: str, data: str, args: list[str]) -> None:
    coverage = import_coverage(package)
    matches = matching_sources(repo)
    directories = [str(repo / name) for name in SOURCE_DIRS if (repo / name).is_dir()]
    collector = coverage.Coverage(config_file=False, data_file=None, source=directories)
    collector.start()
    try:
        execute_script(args)
    finally:
        collector.stop()
        result = coverage.CoverageData(basename=data, suffix=True)
        result.add_lines(verified_lines(collector.get_data(), matches))
        result.write()


if __name__ == "__main__":
    mode, repository, coverage_package, data_file, *arguments = sys.argv[1:]
    if mode == "dispatch":
        dispatch(Path(repository), coverage_package, data_file, arguments)
    elif mode == "measure":
        measure(Path(repository), coverage_package, data_file, arguments)
    else:
        raise SystemExit("Unknown fixture coverage mode")
