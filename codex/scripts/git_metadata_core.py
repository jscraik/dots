"""Fail-closed Git metadata preflight for ordinary and linked worktrees.

This is the shared ``git-metadata-preflight/v1`` leaf adapter.  It checks the
metadata directories that Git must write before a hook spends time on source
validation.  It reports stale or active locks but never removes them.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
from enum import Enum
from pathlib import Path
from typing import Any


def _fixture_scope():
    directory = Path(__file__).resolve().parent
    if directory.name in ("hook-governance", "tests"):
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
    directory = Path(__file__).resolve().parent
    if directory.name in ("hook-governance", "tests"):
        directory = directory.parent
    policy = directory.parent
    return (
        text.replace("@POLICY_SOURCE@", str(policy))
        .replace("@REPO@", str(policy.parent))
        .replace("@HOME@", str(Path.home()))
    )


def _fixture_open(*args, **kwargs):
    return _fixture_scope().fixture_open(*args, **kwargs)


CONTRACT = "git-metadata-preflight/v1"
EXIT_BLOCKED = 78
EXIT_INTERNAL = 70
EXIT_USAGE = 64
DEFAULT_LOCK_MAX_AGE_SECONDS = 900
SUBPROCESS_TIMEOUT_SECONDS = 5
GIT_CONTEXT_ENV_VARS = frozenset(
    {
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_DIR",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_WORK_TREE",
    }
)


class CurrentIndexLockPolicy(Enum):
    STRICT = "strict"
    ALLOW_PARENT_OWNED = "allow_parent_owned"


class UsageError(ValueError):
    """Raised for invalid command-line input."""


class UsageArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise UsageError(message)


def _load_locks():
    path = Path(__file__).resolve().with_name("git_metadata_locks.py")
    spec = importlib.util.spec_from_file_location("git_metadata_locks", path)
    if spec is None or spec.loader is None:
        raise ImportError("Git lock inspector unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LOCKS = _load_locks()


def _git_environment() -> dict[str, str]:
    env = os.environ.copy()
    for name in GIT_CONTEXT_ENV_VARS:
        env.pop(name, None)
    return env


def _run_git(repo_root: Path, *args: str) -> tuple[int, str, str]:
    git_binary = shutil.which("git") or "git"
    try:
        proc = subprocess.run(
            [git_binary, *args], cwd=repo_root, env=_git_environment(),
            text=True, capture_output=True, check=False, timeout=SUBPROCESS_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return 124, "", f"git {' '.join(args)} timed out after {SUBPROCESS_TIMEOUT_SECONDS}s"
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def _resolve_git_path(
    repo_root: Path, value: str, *, preserve_leaf: bool = False
) -> Path:
    path = Path(value)
    path = path if path.is_absolute() else repo_root / path
    if preserve_leaf:
        return path.parent.resolve() / path.name
    return path.resolve()


def _probe_failure(path: Path, reason: str, error: OSError) -> dict[str, str]:
    return {"path": str(path), "status": "blocked", "reason": reason, "error": str(error)}


def _probe_write(path: Path) -> dict[str, Any]:
    _fixture_scope().output(path)
    if not path.is_dir():
        return {"path": str(path), "status": "blocked", "reason": "path_missing"}
    try:
        fd, raw_path = tempfile.mkstemp(prefix=".git-metadata-preflight.", dir=path)
    except OSError as exc:
        return _probe_failure(path, "write_denied", exc)
    return _write_and_remove(path, fd, Path(raw_path))


def _write_and_remove(path: Path, fd: int, probe: Path) -> dict[str, str]:
    try:
        os.write(fd, b"git-metadata-preflight/v1\n")
        result = {"path": str(path), "status": "pass"}
    except OSError as exc:
        result = _probe_failure(path, "write_denied", exc)
    finally:
        os.close(fd)
        try:
            _fixture_scope().output(probe).unlink()
        except OSError as exc:
            result = _probe_failure(path, "cleanup_denied", exc)
    return result


def _unique_paths(paths: list[Path]) -> list[Path]:
    result: list[Path] = []
    seen: set[str] = set()
    for path in paths:
        key = str(path)
        if key not in seen:
            result.append(path)
            seen.add(key)
    return result


class MetadataPreflightError(RuntimeError):
    """Raised when Git metadata cannot be resolved."""


METADATA_COMMANDS = {
    "git_common_dir": ("rev-parse", "--git-common-dir"),
    "git_dir": ("rev-parse", "--git-dir"),
    "index_path": ("rev-parse", "--git-path", "index"),
    "index_lock_path": ("rev-parse", "--git-path", "index.lock"),
    "head_lock_path": ("rev-parse", "--git-path", "HEAD.lock"),
    "objects_dir": ("rev-parse", "--git-path", "objects"),
}


def _resolve_metadata(repo_root: Path) -> dict[str, Path]:
    resolved: dict[str, Path] = {}
    for key, args in METADATA_COMMANDS.items():
        code, value, stderr = _run_git(repo_root, *args)
        if code != 0 or not value:
            raise MetadataPreflightError(stderr or f"git {' '.join(args)} failed")
        resolved[key] = _resolve_git_path(
            repo_root, value, preserve_leaf=key.endswith("_lock_path")
        )
    resolved.update(_resolve_head_metadata(repo_root))
    for path in resolved.values():
        _fixture_resource(path)
    return resolved


def _head_path(root: Path, name: str, label: str) -> Path:
    code, value, stderr = _run_git(root, "rev-parse", "--git-path", name)
    if code != 0 or not value:
        raise MetadataPreflightError(stderr or f"git could not resolve the {label}")
    return _resolve_git_path(root, value, preserve_leaf=True)


def _resolve_head_metadata(repo_root: Path) -> dict[str, Path]:
    code, ref, _ = _run_git(repo_root, "symbolic-ref", "-q", "HEAD")
    if code or not ref:
        return {"ref_log_path": _head_path(repo_root, "logs/HEAD", "detached HEAD reflog")}
    return {
        "ref_lock_path": _head_path(repo_root, f"{ref}.lock", "current ref lock"),
        "ref_log_path": _head_path(repo_root, f"logs/{ref}", "current reflog"),
    }


def _write_probes(metadata_dirs: list[Path], probe_write: bool) -> list[dict[str, Any]]:
    if probe_write:
        return [_probe_write(path) for path in metadata_dirs]
    return [
        {"path": str(path), "status": "blocked", "reason": "write_probe_disabled"}
        for path in metadata_dirs
    ]


def _metadata_dirs(
    resolved: dict[str, Path], git_dir: Path, common_dir: Path
) -> list[Path]:
    paths = [
        resolved["index_path"].parent,
        resolved["objects_dir"],
        git_dir,
        common_dir,
    ]
    for key in ("ref_lock_path", "ref_log_path"):
        if key in resolved:
            paths.append(_nearest_existing_directory(resolved[key].parent))
    return _unique_paths(paths)


def _non_directory_path_components(paths: list[Path]) -> list[str]:
    blocked: list[str] = []
    for path in paths:
        candidate = path
        while not candidate.exists() and candidate.parent != candidate:
            candidate = candidate.parent
        if candidate.exists() and (not candidate.is_dir()):
            blocked.append(str(candidate))
    return list(dict.fromkeys(blocked))


def _nearest_existing_directory(path: Path) -> Path:
    """Return the deepest existing parent Git can use for a packed ref."""
    candidate = path
    while not candidate.is_dir():
        parent = candidate.parent
        if parent == candidate:
            return candidate
        candidate = parent
    return candidate


def _apply_worktree_state(result: dict, root: Path, common: Path, git_dir: Path) -> str | None:
    locked = LOCKS.locked_worktrees(common / "worktrees", git_dir, _fixture_resource)
    code, output, stderr = _run_git(root, "worktree", "list", "--porcelain")
    prunable = [] if code else LOCKS.prunable_worktrees(output)
    result.update(locked_worktrees=locked, prunable_worktrees=prunable)
    if code and stderr:
        result["worktree_list_diagnostic"] = stderr
    return stderr if code else None


def _metadata_reasons(write_results: list[dict[str, Any]]) -> list[str]:
    failures = {item.get("reason") for item in write_results}
    categories = (
        ({"path_missing"}, "metadata_path_missing"),
        ({"write_denied", "cleanup_denied"}, "metadata_write_denied"),
        ({"write_probe_disabled"}, "metadata_write_probe_disabled"),
        ({"path_component_not_directory"}, "metadata_path_component_not_directory"),
    )
    return [reason for causes, reason in categories if failures & causes]


def _next_action(reasons: list[str]) -> str:
    if not reasons:
        return "Git metadata is writable and no current-worktree lock blocks the hook"
    if any(reason.startswith(("active_", "recent_")) for reason in reasons):
        return (
            "wait for the lock owner or stop the owning process; do not delete the lock"
        )
    if any(reason.startswith("stale_") for reason in reasons):
        return "prove no owner, then use explicit Git worktree recovery; this preflight never removes locks"
    if "metadata_write_denied" in reasons:
        return "grant write access to the exact Git metadata directories or use a writable checkout"
    return "repair Git metadata authority before running the hook again"


def _finalize_inspection(result: dict, policy, worktree_error: str | None) -> None:
    reasons = _metadata_reasons(result["write_probe"])
    lock_reasons, advisories = LOCKS.lock_reasons(result, policy)
    reasons.extend(lock_reasons)
    if worktree_error:
        reasons.append("worktree_state_unavailable")
    if advisories:
        result.setdefault("advisories", []).extend(advisories)
    result["reason_codes"] = list(dict.fromkeys(reasons))
    result["status"] = "blocked" if reasons else "pass"
    result["next_action"] = _next_action(result["reason_codes"])


def _initial_result(repo_root: Path) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "contract": CONTRACT,
        "status": "blocked",
        "repo_root": str(repo_root.resolve()),
        "reason_codes": [],
        "locks": [],
        "locked_worktrees": [],
        "prunable_worktrees": [],
    }


def _invalid_components(resolved: dict[str, Path], common_dir: Path) -> list[str]:
    return _non_directory_path_components(
        [
            resolved["index_path"].parent,
            resolved["objects_dir"],
            resolved.get("ref_lock_path", common_dir).parent,
            resolved.get("ref_log_path", common_dir).parent,
        ]
    )


def _record_invalid_components(result: dict, invalid_components: list[str]) -> None:
    if invalid_components:
        result["non_directory_path_components"] = invalid_components
        result["write_probe"].append(
            {
                "path": invalid_components[0],
                "status": "blocked",
                "reason": "path_component_not_directory",
            }
        )


def _prepare_metadata_inspection(result: dict, resolved: dict[str, Path], probe_write: bool) -> None:
    common_dir, git_dir = (resolved["git_common_dir"], resolved["git_dir"])
    result.update({key: str(path) for key, path in resolved.items()})
    result.update(
        worktrees_dir=str(common_dir / "worktrees"),
        linked_worktree=git_dir != common_dir,
    )
    metadata_dirs = _metadata_dirs(resolved, git_dir, common_dir)
    result["metadata_dirs"] = [str(path) for path in metadata_dirs]
    result["write_probe"] = _write_probes(metadata_dirs, probe_write)
    _record_invalid_components(result, _invalid_components(resolved, common_dir))


def _inspect_locks(result: dict, root: Path, resolved: dict[str, Path], age: int, policy: CurrentIndexLockPolicy) -> None:
    git_dir = resolved["git_dir"]
    result["locks"] = LOCKS.lock_records(resolved, age, _fixture_resource)
    error = _apply_worktree_state(result, root, resolved["git_common_dir"], git_dir)
    expected = LOCKS.has_expected_git_hook_transaction(git_dir)
    result["expected_hook_transaction"] = expected
    allow = policy is CurrentIndexLockPolicy.ALLOW_PARENT_OWNED
    _finalize_inspection(result, LOCKS.LockPolicy(resolved["index_lock_path"], allow, expected), error)


def _checkout_root(result: dict, repo_root: Path) -> Path | None:
    code, toplevel, stderr = _run_git(repo_root, "rev-parse", "--show-toplevel")
    if code != 0 or not toplevel:
        result.update(
            reason_codes=["not_git_worktree"],
            diagnostic=stderr or "git rev-parse --show-toplevel failed",
            next_action="run the hook from a Git worktree",
        )
        return None
    repo_root = Path(toplevel).resolve()
    result["repo_root"] = str(repo_root)
    return repo_root


def inspect(
    repo_root: Path,
    probe_write: bool,
    lock_max_age_seconds: int,
    current_index_lock_policy: CurrentIndexLockPolicy = CurrentIndexLockPolicy.STRICT,
) -> dict[str, Any]:
    result = _initial_result(repo_root)
    root = _checkout_root(result, repo_root)
    if root is None:
        return result
    return _inspect_checkout(result, root, probe_write, lock_max_age_seconds, current_index_lock_policy)


def _inspect_checkout(result: dict, root: Path, probe: bool, age: int, policy: CurrentIndexLockPolicy) -> dict:
    try:
        resolved = _resolve_metadata(root)
    except MetadataPreflightError as exc:
        return _metadata_failure(result, exc)
    _prepare_metadata_inspection(result, resolved, probe)
    _inspect_locks(result, root, resolved, age, policy)
    return result


def _metadata_failure(result: dict, exc: MetadataPreflightError) -> dict:
    result.update(
        reason_codes=["git_metadata_unavailable"],
        diagnostic=str(exc),
        next_action="repair the Git checkout or use a writable clone",
    )
    return result


def _default_lock_age() -> int:
    raw_lock_age = os.environ.get(
        "GIT_METADATA_PREFLIGHT_LOCK_MAX_AGE_SECONDS", str(DEFAULT_LOCK_MAX_AGE_SECONDS)
    )
    try:
        return int(raw_lock_age)
    except (TypeError, ValueError) as exc:
        raise UsageError(
            "GIT_METADATA_PREFLIGHT_LOCK_MAX_AGE_SECONDS must be an integer"
        ) from exc


def parse_args() -> argparse.Namespace:
    default_lock_age = _default_lock_age()
    parser = UsageArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    parser.add_argument("--no-write-probe", action="store_true")
    parser.add_argument(
        "--allow-parent-owned-index-lock",
        "--allow-current-index-lock",
        dest="allow_parent_owned_index_lock",
        action="store_true",
        help="treat index.lock as expected only when its owner is a Git ancestor (pre-commit only)",
    )
    parser.add_argument("--lock-max-age-seconds", type=int, default=default_lock_age)
    return _fixture_args(parser.parse_args())


def _inspect_args(args: argparse.Namespace) -> dict:
    if args.lock_max_age_seconds < 0:
        raise UsageError("--lock-max-age-seconds must be non-negative")
    return inspect(
        args.repo_root,
        probe_write=not args.no_write_probe,
        lock_max_age_seconds=args.lock_max_age_seconds,
        current_index_lock_policy=CurrentIndexLockPolicy.ALLOW_PARENT_OWNED
        if args.allow_parent_owned_index_lock
        else CurrentIndexLockPolicy.STRICT,
    )


def _report_error(reason: str, exc: Exception, status: int) -> int:
    payload = {
        "schema_version": 1,
        "contract": CONTRACT,
        "status": "blocked",
        "reason_codes": [reason],
        "diagnostic": str(exc),
    }
    print(json.dumps(payload, sort_keys=True))
    return status


def main() -> int:
    try:
        args = parse_args()
        payload = _inspect_args(args)
    except UsageError as exc:
        return _report_error("invalid_usage", exc, EXIT_USAGE)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return _report_error("internal_error", exc, EXIT_INTERNAL)
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(
            f"[{CONTRACT}] {payload.get('status')} reasons={','.join(payload.get('reason_codes', [])) or 'none'}"
        )
    return 0 if payload.get("status") == "pass" else EXIT_BLOCKED


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
