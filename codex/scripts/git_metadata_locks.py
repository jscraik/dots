"""Inspect Git metadata locks without removing files or changing worktrees."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, NamedTuple

SUBPROCESS_TIMEOUT_SECONDS = 5


def _lsof_binary() -> str | None:
    discovered = shutil.which("lsof")
    if discovered:
        return discovered
    for candidate in (Path("/usr/sbin/lsof"), Path("/usr/bin/lsof")):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _lsof(*args: str) -> subprocess.CompletedProcess[str] | None:
    binary = _lsof_binary()
    if not binary:
        return None
    try:
        return subprocess.run(
            [binary, "-nP", *args], text=True, capture_output=True,
            check=False, timeout=SUBPROCESS_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _lock_owner(path: Path) -> str | None:
    proc = _lsof("--", str(path))
    if proc is None or proc.returncode:
        return None
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    return " | ".join(lines[:4]) if lines else None


def _lock_owner_pids(path: Path) -> set[int] | None:
    proc = _lsof("-t", "--", str(path))
    if proc is None:
        return None
    pids: set[int] = set()
    for line in proc.stdout.splitlines():
        try:
            pids.add(int(line.strip()))
        except ValueError:
            continue
    return pids


def _lsof_parent_pid(pid: int) -> int | None:
    proc = _lsof("-F", "pR", "-R", "-p", str(pid))
    if proc is None:
        return None
    for line in proc.stdout.splitlines():
        if line.startswith("R"):
            try:
                return int(line[1:])
            except ValueError:
                return None
    return None


def _parent_pid(pid: int) -> int:
    parent = _lsof_parent_pid(pid)
    if parent is not None:
        return parent
    proc = subprocess.run(
        ["ps", "-o", "ppid=", "-p", str(pid)],
        text=True, capture_output=True, check=False, timeout=SUBPROCESS_TIMEOUT_SECONDS,
    )
    return int(proc.stdout.strip())


def _parent_process_ids() -> set[int]:
    ancestors: set[int] = set()
    pid = os.getppid()
    while pid > 1 and pid not in ancestors:
        ancestors.add(pid)
        try:
            pid = _parent_pid(pid)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            break
    return ancestors


def _temporary_index(path: Path, expected: Path) -> bool:
    return (
        path.parent == expected
        and path.name.startswith("next-index-")
        and path.suffix == ".lock"
        and path.is_file()
    )


def has_expected_git_hook_transaction(git_dir: Path) -> bool:
    raw_git_dir = os.environ.get("GIT_DIR")
    raw_index_file = os.environ.get("GIT_INDEX_FILE")
    if not raw_git_dir or not raw_index_file:
        return False
    try:
        expected_dir = git_dir.resolve()
        hook_dir = Path(raw_git_dir).resolve()
        temporary_index = Path(raw_index_file).resolve()
    except OSError:
        return False
    return hook_dir == expected_dir and _temporary_index(temporary_index, expected_dir)


def _lock_classification(prefix: str, age: int, limit: int, owner: str | None) -> str:
    if owner:
        return f"active_{prefix}_lock"
    if age >= limit:
        return f"stale_{prefix}_lock_candidate"
    return f"recent_{prefix}_lock_unknown"


def _classify_lock(path: Path, max_age_seconds: int, kind: str, resource) -> dict[str, Any]:
    prefix = "index" if kind == "index" else "git_metadata"
    if not path.is_file():
        return {"path": str(path), "classification": f"{prefix}_lock_non_regular"}
    try:
        age = max(0, int(time.time() - resource(path).stat().st_mtime))
    except OSError as exc:
        return {"path": str(path), "classification": "lock_stat_failed", "error": str(exc)}
    owner = _lock_owner(path)
    classification = _lock_classification(prefix, age, max_age_seconds, owner)
    result: dict[str, Any] = {"path": str(path), "classification": classification, "age_seconds": age}
    if owner:
        result["owner"] = owner
    return result


def lock_records(resolved: dict[str, Path], age: int, resource) -> list[dict[str, Any]]:
    records = []
    candidates = {"index": "index_lock_path", "head": "head_lock_path", "current_ref": "ref_lock_path"}
    for kind, key in candidates.items():
        path = resolved.get(key)
        if path is None or not (path.exists() or path.is_symlink()):
            continue
        record = _classify_lock(path, age, kind, resource)
        record["kind"] = kind
        records.append(record)
    return records


class LockPolicy(NamedTuple):
    index: Path
    allow_current: bool
    expected_transaction: bool


def _index_reason(policy: LockPolicy, classification: str) -> str | None:
    owners = _lock_owner_pids(policy.index)
    if policy.expected_transaction or (owners is not None and owners & _parent_process_ids()):
        return None
    return "lock_owner_detector_unavailable" if owners is None else classification


def _worktree_lock_reasons(locked: list[dict], policy: LockPolicy) -> list[str]:
    reasons = []
    current = [item for item in locked if item.get("current")]
    if any(not policy.allow_current or item.get("index_lock") != str(policy.index) for item in current):
        reasons.append("current_worktree_locked")
    if len(current) != len(locked):
        reasons.append("related_worktree_locked")
    return reasons


def _uninspectable(records: list[dict]) -> bool:
    return any(item.get("classification") == "lock_stat_failed" for item in records)


def _record_reason(record: dict, policy: LockPolicy) -> str | None:
    current = Path(str(record.get("path", ""))) == policy.index
    kind = str(record.get("classification", "index_lock"))
    return _index_reason(policy, kind) if current and policy.allow_current else kind


def lock_reasons(result: dict, policy: LockPolicy) -> tuple[list[str], list[str]]:
    reasons, advisories = [], []
    if _uninspectable(result["locks"]):
        reasons.append("metadata_lock_uninspectable")
    for record in result["locks"]:
        reason = _record_reason(record, policy)
        if reason is None:
            advisories.append("expected_current_index_lock")
        else:
            reasons.append(reason)
    reasons.extend(_worktree_lock_reasons(result["locked_worktrees"], policy))
    if result["prunable_worktrees"]:
        advisories.append("prunable_worktree")
    return list(dict.fromkeys(reasons)), advisories


def _parse_worktree_records(output: str) -> list[dict[str, str]]:
    records: list[dict[str, str]] = []
    current: dict[str, str] = {}
    fields = {"worktree": "path", "prunable": "prunable_reason", "locked": "locked_reason"}
    for line in output.splitlines():
        key, _, value = line.partition(" ")
        if current and (not line or key == "worktree"):
            records.append(current)
            current = {}
        if key in fields:
            current[fields[key]] = value
    if current:
        records.append(current)
    return records


def _locked_worktree(path: Path, git_dir: Path, resource) -> dict[str, Any]:
    try:
        reason = resource(path).read_text(encoding="utf-8").strip()
    except OSError as exc:
        reason = f"unreadable: {exc}"
    return {
        "metadata_dir": str(path.parent.resolve()),
        "reason": reason,
        "current": path.parent.resolve() == git_dir,
    }


def _index_lock(path: Path, git_dir: Path) -> dict[str, Any]:
    return {
        "metadata_dir": str(path.parent.resolve()),
        "reason": "index.lock exists",
        "current": path.parent.resolve() == git_dir,
        "index_lock": str(path),
    }


def locked_worktrees(directory: Path, git_dir: Path, resource) -> list[dict[str, Any]]:
    if not directory.is_dir():
        return []
    locks = sorted(resource(directory).glob("*/locked"))
    records = [_locked_worktree(path, git_dir, resource) for path in locks]
    indices = sorted(resource(directory).glob("*/index.lock"))
    records.extend(_index_lock(path, git_dir) for path in indices)
    return records


def prunable_worktrees(output: str) -> list[dict[str, str]]:
    return [row for row in _parse_worktree_records(output) if "prunable_reason" in row]
