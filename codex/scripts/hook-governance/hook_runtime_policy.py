"""Shared runtime policy helpers for hook governance logic."""

from __future__ import annotations

import argparse
import json
from typing import Any

OWNER_PRECEDENCE: tuple[str, ...] = (
    "git_local",
    "project_codex",
    "global_codex",
)

OWNER_RANK = {owner: idx for idx, owner in enumerate(OWNER_PRECEDENCE)}

RUNTIME_POLICY: dict[str, Any] = {
    "owner_precedence": list(OWNER_PRECEDENCE),
    "pretool_supported_blockers": [
        "hookSpecificOutput.permissionDecision=deny",
        "decision=block",
        "exit_code=2",
    ],
    "pretool_unsupported_blockers": [
        "continue:false",
    ],
    "events": {
        "PreToolUse": {
            "matcher_supported": True,
            "timeout_class": "pre_safety_fail_closed",
            "default_failure_policy": "block_on_explicit_deny_only",
        },
        "PostToolUse": {
            "matcher_supported": True,
            "timeout_class": "post_quality_advisory_fail_open",
            "default_failure_policy": "allow_with_warning",
        },
        "SessionStart": {
            "matcher_supported": True,
            "timeout_class": "startup_non_blocking",
            "default_failure_policy": "allow_with_warning",
        },
        "UserPromptSubmit": {
            "matcher_supported": False,
            "timeout_class": "prompt_guard_fail_closed",
            "default_failure_policy": "block_on_explicit_deny_only",
        },
        "Stop": {
            "matcher_supported": False,
            "timeout_class": "stop_guard_fail_closed",
            "default_failure_policy": "block_on_explicit_deny_only",
        },
    },
}


def owner_rank(owner_layer: str | None) -> int:
    """
    Return the precedence rank for an owner-layer identifier.

    Parameters:
        owner_layer (str | None): Owner-layer identifier to rank; may be None.

    Returns:
        int: Integer rank where lower values indicate higher precedence. Returns 999 if `owner_layer` is not a recognised string.
    """

    if not isinstance(owner_layer, str):
        return 999
    return OWNER_RANK.get(owner_layer, 999)


def _as_int(value: Any) -> int | None:
    """Convert a non-boolean integer or decimal digit string."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _permission_denies(candidate: dict[str, Any]) -> bool:
    hook_output = candidate.get("hookSpecificOutput")
    nested = hook_output.get("permissionDecision") if isinstance(hook_output, dict) else None
    decision = nested or candidate.get("permissionDecision") or candidate.get("permission_decision")
    return isinstance(decision, str) and decision.lower() == "deny"


WARN_ACTIONS = {"allow-with-warning", "warning", "warn"}


def _explicit_action(candidate: dict[str, Any]) -> str | None:
    decision = candidate.get("decision")
    value = decision.strip().lower() if isinstance(decision, str) else None
    if value == "block":
        return "block"
    if value in WARN_ACTIONS:
        return "allow-with-warning"
    action = candidate.get("action")
    value = action.strip().lower() if isinstance(action, str) else None
    if value in {"block", "deny"}:
        return "block"
    if value in WARN_ACTIONS:
        return "allow-with-warning"
    return "allow" if value == "allow" else None


def _exit_code(candidate: dict[str, Any]) -> int | None:
    for name in ("exit_code", "exitCode", "returncode", "code"):
        if (value := candidate.get(name)) is not None:
            return _as_int(value)
    return None


def normalize_action(candidate: dict[str, Any], event_name: str | None = None) -> str:
    """Apply permission, explicit decision, and exit-status evidence in precedence order."""
    if _permission_denies(candidate):
        return "block"
    if action := _explicit_action(candidate):
        return action
    exit_code = _exit_code(candidate)
    if event_name == "PreToolUse" and exit_code == 2:
        return "block"
    return "allow-with-warning" if candidate.get("warning") is True else "allow"


def arbitration_sort_key(candidate: dict[str, Any]) -> tuple[Any, ...]:
    """Order candidates by owner rank, source, gate, reason, and input position."""

    return (
        owner_rank(candidate.get("owner_layer")),
        str(candidate.get("source_path") or ""),
        str(candidate.get("gate_id") or ""),
        str(candidate.get("reason") or ""),
        int(candidate.get("_index") or 0),
    )


def get_event_policy(event_name: str) -> dict[str, Any]:
    """
    Retrieve the runtime policy entry for a named event.

    Parameters:
        event_name (str): The event name to look up in the runtime policy.

    Returns:
        dict[str, Any]: The event's policy dictionary, or an empty dict if the events section or the named event is missing or not a dictionary.
    """
    events = RUNTIME_POLICY.get("events", {})
    if not isinstance(events, dict):
        return {}
    event_policy = events.get(event_name, {})
    return event_policy if isinstance(event_policy, dict) else {}


def parse_args() -> argparse.Namespace:
    """
    Parse command-line arguments for the runtime policy CLI.

    Provides two optional string flags: `--event` to select an event-specific policy, and `--field` to emit a single field from the chosen payload.

    Returns:
        argparse.Namespace: The parsed arguments with attributes `event` and `field` (both may be None).
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", help="emit event-specific runtime policy")
    parser.add_argument("--field", help="emit a single field value")
    return parser.parse_args()


def emit_policy_field(payload: dict[str, Any], field: str) -> int:
    value = payload.get(field) if isinstance(payload, dict) else None
    if value is None:
        return 1
    print(json.dumps(value, sort_keys=True) if isinstance(value, (dict, list)) else value)
    return 0


def main() -> int:
    args = parse_args()
    payload = get_event_policy(args.event) if args.event else RUNTIME_POLICY
    if args.field:
        return emit_policy_field(payload, args.field)
    print(json.dumps(payload, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())