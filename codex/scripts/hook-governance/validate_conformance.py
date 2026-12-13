"""Validate per-repo hook conformance artifacts."""

from __future__ import annotations

import argparse
import importlib.util
import json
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


class ConformanceValidationError(ValueError):
    """Raised when conformance artifacts fail contract validation."""


def _load_generate_module():
    module_path = Path(__file__).resolve().parent / "generate_conformance.py"
    spec = importlib.util.spec_from_file_location("generate_conformance", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(
            f"Unable to load conformance generator module from {module_path}"
        )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GENERATE_MODULE = _load_generate_module()


def load_json_file(path: Path) -> object:
    try:
        return json.loads(_fixture_resource(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConformanceValidationError(
            f"unable to parse JSON payload '{path}': {exc}"
        ) from exc


def expected_schema_version(schema: dict[str, object]) -> str:
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        return "hook-conformance.v1"
    schema_version = properties.get("schema_version", {})
    if not isinstance(schema_version, dict):
        return "hook-conformance.v1"
    const_value = schema_version.get("const")
    if isinstance(const_value, str) and const_value:
        return const_value
    return "hook-conformance.v1"


def _is_non_empty_string(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


STAGE_TEXT_FIELDS = ("stage", "gate_id", "owner_layer", "command", "severity_mode", "scope")
FLAG_FIELDS = ("id", "severity", "summary", "detected_at")
DECISION_TEXT_FIELDS = (
    "decision_id", "event_type", "trigger_command", "winner_source_path",
    "winning_gate_id", "winning_owner_layer",
)
DECISION_COUNT_FIELDS = ("candidate_result_count", "suppressed_reason_count")
ARTIFACT_ARRAYS = ("stages", "drift_flags", "arbitration_decisions")
ARTIFACT_TIMESTAMPS = ("artifact_generated_at", "evaluated_at")
ARTIFACT_TEXT = ("repo_path", "profile", "hook_config_digest", "evaluated_hook_config_digest")
ARTIFACT_FIELDS = (
    "schema_version", *ARTIFACT_TIMESTAMPS, "repo_path", "profile", "frameworks_active",
    "hook_config_digest", "evaluated_hook_config_digest", *ARTIFACT_ARRAYS, "freshness_status",
)


def missing_fields(label: str, payload: dict, fields: tuple[str, ...]) -> list[str]:
    return [f"{label} missing required field '{name}'" for name in fields if name not in payload]


def nonempty_fields(label: str, payload: dict, fields: tuple[str, ...]) -> list[str]:
    return [f"{label}.{name} must be a non-empty string" for name in fields
            if name in payload and not _is_non_empty_string(payload[name])]


def validate_stage_shape(stage: object, index: int, errors: list[str]) -> None:
    label = f"stages[{index}]"
    if not isinstance(stage, dict):
        errors.append(f"{label} must be an object")
        return
    errors.extend(missing_fields(label, stage, (*STAGE_TEXT_FIELDS, "timeout_seconds")))
    if "timeout_seconds" in stage and not isinstance(stage["timeout_seconds"], int):
        errors.append(f"{label}.timeout_seconds must be an integer")
    errors.extend(nonempty_fields(label, stage, STAGE_TEXT_FIELDS))


def is_rfc3339(value: str) -> bool:
    try:
        GENERATE_MODULE.parse_rfc3339_utc(value)
    except ValueError:
        return False
    return True


def validate_drift_flag_shape(flag: object, index: int, errors: list[str]) -> None:
    label = f"drift_flags[{index}]"
    if not isinstance(flag, dict):
        errors.append(f"{label} must be an object")
        return
    errors.extend(missing_fields(label, flag, FLAG_FIELDS))
    errors.extend(nonempty_fields(label, flag, FLAG_FIELDS))
    if "severity" in flag and flag.get("severity") not in {"low", "medium", "high"}:
        errors.append(f"{label}.severity must be one of low|medium|high")
    if "detected_at" in flag and _is_non_empty_string(flag.get("detected_at")) and not is_rfc3339(flag["detected_at"]):
        errors.append(f"{label}.detected_at must be RFC3339 UTC")


def validate_arbitration_decision_shape(decision: object, index: int, errors: list[str]) -> None:
    label = f"arbitration_decisions[{index}]"
    if not isinstance(decision, dict):
        errors.append(f"{label} must be an object")
        return
    errors.extend(missing_fields(label, decision, (*DECISION_TEXT_FIELDS, *DECISION_COUNT_FIELDS)))
    errors.extend(f"{label}.{name} must be a string" for name in DECISION_TEXT_FIELDS
                  if name in decision and not isinstance(decision[name], str))
    errors.extend(f"{label}.{name} must be an integer" for name in DECISION_COUNT_FIELDS
                  if name in decision and not isinstance(decision[name], int))


def artifact_header_errors(label: str, artifact: dict, expected_version: str) -> list[str]:
    errors = missing_fields(label, artifact, ARTIFACT_FIELDS)
    version = artifact.get("schema_version")
    if version != expected_version:
        errors.append(f"{label} schema_version='{version}' does not match expected '{expected_version}'")
    for name in ARTIFACT_TIMESTAMPS:
        value = artifact.get(name)
        if not _is_non_empty_string(value):
            errors.append(f"{label} field '{name}' must be a non-empty string")
        elif not is_rfc3339(value):
            errors.append(f"{label} field '{name}' must be RFC3339 UTC")
    errors.extend(f"{label} field '{name}' must be a non-empty string" for name in ARTIFACT_TEXT
                  if not _is_non_empty_string(artifact.get(name)))
    return errors


def validate_artifact_array(label: str, artifact: dict, field: str, validate, errors: list[str]) -> None:
    items = artifact.get(field)
    if not isinstance(items, list):
        errors.append(f"{label} field '{field}' must be an array")
        return
    for index, item in enumerate(items):
        validate(item, index, errors)


def validate_artifact_shape(artifact: object, expected_version: str, artifact_path: Path) -> list[str]:
    label = f"artifact '{artifact_path}'"
    if not isinstance(artifact, dict):
        return [f"{label} must be a JSON object"]
    errors = artifact_header_errors(label, artifact, expected_version)
    frameworks = artifact.get("frameworks_active")
    if not isinstance(frameworks, list) or not all(isinstance(item, str) for item in frameworks):
        errors.append(f"{label} field 'frameworks_active' must be a string array")
    validators = (validate_stage_shape, validate_drift_flag_shape, validate_arbitration_decision_shape)
    for field, validate in zip(ARTIFACT_ARRAYS, validators):
        validate_artifact_array(label, artifact, field, validate, errors)
    if artifact.get("freshness_status") not in {"fresh", "stale"}:
        errors.append(f"{label} field 'freshness_status' must be fresh|stale")
    return errors


def read_repositories(manifest_path: Path, workspace_root_override: str | None) -> list:
    inventory = GENERATE_MODULE.build_inventory_from_manifest(
        manifest_path=manifest_path, workspace_root_override=workspace_root_override
    )
    if not isinstance(inventory, dict):
        raise ConformanceValidationError("inventory payload must be an object")
    repositories = inventory.get("repositories", [])
    if not isinstance(repositories, list):
        raise ConformanceValidationError("inventory.repositories must be a list")
    return repositories


def read_policy(ownership_path: Path, policy_path: Path) -> tuple[dict, dict]:
    ownership = GENERATE_MODULE.load_structured_file(ownership_path)
    policy = GENERATE_MODULE.load_structured_file(policy_path)
    if not isinstance(ownership, dict):
        raise ConformanceValidationError("ownership payload must be an object")
    if not isinstance(policy, dict):
        raise ConformanceValidationError("policy payload must be an object")
    return ownership, policy


def check_freshness(artifact: dict, label: str, evaluated_digest: str) -> list[str]:
    errors: list[str] = []
    if artifact.get("evaluated_hook_config_digest") != evaluated_digest:
        errors.append(f"{label} evaluated_hook_config_digest does not match current governance digest")
    expected = GENERATE_MODULE.compute_freshness_status(
        artifact_generated_at=str(artifact.get("artifact_generated_at", "")),
        evaluated_at=str(artifact.get("evaluated_at", "")),
        hook_config_digest=str(artifact.get("hook_config_digest", "")),
        evaluated_hook_config_digest=evaluated_digest,
    )
    if (recorded := artifact.get("freshness_status")) != expected:
        errors.append(f"{label} freshness_status='{recorded}' expected '{expected}'")
    if expected == "stale":
        errors.append(f"{label} conformance artifact is stale and must be regenerated")
    return errors


def artifact_errors(repo: dict, path: Path, version: str, ownership: dict, policy: dict, label: str) -> list[str]:
    if not path.is_file():
        return [f"{label} missing conformance artifact: {path}"]
    artifact = load_json_file(path)
    errors = validate_artifact_shape(artifact, version, path)
    if isinstance(artifact, dict):
        digest = GENERATE_MODULE.compute_repo_digest(repo, ownership, policy)
        errors.extend(check_freshness(artifact, label, digest))
    return errors


def repository_errors(repo: object, version: str, ownership: dict, policy: dict) -> list[str]:
    if not isinstance(repo, dict):
        return []
    name = repo.get("repo_name")
    if not isinstance(name, str) or not name:
        return []
    path = repo.get("repo_path")
    label = f"repo '{name}'"
    if not isinstance(path, str) or not path:
        return [f"{label} is missing repo_path in inventory"]
    return artifact_errors(repo, Path(path) / ".codex" / "hook-conformance.json", version, ownership, policy, label)


def validate_conformance_artifacts(
    schema_path: Path, manifest_path: Path, ownership_path: Path, policy_path: Path,
    workspace_root_override: str | None = None,
) -> list[str]:
    schema = load_json_file(schema_path)
    if not isinstance(schema, dict):
        raise ConformanceValidationError("schema payload must be a JSON object")
    version = expected_schema_version(schema)
    repositories = read_repositories(manifest_path, workspace_root_override)
    ownership, policy = read_policy(ownership_path, policy_path)
    return [error for repo in repositories for error in repository_errors(repo, version, ownership, policy)]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--ownership", type=Path)
    parser.add_argument("--policy", type=Path)
    parser.add_argument(
        "--workspace-root",
        help="optional workspace_root override for manifest resolution",
    )
    return _fixture_args(parser.parse_args())


def validate_from_args(args: argparse.Namespace) -> list[str]:
    script_repo_root = Path(__file__).resolve().parents[2]
    docs_root = script_repo_root / "docs" / "hooks-governance"
    ownership_path = args.ownership or docs_root / "gate-ownership-matrix.yaml"
    policy_path = args.policy or docs_root / "stage-policy-matrix.yaml"
    return validate_conformance_artifacts(
        schema_path=args.schema.resolve(), manifest_path=args.manifest.resolve(),
        ownership_path=ownership_path.resolve(), policy_path=policy_path.resolve(),
        workspace_root_override=args.workspace_root,
    )


def main() -> int:
    args = parse_args()
    try:
        errors = validate_from_args(args)
    except (ConformanceValidationError, FileNotFoundError) as exc:
        print(f"[validate_conformance] {exc}")
        return 1
    if errors:
        for error in errors:
            print(f"[validate_conformance] {error}")
        return 1
    print("[validate_conformance] OK")
    return 0


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
