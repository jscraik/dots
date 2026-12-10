"""Check the root and selected maintained directories for required documents."""

import argparse
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import stat
import subprocess
import sys


ROOT_DOCS = (
    "AGENTS.md",
    "README.md",
    "ARCHITECTURE.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "GLOSSARY.md",
    "CODESTYLE.md",
    "LICENSE",
)
SUBDIRECTORY_DOCS = ("README.md", "AGENTS.md")


@dataclass(frozen=True)
class Finding:
    path: str
    rule: str
    message: str


def relative_directory(value: str) -> Path:
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or path == Path("."):
        raise argparse.ArgumentTypeError(
            "use a non-root directory relative to the project"
        )
    return path


def read_options() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", nargs="*", type=relative_directory)
    parser.add_argument(
        "--tracked", action="store_true", help="include tracked directories"
    )
    parser.add_argument(
        "--exclude", action="append", type=relative_directory, default=[]
    )
    parser.add_argument("--json", action="store_true", help="print a versioned result")
    options = parser.parse_args()
    if options.exclude and not options.tracked:
        parser.error("--exclude applies only to --tracked")
    return options


def git_output(*args: str) -> bytes:
    result = subprocess.run(
        ["git", *args],
        capture_output=True,
        check=True,
        timeout=15,
    )
    return result.stdout


def tracked_directories(excluded: list[Path]) -> set[Path]:
    if git_output("rev-parse", "--show-prefix").strip():
        raise ValueError("run --tracked from the Git checkout root")
    files = git_output("ls-files", "--cached", "-z").split(b"\0")
    return {
        parent
        for value in files
        if value
        for parent in Path(value.decode(errors="surrogateescape")).parents
        if parent != Path(".")
        and not any(parent.is_relative_to(skip) for skip in excluded)
    }


def select_directories(options: argparse.Namespace) -> list[Path]:
    # Explicit paths also cover new subdirectories before their files are staged.
    selected = {Path("."), *options.directories}
    if options.tracked:
        selected.update(tracked_directories(options.exclude))
    return sorted(selected)


def read_regular_file(path: Path) -> str:
    # Check the opened object as well as the path. Non-blocking open prevents
    # a substituted FIFO from stalling the check.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, encoding="utf-8") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise OSError("document changed to a non-regular file")
        return stream.read()


def check_document(root: Path, path: Path) -> Finding | None:
    absolute = root / path
    label = path.as_posix()
    try:
        if not stat.S_ISREG(absolute.lstat().st_mode):
            return Finding(label, "document-type", "expected a regular file")
        if not read_regular_file(absolute).strip():
            return Finding(label, "document-empty", "expected a non-empty document")
    except FileNotFoundError:
        return Finding(label, "document-missing", "required document is missing")
    except (OSError, UnicodeError):
        return Finding(
            label, "document-unreadable", "could not read UTF-8 documentation"
        )
    return None


def verify_directory(root: Path, directory: Path) -> Finding | None:
    absolute = root / directory
    label = directory.as_posix()
    try:
        # Requiring the exact resolved path also rejects symlinked ancestors.
        if absolute.resolve(strict=True) == absolute and absolute.is_dir():
            return None
    except (OSError, RuntimeError):
        pass
    return Finding(label, "directory", "expected a real project directory")


def check_directory(root: Path, directory: Path) -> list[Finding]:
    invalid = verify_directory(root, directory)
    if invalid:
        return [invalid]
    required = ROOT_DOCS if directory == Path(".") else SUBDIRECTORY_DOCS
    return [
        finding
        for filename in required
        if (finding := check_document(root, directory / filename)) is not None
    ]


def print_findings(
    directories: list[Path], findings: list[Finding], *, structured: bool
) -> None:
    if structured:
        report = {
            "schema_version": 1,
            "directories_checked": len(directories),
            "findings": [asdict(finding) for finding in findings],
        }
        print(json.dumps(report))
        return
    for finding in findings:
        path = finding.path.replace("\r", "\\r").replace("\n", "\\n")
        print(f"{path}: {finding.rule}: {finding.message}")


def discover(options: argparse.Namespace) -> list[Path] | None:
    try:
        return select_directories(options)
    except ValueError as error:
        print(f"project documentation check: {error}", file=sys.stderr)
    except (OSError, subprocess.SubprocessError):
        print(
            "project documentation check: could not read the Git inventory",
            file=sys.stderr,
        )
    return None


def main() -> int:
    options = read_options()
    directories = discover(options)
    if directories is None:
        return 2
    root = Path.cwd().resolve()
    findings = [
        finding
        for directory in directories
        for finding in check_directory(root, directory)
    ]
    print_findings(directories, findings, structured=options.json)
    return int(bool(findings))


if __name__ == "__main__":
    raise SystemExit(main())
