"""Measure unchanged Python copies launched by disposable test fixtures."""

import functools
import importlib.util
import os
import runpy
import shlex
import stat
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIRS = ("scripts", "codex/scripts")
PYTHON_FLAGS = {"-B", "-E", "-I", "-O", "-OO", "-P", "-s", "-S", "-u"}
BOOTSTRAP_FLAGS = ["-I", "-S", "-B"]
SHIM_TEMPLATE = """#!/bin/sh
for argument do
    case "$argument" in
        {flags}) ;;
        -m|/*.py) exec {launcher} "$@" ;;
        *) break ;;
    esac
done
exec {native} "$@"
"""


def fixture_python(repo: Path) -> list[str]:
    """Return the normal interpreter or the opt-in fixture launcher."""
    return launcher(repo, "dispatch", BOOTSTRAP_FLAGS)


def fixture_python_no_bytecode(repo: Path) -> list[str]:
    """Start fixed -B commands with their final flags, without a bootstrap exec."""
    return launcher(repo, "direct", ["-B"])


def fixture_installer(repo: Path) -> list[str]:
    """Start once with the installer's actual flags, including after exec."""
    return [*launcher(repo, "installer", ["-B"]), str(repo / "scripts/install-codex.py")]


def launcher(repo: Path, mode: str, flags: list[str]) -> list[str]:
    data = os.environ.get("DOTS_FIXTURE_COVERAGE_FILE")
    if data is None:
        return [sys.executable] if mode == "dispatch" else [sys.executable, *flags]
    spec = importlib.util.find_spec("coverage")
    if spec is None or not spec.origin or not Path(data).is_absolute():
        raise RuntimeError("Fixture coverage needs the pinned package and an absolute data path")
    package_dir = Path(spec.origin).resolve().parent.parent
    return [
        sys.executable, *flags, str(Path(__file__).resolve()),
        mode, str(repo.resolve()), str(package_dir), data,
    ]


def fixture_python_shim(repo: Path) -> str:
    native = shlex.quote(sys.executable)
    command = fixture_python(repo)
    if command == [sys.executable]:
        return f'#!/bin/sh\nexec {native} "$@"\n'
    return SHIM_TEMPLATE.format(
        flags="|".join(sorted(PYTHON_FLAGS)), launcher=shlex.join(command), native=native,
    )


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


def dispatch(repo: Path, package: str, data: str, args: list[str], active_flags: list[str]) -> None:
    index = script_index(args)
    unittest_module = args[index:index + 2] == ["-m", "unittest"] and Path.cwd().resolve() == repo
    if unittest_module or fixture_script(repo, args, index):
        if args[:index] == active_flags:
            measure(repo, package, data, args[index:])
            return
        args = [
            *args[:index], str(Path(__file__).resolve()), "measure",
            str(repo), package, data, *args[index:],
        ]
    os.execv(sys.executable, [sys.executable, *args])


def source_identity(path: Path) -> tuple[int, ...] | None:
    try:
        info = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    return (
        info.st_dev, info.st_ino, info.st_mode, info.st_size,
        info.st_mtime_ns, info.st_ctime_ns,
    )


def source_snapshot(repo: Path, directories: list[Path]) -> dict[Path, tuple[int, ...]]:
    snapshot = {}
    for directory in directories:
        for path in directory.rglob("*.py"):
            if "tests" in path.relative_to(repo).parts:
                continue
            identity = source_identity(path)
            if identity is not None:
                snapshot[path] = identity
    return snapshot


def import_coverage(package: str):
    sys.path.insert(0, package)
    try:
        import coverage
    finally:
        sys.path.pop(0)
    return coverage


def verified_lines(measured, repo: Path, snapshot: dict[Path, tuple[int, ...]]) -> dict[str, set[int]]:
    lines = {}
    for filename in measured.measured_files():
        path = Path(filename)
        identity = snapshot.get(path)
        if identity is None or identity != source_identity(path):
            continue
        relative = path.relative_to(repo)
        if same_source(path, ROOT / relative) and identity == source_identity(path):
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


def installer_handoff(repo, package, data, flush):
    """Persist the wrapper's lines before its real exec replaces this process."""
    native = os.execv
    target = str(repo / "codex/scripts/install-codex.py")

    def handoff(executable, argv):
        if executable == sys.executable and argv[:3] == [sys.executable, "-B", target]:
            flush()
            command = [executable, "-B", str(Path(__file__).resolve()), "installer"]
            native(executable, [*command, str(repo), package, data, *argv[2:]])
        native(executable, argv)

    return handoff


def run_installer(repo, package, data, args):
    if not fixture_script(repo, args, 0):
        os.execv(sys.executable, [sys.executable, "-B", *args])
    measure(repo, package, data, args)


def execute_measured(repo, package, data, args, flush):
    native = os.execv
    try:
        if Path(args[0]).resolve() == repo / "scripts/install-codex.py":
            os.execv = installer_handoff(repo, package, data, flush)
        execute_script(args)
    finally:
        os.execv = native
        flush()


def measure(repo: Path, package: str, data: str, args: list[str]) -> None:
    coverage = import_coverage(package)
    directories = [repo / name for name in SOURCE_DIRS]
    snapshot = source_snapshot(repo, directories)
    include = [f"{directory}/**" for directory in directories]
    collector = coverage.Coverage(config_file=False, data_file=None, include=include)

    @functools.cache
    def flush():
        collector.stop()
        write_data(coverage, data, verified_lines(collector.get_data(), repo, snapshot))

    collector.start()
    execute_measured(repo, package, data, args, flush)



def write_data(coverage, data: str, lines: dict[str, set[int]]) -> None:
    if lines:
        result = coverage.CoverageData(basename=data, suffix=True)
        result.add_lines(lines)
        result.write()


if __name__ == "__main__":
    mode, repository, coverage_package, data_file, *arguments = sys.argv[1:]
    if mode == "dispatch":
        dispatch(Path(repository), coverage_package, data_file, arguments, BOOTSTRAP_FLAGS)
    elif mode == "direct":
        dispatch(Path(repository), coverage_package, data_file, ["-B", *arguments], ["-B"])
    elif mode == "installer":
        run_installer(Path(repository), coverage_package, data_file, arguments)
    elif mode == "measure":
        measure(Path(repository), coverage_package, data_file, arguments)
    else:
        raise SystemExit("Unknown fixture coverage mode")
