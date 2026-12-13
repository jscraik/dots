"""Deterministically arbitrate concurrent Codex hook outcomes."""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
from typing import Any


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


MODULE_PATH = Path(__file__).resolve().with_name("hook_runtime_policy.py")
SPEC = importlib.util.spec_from_file_location("hook_runtime_policy", MODULE_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError(f"Unable to load runtime policy module from {MODULE_PATH}")
POLICY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(POLICY)


class ArbitrationInputError(ValueError):
    """Raised when arbitration input payload is malformed."""


def _string(value: Any, default: str = "") -> str:
    """
    Return the given value if it is a string, otherwise return the supplied default.

    Parameters:
        value: The value to test for being a `str`.
        default (str): Value to return when `value` is not a `str`. Defaults to an empty string.

    Returns:
        The original `value` when it is a `str`, otherwise `default`.
    """
    return value if isinstance(value, str) else default


def _bool(value: Any, default: bool = False) -> bool:
    """
    Return the boolean value unchanged, or a supplied default when the input is not a boolean.

    Parameters:
        value (Any): Value to test for boolean type.
        default (bool): Value to return when `value` is not a `bool`. Defaults to False.

    Returns:
        bool: `value` if it is a `bool`, otherwise `default`.
    """
    return value if isinstance(value, bool) else default


def _load_payload(path: Path) -> dict[str, Any]:
    """Parse an object or array from an admitted fixture."""
    try:
        payload = json.loads(_fixture_resource(path).read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ArbitrationInputError(f"invalid JSON fixture {path}: {exc}") from exc
    if isinstance(payload, list):
        return {"candidates": payload}
    if not isinstance(payload, dict):
        raise ArbitrationInputError("arbitration payload must be an object or array")
    return payload


def _raw_candidates(payload: dict[str, Any]) -> list:
    raw_candidates = []
    for name in ("candidates", "results", "hook_results"):
        if name in payload:
            raw_candidates = payload[name]
            break
    if not isinstance(raw_candidates, list):
        raise ArbitrationInputError("arbitration payload candidates must be a list")
    return raw_candidates


def _candidate_reason(raw: dict[str, Any]) -> str:
    reason = _string(raw.get("reason")) or _string(raw.get("permissionDecisionReason"))
    specific = raw.get("hookSpecificOutput")
    if not reason and isinstance(specific, dict):
        reason = _string(specific.get("permissionDecisionReason"))
    return reason or _string(raw.get("message"))


def _normalized_candidate(index: int, raw: dict[str, Any], event: str) -> dict[str, Any]:
    owner = _string(raw.get("owner_layer")).strip() or _string(raw.get("ownerLayer")).strip()
    canonical_key = "is_canonical_owner" if "is_canonical_owner" in raw else "canonical_owner"
    return {
        "_index": index,
        "gate_id": _string(raw.get("gate_id") or raw.get("gateId")),
        "owner_layer": owner or "global_codex",
        "source_path": _string(raw.get("source_path") or raw.get("sourcePath")),
        "reason": _candidate_reason(raw),
        "is_canonical_owner": _bool(raw.get(canonical_key), default=False),
        "action": POLICY.normalize_action(raw, event_name=event),
    }


def _extract_candidates(payload: dict[str, Any]) -> list[dict[str, Any]]:
    raw_candidates = _raw_candidates(payload)
    event = _string(payload.get("event_name") or payload.get("event"))
    return [_normalized_candidate(index, raw, event)
            for index, raw in enumerate(raw_candidates) if isinstance(raw, dict)]


def _surviving_candidates(candidates: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    canonical = [item for item in candidates if item["action"] == "block" and item["is_canonical_owner"]]
    if canonical:
        return "block", canonical
    warnings = [item for item in candidates if item["action"] == "allow-with-warning"]
    downgraded = [dict(item, action="allow-with-warning") for item in candidates if item["action"] == "block"]
    surviving = warnings + downgraded
    return ("allow-with-warning" if surviving else "allow"), surviving


def _winner_details(winner: dict[str, Any]) -> dict[str, str]:
    return {
        "gate_id": _string(winner.get("gate_id")),
        "owner_layer": _string(winner.get("owner_layer")),
        "source_path": _string(winner.get("source_path")),
        "winning_reason": _string(winner.get("reason")),
    }


def arbitrate_results(payload: dict[str, Any]) -> dict[str, Any]:
    """Report the canonical decision and summarize suppressed duplicate reasons."""
    candidates = _extract_candidates(payload)
    action, surviving = _surviving_candidates(candidates)
    winner = min(surviving, key=POLICY.arbitration_sort_key) if surviving else {}
    reason_count = sum(bool(_string(item.get("reason"))) for item in surviving)
    return {
        "event_name": _string(payload.get("event_name") or payload.get("event")),
        "action": action,
        **_winner_details(winner),
        "suppressed_reason_count": reason_count - bool(_string(winner.get("reason"))),
        "candidate_count": len(candidates),
        "surviving_candidate_count": len(surviving),
    }


def parse_args() -> argparse.Namespace:
    """
    Parse command-line arguments for the script.

    Only one required option is provided:
    --fixture: path to the JSON fixture file used as input; returned as a pathlib.Path.

    Returns:
        argparse.Namespace: Parsed arguments with attribute `fixture` (Path).
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", required=True, type=Path)
    return _fixture_args(parser.parse_args())


def main() -> int:
    """Validate one fixture and print the arbitration decision."""
    args = parse_args()
    try:
        payload = _load_payload(args.fixture.resolve())
        decision = arbitrate_results(payload)
    except ArbitrationInputError as exc:
        print(f"[arbitrate_hook_results] {exc}")
        return 1
    print(json.dumps(decision, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
