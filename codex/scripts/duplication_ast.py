"""Index module functions and normalize local bindings for structural comparison."""

from __future__ import annotations

import ast
import copy
import hashlib
from collections import Counter, defaultdict

SCOPED_NODES = (
    ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Global, ast.Nonlocal,
    ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
)


class LocalNames(ast.NodeTransformer):
    """Rename only bound locals; retain globals, attributes and constants."""

    def __init__(self, names: dict[str, str], parameters: dict[str, str]) -> None:
        self.names = names
        self.parameters = parameters

    def visit_Call(self, node: ast.Call) -> ast.AST:
        if (
            isinstance(node.func, ast.Name)
            and self.names.get(node.func.id) == "$recursive:self"
        ):
            for keyword in node.keywords:
                if keyword.arg is not None:
                    keyword.arg = self.parameters.get(keyword.arg, keyword.arg)
        return self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> ast.AST:
        node.id = self.names.get(node.id, node.id)
        return node

    def visit_arg(self, node: ast.arg) -> ast.AST:
        node.arg = self.names.get(node.arg, node.arg)
        return node

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> ast.AST:
        if node.name is not None:
            node.name = self.names.get(node.name, node.name)
        return self.generic_visit(node)


def _nested_scope(tree: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(
        isinstance(child, SCOPED_NODES)
        for statement in tree.body
        for child in ast.walk(statement)
    )


def _remove_docstring(tree: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
    if (
        tree.body
        and isinstance(tree.body[0], ast.Expr)
        and isinstance(tree.body[0].value, ast.Constant)
        and isinstance(tree.body[0].value.value, str)
    ):
        tree.body.pop(0)


def _large_enough(tree: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return (
        sum(1 for child in ast.walk(tree) if isinstance(child, ast.stmt)) >= 5
        and sum(1 for _ in ast.walk(tree)) >= 40
    )


def _arguments(tree: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.arg]:
    arguments = [*tree.args.posonlyargs, *tree.args.args, *tree.args.kwonlyargs]
    if tree.args.vararg:
        arguments.append(tree.args.vararg)
    if tree.args.kwarg:
        arguments.append(tree.args.kwarg)
    return arguments


def _assigned_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.arg):
        return node.arg
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
        return node.id
    if isinstance(node, ast.ExceptHandler):
        return node.name
    return None


def _local_bindings(tree, arguments: list[ast.arg]) -> dict[str, str]:
    names: dict[str, str] = {}
    nodes = [*arguments, *(item for statement in tree.body for item in ast.walk(statement))]
    for node in nodes:
        name = _assigned_name(node)
        if name is not None and name not in names:
            names[name] = f"$local:{len(names)}"
    names.setdefault(tree.name, "$recursive:self")
    return names


def _normalize(tree: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
    arguments = _arguments(tree)
    names = _local_bindings(tree, arguments)
    parameters = {arg.arg: names[arg.arg] for arg in [*tree.args.args, *tree.args.kwonlyargs]}
    normalizer = LocalNames(names, parameters)
    tree.name = "function"
    for argument in arguments:
        argument.arg = names[argument.arg]
    for statement in tree.body:
        normalizer.visit(statement)


def fingerprint(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """Compare conservative whole-function structure."""
    tree = copy.deepcopy(node)
    if _nested_scope(tree):
        return None
    _remove_docstring(tree)
    if not _large_enough(tree):
        return None
    _normalize(tree)
    return hashlib.sha256(ast.dump(tree, include_attributes=False).encode()).hexdigest()


def module_functions(node: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Find global function bindings, including module control-flow blocks."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return [node]
    if isinstance(node, (ast.ClassDef, ast.Lambda)):
        return []
    return [
        function
        for child in ast.iter_child_nodes(node)
        for function in module_functions(child)
    ]


def _source_functions(path: str, text: str, diagnostics: list[str]):
    try:
        return module_functions(ast.parse(text, filename=path))
    except SyntaxError as error:
        diagnostics.append(f"{path}:{error.lineno}: syntax unavailable; no duplication proof")
        return None


def inventory(files: dict[str, str], location):
    groups = defaultdict(list)
    definitions: dict[str, Counter[str]] = {}
    diagnostics: list[str] = []
    for path, text in sorted(files.items()):
        functions = _source_functions(path, text, diagnostics)
        if functions is None:
            continue
        definitions[path] = Counter(node.name for node in functions)
        for node in functions:
            if key := fingerprint(node):
                groups[key].append(location(path=path, symbol=node.name, line=node.lineno))
    return dict(groups), definitions, diagnostics
