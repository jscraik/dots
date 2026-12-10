"""Report new Python structural clones; enforce only declared ownership."""

from __future__ import annotations

import argparse
import ast
import importlib.util
import os
import subprocess
from collections import Counter
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator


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


EXCLUDED = {
    "tests",
    "test",
    "fixtures",
    "generated",
    "vendor",
    "node_modules",
    "__pycache__",
}


class Boundary(BaseModel):
    """An explicit symbol ownership contract, not inferred similarity."""

    model_config = ConfigDict(extra="forbid", strict=True)
    owner: str
    symbol: str
    scope: str
    reason: str

    @field_validator("owner", "scope")
    @classmethod
    def relative_path(cls, value: str) -> str:
        path = PurePosixPath(value)
        if not value or path.is_absolute() or ".." in path.parts or ("\\" in value):
            raise ValueError(
                "ownership paths must be repository-relative without traversal"
            )
        return str(path)

    @field_validator("symbol")
    @classmethod
    def identifier(cls, value: str) -> str:
        if not value.isidentifier():
            raise ValueError("owner symbol must be a Python identifier")
        return value

    @field_validator("reason")
    @classmethod
    def explanation(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("boundary requires a concrete reason")
        return value


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    schema_version: Literal[1]
    boundaries: list[Boundary]


class Location(BaseModel):
    path: str
    symbol: str
    line: int


class Advisory(BaseModel):
    fingerprint: str
    locations: list[Location]
    action: str = "Review shared maintenance responsibility; similarity alone does not require refactoring."


class Violation(BaseModel):
    owner: str
    location: Location
    reason: str


class Report(BaseModel):
    schema_version: Literal[1] = 1
    service: Literal["duplication-advisory"] = "duplication-advisory"
    status: Literal["pass", "fail", "unverified", "error"]
    base: str = ""
    language: Literal["python"] = "python"
    advisories: list[Advisory] = []
    violations: list[Violation] = []
    diagnostics: list[str] = []


def _git_environment() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_NO_LAZY_FETCH"] = "1"
    return env


def git(root: Path, *args: str) -> bytes:
    """Read Git state without shell interpolation or mutations."""
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, timeout=30,
        env=_git_environment(),
    ).stdout


def included(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return (
        path.endswith(".py")
        and (not any(part in EXCLUDED or part.startswith(".") for part in parts))
        and (not PurePosixPath(path).name.startswith("test_"))
        and (not PurePosixPath(path).name.endswith("_test.py"))
    )


def _index_paths(root: Path, sha: str) -> tuple[list[str], list[str], set[str]]:
    records = os.fsdecode(git(root, "ls-tree", "-rz", sha)).split("\x00")
    baseline = [item.split("\t", 1)[1] for item in records if item.startswith(("100644 ", "100755 "))]
    working = os.fsdecode(
        git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    ).split("\x00")
    tags = os.fsdecode(git(root, "ls-files", "-t", "-z", "--cached")).split("\x00")
    sparse = {record[2:] for record in tags if record.startswith("S ")}
    return baseline, working, sparse


def _regular_working_file(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def _unsupported_paths(root: Path, paths: list[str], sparse: set[str]) -> set[str]:
    return {
        name
        for name in paths
        if included(name)
        and any(56448 <= ord(character) <= 56575 for character in name)
        and (name in sparse or _regular_working_file(root / name))
    }


def _baseline_source(root: Path, sha: str, path: str, diagnostics: list[str]) -> str | None:
    try:
        if int(git(root, "cat-file", "-s", f"{sha}:{path}")) > 1048576:
            diagnostics.append(f"{path}: baseline exceeds 1 MiB inspection bound")
            return None
        return git(root, "show", f"{sha}:{path}").decode("utf-8")
    except subprocess.CalledProcessError:
        diagnostics.append(f"{path}: baseline blob unavailable; not inspected")
    except UnicodeDecodeError:
        diagnostics.append(f"{path}: baseline is not valid UTF-8; not inspected")
    return None


def _baseline_inventory(root, sha, names, unsupported, sparse, diagnostics):
    before: dict[str, str] = {}
    unavailable: set[str] = set()
    for path in names:
        if not included(path) or path in unsupported:
            continue
        if path not in sparse and not _regular_working_file(root / path):
            continue
        if (source := _baseline_source(root, sha, path, diagnostics)) is None:
            unavailable.add(path)
        else:
            before[path] = source
    return before, unavailable


def _working_source(root: Path, path: str, target: Path, diagnostics: list[str]) -> str | None:
    if not target.resolve().is_relative_to(root):
        diagnostics.append(f"{path}: resolved outside repository; not inspected")
        return None
    if _fixture_resource(target).stat().st_size > 1048576:
        diagnostics.append(f"{path}: exceeds 1 MiB inspection bound")
        return None
    try:
        return _fixture_resource(target).read_text(encoding="utf-8")
    except UnicodeDecodeError:
        diagnostics.append(f"{path}: working file is not valid UTF-8; not inspected")
        return None


def _working_inventory(root, names, unsupported, sparse, diagnostics) -> dict[str, str]:
    after: dict[str, str] = {}
    for path in set(names):
        if path in unsupported or not included(path):
            continue
        target = root / path
        if path in sparse and not target.exists():
            diagnostics.append(f"{path}: sparse-checkout omission; not inspected")
            continue
        if _regular_working_file(target) and (source := _working_source(root, path, target, diagnostics)) is not None:
            after[path] = source
    return after


def snapshots(
    root: Path, base: str
) -> tuple[str, dict[str, str], dict[str, str], list[str], set[str]]:
    """Compare a verified commit with tracked and non-ignored working files."""
    sha = git(root, "rev-parse", "--verify", f"{base}^{{commit}}").decode().strip()
    old_names, names, sparse = _index_paths(root, sha)
    unsupported = _unsupported_paths(root, [*old_names, *names], sparse)
    diagnostics = [f"{path!a}: non-UTF-8 path; not inspected" for path in sorted(unsupported)]
    before, unavailable = _baseline_inventory(root, sha, old_names, unsupported, sparse, diagnostics)
    after = _working_inventory(root, names, unsupported, sparse, diagnostics)
    return sha, before, after, diagnostics, unavailable


@cache
def _ast_inventory():
    path = Path(__file__).resolve().with_name("duplication_ast.py")
    if path.is_symlink():
        raise ValueError("duplication AST source must not be a symlink")
    if __name__ == "__main__":
        _fixture_scope().admit_file(str(path))
    spec = importlib.util.spec_from_file_location("duplication_ast", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Duplication AST module is unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fingerprint(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    return _ast_inventory().fingerprint(node)


def module_functions(node: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return _ast_inventory().module_functions(node)


def inventory(files: dict[str, str]):
    return _ast_inventory().inventory(files, Location)


def _clone_advisories(groups: dict, old_groups: dict) -> list[Advisory]:
    advisories = []
    for key, locations in groups.items():
        existing = Counter((item.path, item.symbol) for item in old_groups.get(key, []))
        current = Counter((item.path, item.symbol) for item in locations)
        if len(locations) > 1 and current - existing:
            advisories.append(Advisory(fingerprint=key, locations=locations))
    return advisories


def _confirmed_owner(boundary: Boundary, definitions: dict, diagnostics: list[str]) -> bool:
    if boundary.owner not in definitions and any(
        item.startswith(f"{boundary.owner}:") for item in diagnostics
    ):
        return False
    if not definitions.get(boundary.owner, Counter())[boundary.symbol]:
        raise ValueError(
            f"declared owner {boundary.owner}:{boundary.symbol} is unavailable"
        )
    return True


def _extra_bindings(boundary, path, names, old_defs, before, unavailable) -> int:
    if path == boundary.owner or not PurePosixPath(path).is_relative_to(boundary.scope):
        return 0
    if (path in before and path not in old_defs) or path in unavailable:
        return 0
    return names[boundary.symbol] - old_defs.get(path, Counter())[boundary.symbol]


def _ownership_violations(boundary, path, text, baseline_count) -> list[Violation]:
    nodes = [node for node in module_functions(ast.parse(text)) if node.name == boundary.symbol]
    return [
        Violation(
            owner=boundary.owner,
            location=Location(path=path, symbol=node.name, line=node.lineno),
            reason=boundary.reason,
        )
        for node in nodes[baseline_count:]
    ]


def _boundary_violations(boundaries, definitions, old_defs, before, after, unavailable, diagnostics):
    violations = []
    for boundary in boundaries:
        if not _confirmed_owner(boundary, definitions, diagnostics):
            continue
        for path, names in definitions.items():
            if _extra_bindings(boundary, path, names, old_defs, before, unavailable) > 0:
                old_count = old_defs.get(path, Counter())[boundary.symbol]
                violations.extend(_ownership_violations(boundary, path, after[path], old_count))
    return violations


def analyze(root: Path, base: str, policy: Policy) -> Report:
    sha, before, after, diagnostics, unavailable = snapshots(root, base)
    old_groups, old_defs, old_errors = inventory(before)
    groups, definitions, errors = inventory(after)
    diagnostics.extend(old_errors + errors)
    advisories = _clone_advisories(groups, old_groups)
    violations = _boundary_violations(
        policy.boundaries, definitions, old_defs, before, after, unavailable, diagnostics
    )
    status = "unverified" if diagnostics else "fail" if violations else "pass"
    return Report(status=status, base=sha, advisories=advisories, violations=violations, diagnostics=diagnostics)


def _add_cli_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--base",
        help="baseline commit; otherwise CODEX_DUPLICATION_BASE, origin/main merge-base, or unverified HEAD",
    )
    parser.add_argument(
        "--require-target-baseline", action="store_true",
        help="return blocked inspection when the default target baseline is unavailable",
    )
    parser.add_argument("--policy", type=Path, help="explicit single-owner contract, relative to the repository")


def _repository_policy(root: Path, requested: Path | None) -> Policy:
    default_path = Path("codex/duplication-policy.json")
    selected = requested or (default_path if (root / default_path).is_file() else None)
    if selected is None:
        return Policy(schema_version=1, boundaries=[])
    path = (root / selected).resolve()
    if not path.is_relative_to(root):
        raise ValueError("policy must stay inside repository")
    return Policy.model_validate_json(_fixture_resource(path).read_text(encoding="utf-8"))


def _selected_baseline(root: Path, requested: str | None) -> tuple[str, bool]:
    base = requested if requested is not None else os.environ.get("CODEX_DUPLICATION_BASE")
    if base is not None:
        return base, False
    try:
        return git(root, "merge-base", "HEAD", "refs/remotes/origin/main").decode().strip(), False
    except subprocess.CalledProcessError:
        return "HEAD", True


def _artifact_report(root: Path, base: str, policy: Policy, unavailable: bool) -> Report:
    report = analyze(root, base, policy)
    if unavailable:
        report.diagnostics.append(
            "target baseline unavailable: origin/main merge-base missing; HEAD comparison covers uncommitted changes only, not the branch range"
        )
        report.status = "unverified"
    return report


def _result_code(report: Report, policy: Policy, required: bool, unavailable: bool) -> int:
    if report.status == "error":
        return 2
    if report.status == "unverified" and (policy.boundaries or (required and unavailable)):
        return 3
    return 1 if report.status == "fail" else 0


def _run_inspection(args) -> int:
    policy = Policy(schema_version=1, boundaries=[])
    unavailable = False
    try:
        root = Path(os.fsdecode(git(args.root, "rev-parse", "--show-toplevel")).strip()).resolve()
        policy = _repository_policy(root, args.policy)
        base, unavailable = _selected_baseline(root, args.base)
        report = _artifact_report(root, base, policy, unavailable)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        report = Report(status="error", diagnostics=[str(exc)])
    print(report.model_dump_json(indent=2))
    return _result_code(report, policy, args.require_target_baseline, unavailable)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    _add_cli_options(parser)
    return _run_inspection(_fixture_args(parser.parse_args()))


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
