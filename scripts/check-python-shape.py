"""Check size and block nesting for explicitly selected Python source files."""

import argparse
import ast
from collections.abc import Iterator
import json
from pathlib import Path
import sys
import tokenize

MIN_FILE_LINES = 150
MAX_FILE_LINES = 500
MAX_FUNCTION_LINES = 15
MAX_BLOCK_DEPTH = 3
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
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
        depth = max(block_depth(stmt) for stmt in node.body)
        if length > MAX_FUNCTION_LINES:
            yield f"{node.lineno}: function-size: {node.name} has {length} lines (max {MAX_FUNCTION_LINES})"
        if depth > MAX_BLOCK_DEPTH:
            yield f"{node.lineno}: function-depth: {node.name} has depth {depth} (max {MAX_BLOCK_DEPTH})"


def is_inert_export_annotation(annotation: ast.expr, imported: set[str]) -> bool:
    # Attribute access and subscripting imported objects can execute Python code.
    match annotation:
        case ast.Constant(value=str()):
            return True
        case ast.Subscript(value=ast.Name(id="list"), slice=ast.Name(id="str")):
            return imported.isdisjoint({"list", "str", "*"})
        case ast.Subscript(
            value=ast.Name(id="tuple"),
            slice=ast.Tuple(elts=[ast.Name(id="str"), ast.Constant(value=end)]),
        ):
            return end is Ellipsis and imported.isdisjoint({"tuple", "str", "*"})
    return False


def export_value(node: ast.stmt, imported: set[str]) -> ast.expr | None:
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target = node.targets[0]
    elif isinstance(node, ast.AnnAssign) and node.simple:
        if not is_inert_export_annotation(node.annotation, imported):
            return None
        target = node.target
    else:
        return None
    return (
        node.value if isinstance(target, ast.Name) and target.id == "__all__" else None
    )


def declared_exports(node: ast.stmt, imported: set[str]) -> set[str]:
    value = export_value(node, imported)
    if not isinstance(value, (ast.List, ast.Tuple)):
        return set()
    names = {
        item.value
        for item in value.elts
        if isinstance(item, ast.Constant)
        and isinstance(item.value, str)
        and item.value.isidentifier()
    }
    return names if len(names) == len(value.elts) else set()


def imported_names(nodes: list[ast.stmt]) -> set[str]:
    return {
        alias.asname or alias.name.partition(".")[0]
        for node in nodes
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }


def is_small_module(path: Path, tree: ast.Module) -> bool:
    body = tree.body[1:] if ast.get_docstring(tree) is not None else tree.body
    if not body:
        return path.name == "__init__.py"
    imported = imported_names(body[:-1])
    names = declared_exports(body[-1], imported)
    imports = body[:-1] if names else body
    statements = [s for s in imports if isinstance(s, (ast.Import, ast.ImportFrom))]
    if not statements or len(statements) != len(imports):
        return False
    return names <= imported if names else explicitly_exports(statements)


def explicitly_exports(statements: list[ast.Import | ast.ImportFrom]) -> bool:
    return all(
        alias.name == alias.asname and alias.name.isidentifier()
        for stmt in statements
        for alias in stmt.names
    )


def file_findings(path: Path, text: str, tree: ast.Module) -> Iterator[str]:
    length = text.count("\n") + int(bool(text) and not text.endswith("\n"))
    if length > MAX_FILE_LINES:
        yield f"1: file-size: {length} lines (max {MAX_FILE_LINES})"
    if length < MIN_FILE_LINES and not is_small_module(path, tree):
        yield f"1: file-size: {length} lines (min {MIN_FILE_LINES})"
    yield from function_findings(tree)


def check_file(path: Path) -> list[str]:
    if path.is_symlink() or not path.is_file() or path.suffix != ".py":
        return ["1: input: expected a regular Python source file"]
    try:
        with tokenize.open(path) as stream:
            text = stream.read()
        return list(file_findings(path, text, ast.parse(text)))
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


def argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stdin0",
        action="store_true",
        help="read NUL-separated Python paths from stdin",
    )
    parser.add_argument(
        "--json", action="store_true", help="print a structured validation result"
    )
    parser.add_argument("files", type=Path, nargs="*")
    return parser


def parse_options() -> tuple[list[Path], bool]:
    parser = argument_parser()
    options = parser.parse_args()
    if options.stdin0 and options.files:
        parser.error("choose explicit paths or --stdin0")
    files = files_from_stdin() if options.stdin0 else options.files
    if not files:
        parser.error("provide at least one Python file")
    return list(dict.fromkeys(files)), options.json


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


def main() -> int:
    paths, json_output = parse_options()
    findings = list(records(paths))
    if json_output:
        report = {
            "schema_version": 1,
            "files_checked": len(paths),
            "findings": findings,
        }
        print(json.dumps(report))
    else:
        print_findings(findings)
    return int(bool(findings))


if __name__ == "__main__":
    raise SystemExit(main())
