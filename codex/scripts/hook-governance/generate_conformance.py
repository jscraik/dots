"""Generate per-repo hook conformance artifacts."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from project_metadata import write_metadata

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


class ConformanceGenerationError(ValueError):
    """Raised when conformance generation cannot complete safely."""


def _load_sibling(name: str):
    module_path = Path(__file__).resolve().parent / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load conformance dependency from {module_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


INVENTORY_MODULE = _load_sibling("inventory_repos")
CONFORMANCE_POLICY = _load_sibling("conformance_policy")
command_for_stage = CONFORMANCE_POLICY.command_for_stage
build_stage_entries = CONFORMANCE_POLICY.build_stage_entries
build_drift_flags = CONFORMANCE_POLICY.build_drift_flags
build_digest_context = CONFORMANCE_POLICY.build_digest_context
stable_digest = CONFORMANCE_POLICY.stable_digest
compute_repo_digest = CONFORMANCE_POLICY.compute_repo_digest


def load_structured_file(path: Path) -> object:
    raw_text = _fixture_resource(path).read_text(encoding="utf-8")
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError:
        if yaml is not None:
            return yaml.safe_load(raw_text)
    raise ConformanceGenerationError(
        f"unable to parse structured file '{path}' as JSON or YAML"
    )


def format_rfc3339_utc(value: datetime) -> str:
    return value.astimezone(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_rfc3339_utc(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def utc_now_rfc3339() -> str:
    return format_rfc3339_utc(datetime.now(UTC))


def compute_freshness_status(
    artifact_generated_at: str,
    evaluated_at: str,
    hook_config_digest: str,
    evaluated_hook_config_digest: str,
) -> str:
    try:
        generated = parse_rfc3339_utc(artifact_generated_at)
        evaluated = parse_rfc3339_utc(evaluated_at)
    except ValueError:
        return "stale"
    stale = evaluated - generated > timedelta(days=7) or hook_config_digest != evaluated_hook_config_digest
    return "stale" if stale else "fresh"


def _validate_repos_payload(manifest: dict[str, object]) -> tuple[list[str], list[str]]:
    repos = manifest.get("repos", {})
    if not isinstance(repos, dict):
        raise ConformanceGenerationError("repos must be an object in the manifest")
    in_scope = _repo_name_list(repos, "in_scope")
    excluded = _repo_name_list(repos, "excluded")
    overlap = sorted(set(in_scope).intersection(excluded))
    if overlap:
        raise ConformanceGenerationError(f"excluded repo '{overlap[0]}' must not appear in repos.in_scope")
    return in_scope, excluded


def _repo_name_list(repos: dict, key: str) -> list[str]:
    values = repos.get(key, [])
    if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
        raise ConformanceGenerationError(f"repos.{key} must be a list of repo names")
    return values


def _inspect_repositories(workspace: Path, in_scope: list[str]):
    present, missing = [], []
    for name in in_scope:
        path = workspace / name
        if path.is_dir():
            present.append(INVENTORY_MODULE.inventory_row(name, path))
        else:
            missing.append({"repo_name": name, "repo_path": str(path), "reason": "repo path is not present on this machine"})
            print(f"[generate_conformance] skipping absent in-scope repo '{name}': {path}")
    return present, missing


def build_inventory_from_manifest(manifest_path: Path, workspace_root_override: str | None = None) -> dict[str, object]:
    manifest = INVENTORY_MODULE.load_manifest(manifest_path)
    if workspace_root_override is not None:
        manifest["workspace_root"] = workspace_root_override
    in_scope, excluded = _validate_repos_payload(manifest)
    workspace = INVENTORY_MODULE.resolve_workspace_root(manifest_path, manifest)
    present, missing = _inspect_repositories(workspace, in_scope)
    return {
        "schema_version": 1,
        "workspace_root": str(workspace),
        "repositories": present,
        "missing_repositories": missing,
        "excluded_repositories": sorted(excluded),
    }


DECISION_TEXT_FIELDS = ("decision_id", "event_type", "trigger_command",
                        "winner_source_path", "winning_gate_id", "winning_owner_layer")
DECISION_COUNTS = ("candidate_result_count", "suppressed_reason_count")


def _decision_record(item: object) -> dict[str, object] | None:
    if not isinstance(item, dict) or not all(field in item for field in (*DECISION_TEXT_FIELDS, *DECISION_COUNTS)):
        return None
    try:
        return {
            "decision_id": str(item["decision_id"]),
            "event_type": str(item["event_type"]),
            "trigger_command": str(item["trigger_command"]),
            "candidate_result_count": int(item["candidate_result_count"]),
            "suppressed_reason_count": int(item["suppressed_reason_count"]),
            **{name: str(item[name]) for name in DECISION_TEXT_FIELDS[3:]},
        }
    except (TypeError, ValueError):
        return None


def load_arbitration_decisions(repo_path: Path) -> list[dict[str, object]]:
    path = repo_path / ".codex" / "hook-arbitration-decisions.json"
    if not path.is_file():
        return []
    try:
        payload = json.loads(_fixture_resource(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    if not isinstance(payload, list):
        return []
    return [decision for item in payload if (decision := _decision_record(item)) is not None]


def _require_repo_path(repo_record: dict[str, object]) -> Path:
    path = repo_record.get("repo_path")
    if not isinstance(path, str) or not path:
        raise ConformanceGenerationError("repo record missing repo_path")
    return Path(path)


def _artifact_fields(record: dict[str, object], ownership: dict[str, object],
                     policy: dict[str, object], path: Path, evaluated_at: str) -> dict[str, object]:
    digest = compute_repo_digest(record, ownership, policy)
    stages = build_stage_entries(record, ownership)
    flags = build_drift_flags(record, policy, stages, evaluated_at)
    decisions = load_arbitration_decisions(path)
    if not decisions:
        flags.append(CONFORMANCE_POLICY.drift_flag(
            "missing-arbitration-decisions", "low", "no arbitration decision records captured yet", evaluated_at,
        ))
    return {"hook_config_digest": digest, "evaluated_hook_config_digest": digest,
            "stages": stages, "drift_flags": flags, "arbitration_decisions": decisions}


def build_conformance_artifact(repo_record: dict[str, object], ownership: dict[str, object],
                               policy: dict[str, object], artifact_generated_at: str,
                               evaluated_at: str) -> dict[str, object]:
    path = _require_repo_path(repo_record)
    fields = _artifact_fields(repo_record, ownership, policy, path, evaluated_at)
    digest = fields["hook_config_digest"]
    freshness = compute_freshness_status(artifact_generated_at, evaluated_at, digest, digest)
    profile = repo_record.get("profile_type")
    return {
        "schema_version": "hook-conformance.v1", "artifact_generated_at": artifact_generated_at,
        "evaluated_at": evaluated_at, "repo_path": str(path),
        "profile": profile if isinstance(profile, str) and profile else "unknown",
        "frameworks_active": CONFORMANCE_POLICY.framework_names(repo_record),
        **fields, "freshness_status": freshness,
    }


def default_governance_paths(repo_root: Path) -> tuple[Path, Path]:
    docs_root = repo_root / "docs" / "hooks-governance"
    return (
        docs_root / "gate-ownership-matrix.yaml",
        docs_root / "stage-policy-matrix.yaml",
    )


def _read_conformance_repositories(manifest: Path, inventory_path: Path | None, workspace: str | None) -> list:
    inventory = (load_structured_file(inventory_path) if inventory_path is not None
                 else build_inventory_from_manifest(manifest, workspace))
    if not isinstance(inventory, dict):
        raise ConformanceGenerationError("inventory payload must be an object")
    repositories = inventory.get("repositories", [])
    if not isinstance(repositories, list):
        raise ConformanceGenerationError("inventory.repositories must be a list")
    return repositories


def _read_generation_policy(ownership_path: Path, policy_path: Path) -> tuple[dict, dict]:
    ownership = load_structured_file(ownership_path)
    policy = load_structured_file(policy_path)
    if not isinstance(ownership, dict):
        raise ConformanceGenerationError("ownership payload must be an object")
    if not isinstance(policy, dict):
        raise ConformanceGenerationError("policy payload must be an object")
    return ownership, policy


def _write_conformance(artifact: dict[str, object]) -> None:
    write_metadata(
        Path(artifact["repo_path"]), (".codex",), "hook-conformance.json",
        json.dumps(artifact, indent=2, sort_keys=True) + "\n",
    )


def _materialize_artifacts(repositories: list, ownership: dict, policy: dict,
                           generated: str, evaluated: str, out_mode: str) -> list[dict[str, object]]:
    artifacts = []
    for record in repositories:
        if not isinstance(record, dict):
            continue
        artifact = build_conformance_artifact(record, ownership, policy, generated, evaluated)
        artifacts.append(artifact)
        if out_mode == "repo-local":
            _write_conformance(artifact)
    return artifacts


def generate_conformance_artifacts(
    manifest_path: Path, ownership_path: Path, policy_path: Path, out_mode: str,
    workspace_root_override: str | None = None, inventory_path: Path | None = None,
    artifact_generated_at: str | None = None, evaluated_at: str | None = None,
) -> list[dict[str, object]]:
    if out_mode not in {"repo-local", "stdout", "verify"}:
        raise ConformanceGenerationError(f"out_mode must be one of repo-local|stdout|verify (received '{out_mode}')")
    repositories = _read_conformance_repositories(manifest_path, inventory_path, workspace_root_override)
    ownership, policy = _read_generation_policy(ownership_path, policy_path)
    evaluated = evaluated_at or utc_now_rfc3339()
    generated = artifact_generated_at or evaluated
    return _materialize_artifacts(repositories, ownership, policy, generated, evaluated, out_mode)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--inventory", type=Path)
    parser.add_argument("--ownership", type=Path)
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--out-mode", choices=("repo-local", "stdout", "verify"), default="verify")
    parser.add_argument(
        "--workspace-root",
        help="optional workspace_root override for manifest resolution",
    )
    parser.add_argument("--artifact-generated-at")
    parser.add_argument("--evaluated-at")
    return _fixture_args(parser.parse_args())


def generate_from_arguments(args: argparse.Namespace) -> list[dict[str, object]]:
    script_repo_root = Path(__file__).resolve().parents[2]
    default_ownership_path, default_policy_path = default_governance_paths(
        script_repo_root
    )
    ownership_path = args.ownership or default_ownership_path
    policy_path = args.policy or default_policy_path
    return generate_conformance_artifacts(
        manifest_path=args.manifest.resolve(),
        inventory_path=args.inventory.resolve() if args.inventory is not None else None,
        ownership_path=ownership_path.resolve(), policy_path=policy_path.resolve(),
        out_mode=args.out_mode, workspace_root_override=args.workspace_root,
        artifact_generated_at=args.artifact_generated_at, evaluated_at=args.evaluated_at,
    )


def main() -> int:
    args = parse_args()
    try:
        artifacts = generate_from_arguments(args)
    except ConformanceGenerationError as exc:
        print(f"[generate_conformance] {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001 - MIG-HELPER-1: preserve final fail-closed CLI reporting; instructions/migration-scope.md#helper-boundary-decisions
        print(f"[generate_conformance] unexpected error: {exc}")
        return 1
    if args.out_mode == "stdout":
        print(json.dumps({"artifacts": artifacts}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
