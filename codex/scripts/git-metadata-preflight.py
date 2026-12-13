"""Configs adapter for the shared git-metadata-preflight/v1 contract.

The revision-bound shared implementation is stored beside this adapter as
``git_metadata_core.py``. Missing local code remains blocking. Environment or
inspected-repository paths cannot choose a different implementation.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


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


CONTRACT = "git-metadata-preflight/v1"
SERVICE = "configs-git-metadata-preflight"
EXIT_BLOCKED = 78


def _same_path(left: object, right: object) -> bool:
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    try:
        return Path(left).expanduser().resolve(strict=False) == Path(
            right
        ).expanduser().resolve(strict=False)
    except OSError:
        return left == right


def _disallowed_locks(payload: dict[str, object], allow_current: bool) -> list[dict]:
    locks = payload.get("locks")
    if not isinstance(locks, list):
        return []
    current = payload.get("index_lock_path")
    return [
        lock for lock in locks
        if isinstance(lock, dict)
        and not (allow_current and _same_path(lock.get("path"), current))
    ]


def _record_reasons(payload: dict[str, object], disallowed: list[dict]) -> None:
    reason_codes = payload.setdefault("reason_codes", [])
    if not isinstance(reason_codes, list):
        reason_codes = []
        payload["reason_codes"] = reason_codes
    for lock in disallowed:
        classification = lock.get("classification", "unrelated_metadata_lock")
        if classification not in reason_codes:
            reason_codes.append(classification)


def _enforce_lock_policy(
    payload: dict[str, object], allow_current_index_lock: bool
) -> int:
    disallowed = _disallowed_locks(payload, allow_current_index_lock)
    if not disallowed:
        return 0
    _record_reasons(payload, disallowed)
    payload["status"] = "blocked"
    payload["next_action"] = (
        "wait for every unrelated Git metadata lock owner; do not delete locks"
    )
    return EXIT_BLOCKED


INDEX_LOCK_REASONS = {
    "active_index_lock",
    "recent_index_lock_unknown",
    "stale_index_lock_candidate",
    "index_lock",
    "current_worktree_locked",
}


def _allowed_lock(lock: object, current_path: str) -> bool:
    if not isinstance(lock, dict) or not _same_path(lock.get("path"), current_path):
        return False
    classification = lock.get("classification")
    return classification is None or classification in INDEX_LOCK_REASONS


def _current_index_lock_is_the_only_blocker(
    payload: dict[str, object], allow_current_index_lock: bool
) -> bool:
    """Return true only when the allowed current lock explains every blocker."""
    if not allow_current_index_lock:
        return False
    locks = payload.get("locks")
    current_path = payload.get("index_lock_path")
    reasons = payload.get("reason_codes")
    if not isinstance(locks, list) or not locks or not isinstance(current_path, str):
        return False
    if not isinstance(reasons, list) or not all(_allowed_lock(lock, current_path) for lock in locks):
        return False
    return all(isinstance(reason, str) and reason in INDEX_LOCK_REASONS for reason in reasons)


def shared_path() -> Path:
    """Resolve trusted implementation independently of the inspected checkout."""
    import pwd

    home = pwd.getpwuid(os.getuid()).pw_dir
    if not home or not Path(home).is_absolute():
        raise ValueError("OS account home must be absolute")
    return Path(__file__).resolve().with_name("git_metadata_core.py")


def blocked(reason: str, **details: object) -> int:
    payload = {
        "schema_version": 1,
        "service": SERVICE,
        "contract": CONTRACT,
        "status": "blocked",
        "reason_codes": [reason],
        **details,
    }
    print(json.dumps(payload, indent=2, sort_keys=True))
    return EXIT_BLOCKED


def _report(payload: dict, status: int, allow_current: bool) -> int:
    payload["service"] = SERVICE
    exit_code = _enforce_lock_policy(payload, allow_current)
    print(json.dumps(payload, indent=2, sort_keys=True))
    if exit_code:
        return exit_code
    if status == EXIT_BLOCKED and _current_index_lock_is_the_only_blocker(payload, allow_current):
        return 0
    return status


def _json_result(proc: subprocess.CompletedProcess[str], allow_current: bool) -> int:
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return blocked(
            "invalid_shared_adapter_output",
            next_action="repair or reinstall the shared adapter",
        )
    if not isinstance(payload, dict):
        return blocked("invalid_shared_adapter_output")
    return _report(payload, proc.returncode, allow_current)


def _run_adapter(target: Path, args: list[str]) -> int:
    command = [sys.executable, str(target), *args]
    if "--json" not in args:
        return subprocess.run(command, check=False).returncode
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    return _json_result(proc, "--allow-current-index-lock" in args)


def main() -> int:
    args = sys.argv[1:]
    try:
        target = shared_path()
    except (ImportError, AttributeError, KeyError, ValueError, OSError):
        return blocked(
            "unavailable_account_home", next_action="restore the OS account home lookup"
        )
    if not target.is_file():
        return blocked(
            "missing_shared_adapter",
            adapter_path=str(target),
            next_action="restore the revision-bound local git_metadata_core.py sibling",
        )
    return _run_adapter(target, args)


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
