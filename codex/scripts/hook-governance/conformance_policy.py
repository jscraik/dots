"""Construct conformance stages, drift flags and stable digest inputs."""

from __future__ import annotations

import hashlib
import json

REQUIRED_GATE_IDS = ("docstrings", "lint", "typecheck", "spelling", "unit", "formatting")
STAGE_TO_ENTRYPOINT = {
    "pre-commit": "hooks-pre-commit",
    "pre-push": "hooks-pre-push",
    "commit-msg": "hooks-commit-msg",
}
STAGE_TO_SCOPE = {
    "pre-commit": "changed-files",
    "pre-push": "full-repo",
    "commit-msg": "commit-message",
}
STAGE_TO_TIMEOUT_SECONDS = {"pre-commit": 120, "pre-push": 300, "commit-msg": 30}


def _gate_entrypoints(repo_record: dict[str, object]) -> dict:
    entrypoints = repo_record.get("gate_entrypoints", {})
    return entrypoints if isinstance(entrypoints, dict) else {}


def _nonempty_command(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def command_for_stage(repo_record: dict[str, object], stage: str) -> str:
    entrypoint = STAGE_TO_ENTRYPOINT.get(stage)
    if entrypoint is None:
        return "unmapped-stage"
    if command := _nonempty_command(_gate_entrypoints(repo_record).get(entrypoint)):
        return command
    if stage == "commit-msg":
        policy = repo_record.get("commit_msg_policy")
        if isinstance(policy, dict) and (command := _nonempty_command(policy.get("command"))):
            return command
    return "missing-command"


def _owner_sort_key(owner: dict) -> tuple[str, str, str]:
    return owner["stage"], owner["gate_id"], owner["owner_layer"]


def _owners_for_profile(ownership: dict[str, object], profile: object) -> list[dict[str, str]]:
    entries = ownership.get("owners", [])
    if not isinstance(entries, list) or not isinstance(profile, str):
        return []
    owners = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("profile_type") != profile:
            continue
        stage, gate, layer = (entry.get(key) for key in ("stage", "gate_id", "owner_layer"))
        if all(isinstance(value, str) and value for value in (stage, gate, layer)):
            owners.append({"stage": stage, "gate_id": gate, "owner_layer": layer})
    return owners


def _stage_entry(repo_record: dict[str, object], owner: dict[str, str]) -> dict[str, object]:
    stage = owner["stage"]
    return {
        **owner,
        "command": command_for_stage(repo_record, stage),
        "severity_mode": "hard-block",
        "scope": STAGE_TO_SCOPE.get(stage, "unknown"),
        "timeout_seconds": STAGE_TO_TIMEOUT_SECONDS.get(stage, 120),
    }


def build_stage_entries(repo_record: dict[str, object], ownership: dict[str, object]) -> list[dict[str, object]]:
    profile = repo_record.get("profile_type")
    if not isinstance(profile, str) or not profile:
        return []
    stages = [_stage_entry(repo_record, owner) for owner in _owners_for_profile(ownership, profile)]
    return sorted(stages, key=_owner_sort_key)


def _missing_required_names(required: object, present: dict | set) -> list[str]:
    if not isinstance(required, list):
        return []
    return sorted(name for name in required if isinstance(name, str) and name and name not in present)


def drift_flag(flag_id: str, severity: str, summary: str, detected_at: str) -> dict[str, str]:
    return {"id": flag_id, "severity": severity, "summary": summary, "detected_at": detected_at}


def _entrypoint_flags(repo_record: dict[str, object], policy: dict[str, object], detected_at: str):
    required = policy.get("required_stage_entrypoints", [])
    missing = _missing_required_names(required, _gate_entrypoints(repo_record))
    if missing:
        yield drift_flag(
            "missing-stage-entrypoints", "high",
            "missing required stage entrypoints: " + ", ".join(missing), detected_at,
        )
    if policy.get("require_commit_msg_policy", False) and not isinstance(repo_record.get("commit_msg_policy"), dict):
        yield drift_flag("missing-commit-msg-policy", "medium", "commit message policy state is missing", detected_at)


def _ownership_flags(repo_record: dict[str, object], policy: dict[str, object], stage_entries, detected_at: str):
    present = {entry.get("gate_id") for entry in stage_entries if isinstance(entry, dict)}
    missing = _missing_required_names(policy.get("required_gate_categories", []), present)
    if missing:
        yield drift_flag(
            "missing-gate-categories", "high",
            "missing required gate categories: " + ", ".join(missing), detected_at,
        )
    frameworks = repo_record.get("frameworks_present", [])
    if isinstance(frameworks, list) and len(frameworks) > 1:
        yield drift_flag("mixed-framework-signals", "medium", "multiple hook framework markers are active", detected_at)


def build_drift_flags(repo_record: dict[str, object], policy: dict[str, object],
                      stage_entries: list[dict[str, object]], detected_at: str) -> list[dict[str, str]]:
    return [
        *_entrypoint_flags(repo_record, policy, detected_at),
        *_ownership_flags(repo_record, policy, stage_entries, detected_at),
    ]


def framework_names(repo_record: dict[str, object]) -> list[str]:
    frameworks = repo_record.get("frameworks_present", [])
    return [item for item in frameworks if isinstance(item, str)] if isinstance(frameworks, list) else []


def _digest_requirements(policy: dict[str, object]) -> dict[str, object]:
    return {
        "required_gate_categories": policy.get("required_gate_categories", list(REQUIRED_GATE_IDS)),
        "required_stage_entrypoints": policy.get("required_stage_entrypoints", []),
        "require_commit_msg_policy": policy.get("require_commit_msg_policy", False),
    }


def build_digest_context(repo_record: dict[str, object], ownership: dict[str, object],
                         policy: dict[str, object]) -> dict[str, object]:
    profile = repo_record.get("profile_type")
    return {
        "repo_name": repo_record.get("repo_name"),
        "repo_path": repo_record.get("repo_path"),
        "profile_type": profile,
        "frameworks_present": sorted(framework_names(repo_record)),
        "gate_entrypoints": _gate_entrypoints(repo_record),
        "commit_msg_policy": repo_record.get("commit_msg_policy"),
        "ownership": sorted(_owners_for_profile(ownership, profile), key=_owner_sort_key),
        **_digest_requirements(policy),
    }


def stable_digest(payload: object) -> str:
    packed = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(packed).hexdigest()


def compute_repo_digest(repo_record: dict[str, object], ownership: dict[str, object],
                        policy: dict[str, object]) -> str:
    return stable_digest(build_digest_context(repo_record, ownership, policy))
