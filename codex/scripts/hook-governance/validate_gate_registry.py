"""Validate the cross-repo gate registry against current Codex runtime rules."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

try:
    import yaml
except ModuleNotFoundError:
    yaml = None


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


class GateRegistryValidationError(ValueError):
    """Raised when the gate registry violates the runtime contract."""


def load_structured_file(path: Path) -> object:
    raw_text = _fixture_resource(path).read_text(encoding="utf-8")
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError:
        if yaml is not None:
            return yaml.safe_load(raw_text)
    raise GateRegistryValidationError(
        f"unable to parse structured registry file '{path}' as JSON or YAML"
    )


def contains_continue_false(value: object) -> bool:
    if isinstance(value, dict):
        if value.get("continue") is False:
            return True
        return any(contains_continue_false(item) for item in value.values())
    if isinstance(value, list):
        return any(contains_continue_false(item) for item in value)
    return False


def runtime_policy_claims_continue_false_supported(runtime_policy: str) -> bool:
    lowered = runtime_policy.lower()
    if "continue:false" not in lowered:
        return False
    unsupported_markers = ("unsupported", "must not", "do not use", "not supported")
    return not any(marker in lowered for marker in unsupported_markers)


def collect_active_profile_types(inventory: object) -> set[str]:
    if not isinstance(inventory, dict):
        return set()
    repositories = inventory.get("repositories", [])
    if not isinstance(repositories, list):
        return set()
    active_profile_types: set[str] = set()
    for repo in repositories:
        if isinstance(repo, dict):
            profile_type = repo.get("profile_type")
            if isinstance(profile_type, str) and profile_type:
                active_profile_types.add(profile_type)
    return active_profile_types


def ownership_key(entry: object) -> tuple[str, str, str]:
    if not isinstance(entry, dict):
        raise GateRegistryValidationError("ownership entries must be mappings")
    profile, stage, gate = (entry.get(key) for key in ("profile_type", "stage", "gate_id"))
    if not all(isinstance(value, str) and value for value in (profile, stage, gate)):
        raise GateRegistryValidationError(
            "ownership entries must include non-empty profile_type, stage, and gate_id"
        )
    return profile, stage, gate


def record_owner(key, seen, gates_by_profile, errors):
    profile, stage, gate = key
    if key in seen:
        errors.append(f"duplicate owner for profile_type='{profile}', stage='{stage}', gate_id='{gate}'")
    seen.add(key)
    if profile in gates_by_profile:
        gates_by_profile[profile].add(gate)


def collect_ownership(owners: list, gates_by_profile: dict[str, set[str]]) -> list[str]:
    errors: list[str] = []
    seen: set[tuple[str, str, str]] = set()
    for entry in owners:
        try:
            key = ownership_key(entry)
        except GateRegistryValidationError as error:
            errors.append(str(error))
            continue
        record_owner(key, seen, gates_by_profile, errors)
    return errors


def validate_ownership_entries(ownership: object, required_gate_categories: list[str],
                               active_profile_types: set[str]) -> list[str]:
    if not isinstance(ownership, dict):
        return ["ownership registry must be a mapping"]
    owners = ownership.get("owners", [])
    if not isinstance(owners, list):
        return ["ownership registry must define an owners list"]
    gates = {profile: set() for profile in active_profile_types}
    errors = collect_ownership(owners, gates)
    errors.extend(f"missing gate category '{gate}' for profile_type='{profile}'"
                  for profile in sorted(active_profile_types)
                  for gate in required_gate_categories if gate not in gates[profile])
    return errors


def validate_event_capabilities(policy: dict[str, object]) -> list[str]:
    errors: list[str] = []
    events = policy.get("events", {})
    if not isinstance(events, dict):
        return ["stage policy registry events must be a mapping"]
    for event_name in ("Stop", "UserPromptSubmit"):
        event_policy = events.get(event_name)
        if (
            isinstance(event_policy, dict)
            and event_policy.get("matcher_supported") is True
        ):
            errors.append(
                f"event '{event_name}' must not declare matcher support in the stage policy"
            )
    return errors


def repo_entrypoint_errors(repo: object, required: list[str], require_commit_msg: bool) -> list[str]:
    if not isinstance(repo, dict):
        return []
    name = repo.get("repo_name")
    if not isinstance(name, str) or not name:
        return []
    present = repo.get("gate_entrypoints", {})
    if not isinstance(present, dict):
        present = {}
    errors = [f"repo '{name}' missing required gate entrypoint '{entry}'"
              for entry in required if entry not in present]
    if require_commit_msg and not isinstance(repo.get("commit_msg_policy"), dict):
        errors.append(f"repo '{name}' missing commit_msg_policy state")
    return errors


def validate_repo_entrypoints(inventory: object, required_stage_entrypoints: list[str],
                              require_commit_msg_policy: bool) -> list[str]:
    if not isinstance(inventory, dict):
        return []
    repositories = inventory.get("repositories", [])
    if not isinstance(repositories, list):
        return []
    return [error for repo in repositories
            for error in repo_entrypoint_errors(repo, required_stage_entrypoints, require_commit_msg_policy)]


def read_name_list(policy: dict, key: str, item_description: str,
                   errors: list[str], *, allow_null: bool = False) -> list[str]:
    values = policy.get(key, [])
    if values is None and allow_null:
        return []
    if isinstance(values, list) and all(isinstance(item, str) and item for item in values):
        return values
    errors.append(f"stage policy registry must define {key} as a list of {item_description}")
    return []


def read_commit_msg_requirement(policy: dict, errors: list[str]) -> bool:
    value = policy.get("require_commit_msg_policy", False)
    if isinstance(value, bool):
        return value
    errors.append("stage policy registry must define require_commit_msg_policy as a boolean")
    return False


def check_pre_tool_use_policy(policy: dict) -> list[str]:
    events = policy.get("events", {})
    if isinstance(events, dict) and contains_continue_false(events.get("PreToolUse")):
        return [
            "PreToolUse blockers must not rely on continue:false; use "
            "hookSpecificOutput.permissionDecision=deny, decision=block, or exit code 2"
        ]
    return []


def validate_stage_registry(policy: object, inventory: object, ownership: object,
                            active_profile_types: set[str]) -> list[str]:
    if not isinstance(policy, dict):
        return ["stage policy registry must be a mapping"]
    errors = validate_event_capabilities(policy)
    categories = read_name_list(policy, "required_gate_categories", "gate ids", errors)
    entrypoints = read_name_list(policy, "required_stage_entrypoints", "entrypoint ids", errors, allow_null=True)
    require_commit_msg = read_commit_msg_requirement(policy, errors)
    errors.extend(validate_ownership_entries(ownership, categories, active_profile_types))
    errors.extend(validate_repo_entrypoints(inventory, entrypoints, require_commit_msg))
    errors.extend(check_pre_tool_use_policy(policy))
    return errors


def validate_gate_registry(inventory_path: Path, ownership_path: Path, policy_path: Path,
                           runtime_policy_path: Path) -> list[str]:
    inventory = load_structured_file(inventory_path)
    ownership = load_structured_file(ownership_path)
    policy = load_structured_file(policy_path)
    runtime_policy = _fixture_resource(runtime_policy_path).read_text(encoding="utf-8")
    errors: list[str] = []
    if not isinstance(inventory, dict) or inventory.get("schema_version") != 1:
        errors.append("inventory schema_version must be 1")
    profiles = collect_active_profile_types(inventory)
    errors.extend(validate_stage_registry(policy, inventory, ownership, profiles))
    if runtime_policy_claims_continue_false_supported(runtime_policy):
        errors.append("runtime policy must describe continue:false as unsupported for PreToolUse blockers")
    return errors


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", required=True, type=Path)
    parser.add_argument("--ownership", required=True, type=Path)
    parser.add_argument("--policy", required=True, type=Path)
    parser.add_argument("--runtime-policy", required=True, type=Path)
    return _fixture_args(parser.parse_args())


def main() -> int:
    args = parse_args()
    errors = validate_gate_registry(
        inventory_path=args.inventory.resolve(),
        ownership_path=args.ownership.resolve(),
        policy_path=args.policy.resolve(),
        runtime_policy_path=args.runtime_policy.resolve(),
    )
    if errors:
        for error in errors:
            print(f"[validate_gate_registry] {error}")
        return 1
    print("[validate_gate_registry] OK")
    return 0


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
