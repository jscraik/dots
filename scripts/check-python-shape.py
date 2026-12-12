"""Check implementation size, nesting and Ruff complexity."""

import argparse
import ast
from collections.abc import Iterator
import json
import os
from pathlib import Path
import subprocess
import sys
import tokenize

MAX_FILE_LINES = 500
MAX_FUNCTION_LINES = 15
MAX_BLOCK_DEPTH = 3
IMPLEMENTATION_ROOTS = ("scripts/", "codex/scripts/", "codex/hooks/")
TEST_ROOTS = ("scripts/tests/", "codex/scripts/tests/", "codex/hooks/tests/")
COMPLEXITY_ARGS = (
    "check",
    "--isolated",
    "--no-cache",
    "--ignore-noqa",
    "--select",
    "C901",
    "--config",
    "lint.mccabe.max-complexity=10",
    "--output-format",
    "json",
    "--",
)
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
SCOPES = (*FUNCTIONS, ast.ClassDef)
BLOCKS = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.With,
    ast.AsyncWith,
    ast.Try,
    ast.TryStar,
    ast.Match,
)


def is_elif(parent: ast.AST, child: ast.AST) -> bool:
    # An elif shares its parent's indentation even though the AST nests it.
    return (
        isinstance(parent, ast.If)
        and isinstance(child, ast.If)
        and child in parent.orelse
        and child.col_offset == parent.col_offset
    )


def block_depth(node: ast.AST, depth: int = 0, *, elif_branch: bool = False) -> int:
    if isinstance(node, SCOPES):
        return depth
    current = depth + int(isinstance(node, BLOCKS) and not elif_branch)
    children = (
        block_depth(child, current, elif_branch=is_elif(node, child))
        for child in ast.iter_child_nodes(node)
    )
    return max(current, max(children, default=0))


def function_findings(tree: ast.Module) -> Iterator[str]:
    for node in ast.walk(tree):
        if not isinstance(node, FUNCTIONS):
            continue
        length = (node.end_lineno or node.lineno) - node.lineno + 1
        body = (node.body,) if isinstance(node, ast.Lambda) else node.body
        name = "<lambda>" if isinstance(node, ast.Lambda) else node.name
        depth = max(block_depth(stmt) for stmt in body)
        if length > MAX_FUNCTION_LINES:
            yield f"{node.lineno}: function-size: {name} has {length} lines (max {MAX_FUNCTION_LINES})"
        if depth > MAX_BLOCK_DEPTH:
            yield f"{node.lineno}: function-depth: {name} has depth {depth} (max {MAX_BLOCK_DEPTH})"


def file_findings(text: str, tree: ast.Module) -> Iterator[str]:
    length = text.count("\n") + int(bool(text) and not text.endswith("\n"))
    if length > MAX_FILE_LINES:
        yield f"1: file-size: {length} lines (max {MAX_FILE_LINES})"
    yield from function_findings(tree)


def check_file(path: Path) -> list[str]:
    if path.is_symlink() or not path.is_file() or path.suffix != ".py":
        return ["1: input: expected a regular Python source file"]
    try:
        with tokenize.open(path) as stream:
            text = stream.read()
        return list(file_findings(text, ast.parse(text)))
    except (OSError, UnicodeError, SyntaxError, RecursionError):
        # Report the failing path without echoing source that may contain private data.
        return ["1: input: could not read or parse Python source"]


def files_from_stdin() -> list[Path]:
    # NUL separation preserves spaces and newlines in repository file names.
    return [
        Path(part.decode(sys.getfilesystemencoding(), "surrogateescape"))
        for part in sys.stdin.buffer.read().split(b"\0")
        if part
    ]


def git_output(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], timeout=30)


def implementation_files() -> list[Path]:
    if git_output("rev-parse", "--show-prefix").strip():
        raise ValueError("run the full Python check from the repository root")
    listing = git_output("ls-files", "--cached", "--others", "--exclude-standard", "-z")
    names = map(os.fsdecode, listing.split(b"\0"))
    return sorted(
        {
            Path(name)
            for name in names
            if name.endswith(".py")
            and name.startswith(IMPLEMENTATION_ROOTS)
            and not name.startswith(TEST_ROOTS)
        }
    )


def safe_checkout_file(path: Path) -> bool:
    return (
        path.is_file()
        and not path.is_symlink()
        and not any(parent.is_symlink() for parent in path.parents)
    )


def complexity_diagnostics(paths: list[Path], ruff: str) -> list[dict]:
    if not paths:
        return []
    result = subprocess.run(
        [ruff, *COMPLEXITY_ARGS, *paths], capture_output=True, timeout=120
    )
    if result.returncode not in (0, 1):
        raise ValueError("Ruff complexity check could not run")
    diagnostics = json.loads(result.stdout)
    failed = result.returncode == 1
    if not isinstance(diagnostics, list) or bool(diagnostics) != failed:
        raise ValueError("Ruff result disagrees with its exit status")
    return diagnostics


def complexity_record(item: dict) -> dict[str, str | int]:
    path = Path(item["filename"]).absolute()
    if path.is_relative_to(Path.cwd()):
        path = path.relative_to(Path.cwd())
    return {
        "path": str(path),
        "line": item["location"]["row"],
        "rule": item["code"],
        "message": item["message"],
    }


def all_records(paths: list[Path], ruff: str) -> Iterator[dict[str, str | int]]:
    safe = [path for path in paths if safe_checkout_file(path)]
    for path in sorted(set(paths) - set(safe)):
        yield {
            "path": str(path),
            "line": 1,
            "rule": "input",
            "message": "expected physical source file",
        }
    yield from records(safe)
    yield from map(complexity_record, complexity_diagnostics(safe, ruff))


def selected_paths(
    options: argparse.Namespace, parser: argparse.ArgumentParser
) -> list[Path]:
    modes = (options.all, options.stdin0, bool(options.files))
    if sum(modes) != 1:
        parser.error("choose --all, explicit paths, or --stdin0")
    if options.all:
        files = implementation_files()
    else:
        files = files_from_stdin() if options.stdin0 else options.files
    if not files:
        parser.error("no Python implementation files selected")
    return list(dict.fromkeys(files))


def argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stdin0", action="store_true", help="read NUL-separated paths"
    )
    parser.add_argument("--json", action="store_true", help="print JSON findings")
    parser.add_argument(
        "--all", action="store_true", help="check every implementation file"
    )
    parser.add_argument(
        "--ruff", default="ruff", help="Ruff executable for all input modes"
    )
    parser.add_argument("files", type=Path, nargs="*")
    return parser


def records(paths: list[Path]) -> Iterator[dict[str, str | int]]:
    for path in paths:
        for finding in check_file(path):
            line, rule, message = finding.split(": ", 2)
            yield {
                "path": str(path),
                "line": int(line),
                "rule": rule,
                "message": message,
            }


def print_findings(findings: list[dict[str, str | int]]) -> None:
    for finding in findings:
        path = str(finding["path"]).replace("\r", "\\r").replace("\n", "\\n")
        print(f"{path}:{finding['line']}: {finding['rule']}: {finding['message']}")


def report(
    paths: list[Path], findings: list[dict[str, str | int]], json_output: bool
) -> int:
    if json_output:
        print(
            json.dumps(
                {"schema_version": 1, "files_checked": len(paths), "findings": findings}
            )
        )
    else:
        print_findings(findings)
    return int(bool(findings))


def main() -> int:
    parser = argument_parser()
    options = parser.parse_args()
    try:
        paths = selected_paths(options, parser)
        findings = list(all_records(paths, options.ruff))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
        print(f"Python source check could not complete: {error}", file=sys.stderr)
        return 2
    return report(paths, findings, options.json)


if __name__ == "__main__":
    raise SystemExit(main())
