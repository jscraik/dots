"""
plan-graph-lint.py

Validate a markdown plan file that contains a YAML task graph contract:

tasks:
  - id: T1
    title: ...
    depends_on: []

The linter checks:
- a YAML block with `tasks:` exists
- each task has `id` and `depends_on`
- task IDs are unique
- dependencies reference existing IDs
- no self-dependency
- dependency graph is acyclic
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

try:
    import yaml
except ModuleNotFoundError:
    preferred = Path.home() / ".venvs" / "pyyaml" / "bin" / "python"
    already_reexec = os.environ.get("PLAN_GRAPH_PYYAML_REEXEC") == "1"
    if preferred.exists() and (not already_reexec):
        env = dict(os.environ)
        env["PLAN_GRAPH_PYYAML_REEXEC"] = "1"
        os.execve(str(preferred), [str(preferred), __file__, *sys.argv[1:]], env)
    print(
        "ERROR: PyYAML is required (install in ~/.venvs/pyyaml or current env).",
        file=sys.stderr,
    )
    raise SystemExit(1)


def _fixture_scope():
    import importlib.util
    from pathlib import Path

    directory = Path(__file__).resolve().parent
    if directory.name == "hook-governance":
        directory = directory.parent
    spec = importlib.util.spec_from_file_location(
        "dots_helper_scope", directory / "helper_fixture_scope.py"
    )
    scope = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scope)
    return scope


def _fixture_args(arguments):
    return _fixture_scope().admit_file(__file__, arguments)


def _fixture_resource(value):
    return _fixture_scope().resource(value)


def _fixture_text(text):
    from pathlib import Path

    directory = Path(__file__).resolve().parent
    if directory.name == "hook-governance":
        directory = directory.parent
    policy = directory.parent
    return (
        text.replace("@POLICY_SOURCE@", str(policy))
        .replace("@REPO@", str(policy.parent))
        .replace("@HOME@", str(Path.home()))
    )


def _fixture_open(*args, **kwargs):
    return _fixture_scope().fixture_open(*args, **kwargs)


def read_text(path: Path) -> str:
    try:
        return _fixture_resource(path).read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return _fixture_resource(path).read_text(encoding="utf-8", errors="replace")


def _fenced_blocks(markdown: str) -> Iterator[str]:
    block = None
    for line in markdown.splitlines():
        if line.strip().startswith("```"):
            if block is None:
                block = []
            else:
                yield "\n".join(block)
                block = None
        elif block is not None:
            block.append(line)


def _load_task_graph(block: str) -> dict[str, Any] | None:
    if "tasks:" not in block:
        return None
    try:
        loaded = yaml.safe_load(block)
    except yaml.YAMLError:
        return None
    return loaded if isinstance(loaded, dict) and "tasks" in loaded else None


def extract_task_graphs(markdown: str) -> list[dict[str, Any]]:
    return [
        graph
        for block in _fenced_blocks(markdown)
        if (graph := _load_task_graph(block)) is not None
    ]


def _task_id(task: dict[str, Any]) -> str:
    raw = task.get("id")
    return raw.strip() if isinstance(raw, str) else ""


def _depends(task: dict[str, Any]) -> list[str]:
    raw = task.get("depends_on")
    if raw is None:
        return []
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
    return out


# Visit order reconstructs the first cycle without using the Python call stack.
def _cycle_from(start: str, edges: dict[str, list[str]], finished: set[str]) -> list[str]:
    active = {start: 0}
    stack = [(start, iter(edges[start]))]
    while stack:
        node, neighbors = stack[-1]
        neighbor = next(neighbors, None)
        if neighbor is None:
            finished.add(stack.pop()[0])
            del active[node]
        elif neighbor in active:
            return [*list(active)[active[neighbor]:], neighbor]
        elif neighbor not in finished:
            active[neighbor] = len(active)
            stack.append((neighbor, iter(edges[neighbor])))
    return []


def detect_cycle(ids: set[str], deps: dict[str, list[str]]) -> tuple[bool, list[str]]:
    edges = {node: [neighbor for neighbor in deps.get(node, []) if neighbor in ids] for node in ids}
    finished: set[str] = set()
    for node in sorted(ids):
        if node not in finished and (cycle := _cycle_from(node, edges, finished)):
            return True, cycle
    return False, []


def _parse_task(raw: Any, index: int, errors: list[str]) -> tuple[str, list[str]] | None:
    if not isinstance(raw, dict):
        errors.append(f"tasks[{index}] must be a mapping/object.")
        return None
    task_id = _task_id(raw)
    if not task_id:
        errors.append(f"tasks[{index}] missing non-empty `id`.")
        return None
    if "depends_on" not in raw:
        errors.append(f"{task_id}: missing required `depends_on`.")
    elif not isinstance(raw["depends_on"], list):
        errors.append(f"{task_id}: `depends_on` must be a list.")
    return task_id, _depends(raw)


def _task_dependencies(tasks: list, errors: list[str]) -> dict[str, list[str]]:
    duplicates: set[str] = set()
    deps: dict[str, list[str]] = {}
    for index, raw in enumerate(tasks, start=1):
        if (task := _parse_task(raw, index, errors)) is None:
            continue
        task_id, dependencies = task
        if task_id in deps:
            duplicates.add(task_id)
        deps[task_id] = dependencies
        if task_id in dependencies:
            errors.append(f"{task_id}: self-dependency is not allowed.")
    if duplicates:
        errors.append(f"duplicate task id(s): {', '.join(sorted(duplicates))}.")
    return deps


def _unknown_dependency_errors(deps: dict[str, list[str]]) -> list[str]:
    errors = []
    for task_id, dependencies in deps.items():
        unknown = sorted(dependency for dependency in dependencies if dependency not in deps)
        if unknown:
            errors.append(f"{task_id}: unknown dependency id(s): {', '.join(unknown)}.")
    return errors


def validate_graph(graph: dict[str, Any]) -> list[str]:
    tasks = graph.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        return ["`tasks` must be a non-empty list."]
    errors: list[str] = []
    deps = _task_dependencies(tasks, errors)
    errors.extend(_unknown_dependency_errors(deps))
    has_cycle, cycle = detect_cycle(set(deps), deps)
    if has_cycle:
        errors.append(f"dependency cycle detected: {' -> '.join(cycle)}.")
    return errors


def _graph_failures(graphs: list[dict[str, Any]]) -> list[str]:
    failures = []
    for index, graph in enumerate(graphs, start=1):
        errors = validate_graph(graph)
        if errors:
            failures.append(f"graph #{index}:")
            failures.extend(f"  - {error}" for error in errors)
    return failures


def _lint_plan(path: Path) -> int:
    if not path.exists():
        print(f"[FAIL] file not found: {path}", file=sys.stderr)
        return 1
    graphs = extract_task_graphs(read_text(path))
    if not graphs:
        print(f"[FAIL] {path}: no YAML task graph block with `tasks:` found.", file=sys.stderr)
        return 2
    if failures := _graph_failures(graphs):
        print(f"[FAIL] {path}: task graph lint failed", *failures, sep="\n", file=sys.stderr)
        return 2
    print(f"[OK] {path}: task graph lint passed ({len(graphs)} graph block(s)).")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Lint markdown task graph contract files.")
    parser.add_argument("path", help="Path to plan markdown file (e.g. .agent/PLANS.md)")
    args = _fixture_args(parser.parse_args(list(argv) if argv is not None else None))
    return _lint_plan(Path(args.path).expanduser().resolve())


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
