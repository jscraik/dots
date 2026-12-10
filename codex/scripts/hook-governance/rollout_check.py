"""Evaluate cross-repo hook-governance rollout readiness and recovery SLOs."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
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


DEFAULT_REQUIRED_GATE_IDS = (
    "docstrings",
    "lint",
    "typecheck",
    "spelling",
    "unit",
    "formatting",
)
PROFILE_TO_WAVE = {
    "standard-prek-wrapper": "wave-1",
    "mixed-framework-transitional": "wave-2",
    "repo-specific-exception": "wave-3",
}


class RolloutCheckError(ValueError):
    """Raised when rollout check inputs are invalid."""


def load_structured_file(path: Path) -> object:
    raw_text = _fixture_resource(path).read_text(encoding="utf-8")
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError:
        if yaml is not None:
            return yaml.safe_load(raw_text)
    raise RolloutCheckError(f"unable to parse structured file '{path}' as JSON or YAML")


def parse_rfc3339_utc(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def utc_now_rfc3339() -> str:
    return datetime.now(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _make_path_portable(path_str: str) -> str:
    """Convert absolute paths to portable relative form by removing user-specific prefixes."""
    path_obj = Path(path_str)
    try:
        return str(path_obj.relative_to(Path.cwd()))
    except ValueError:
        pass
    parts = path_obj.parts
    if len(parts) > 3 and parts[0] == "/" and parts[1] in ("Users", "home"):
        for index, part in enumerate(parts):
            if part in ("dev", "projects", "repos", "workspace"):
                return str(Path(*parts[index:]))
    return str(path_obj)


def _extract_gate_ids(stages: object) -> set[str]:
    if not isinstance(stages, list):
        return set()
    gate_ids: set[str] = set()
    for stage in stages:
        if not isinstance(stage, dict):
            continue
        gate_id = stage.get("gate_id")
        if isinstance(gate_id, str) and gate_id:
            gate_ids.add(gate_id)
    return gate_ids


def _repo_fields(repo: dict[str, object]) -> tuple[str, Path, str]:
    name, path, profile = (repo.get(key) for key in ("repo_name", "repo_path", "profile_type"))
    if not isinstance(name, str) or not name:
        raise RolloutCheckError("inventory repository is missing repo_name")
    if not isinstance(path, str) or not path:
        raise RolloutCheckError(f"inventory repository '{name}' is missing repo_path")
    if not isinstance(profile, str) or not profile:
        profile = "repo-specific-exception"
    return name, Path(path), profile


def _read_conformance(name: str, path: Path) -> tuple[dict | None, list[str]]:
    if not path.is_file():
        return None, [f"repo '{name}' missing conformance artifact: {path}"]
    try:
        artifact = load_structured_file(path)
    except RolloutCheckError as exc:
        return None, [f"repo '{name}' artifact parse error: {exc}"]
    if not isinstance(artifact, dict):
        return None, [f"repo '{name}' artifact must be a JSON object"]
    schema = artifact.get("schema_version")
    if schema != "hook-conformance.v1":
        error = f"repo '{name}' artifact schema_version must be 'hook-conformance.v1' (found '{schema}')"
        return None, [error]
    return artifact, []


def _artifact_issues(name: str, artifact: dict, required: tuple[str, ...]) -> list[str]:
    issues: list[str] = []
    freshness = artifact.get("freshness_status")
    if freshness != "fresh":
        issues.append(f"repo '{name}' artifact freshness_status must be 'fresh' (found '{freshness}')")
    present = _extract_gate_ids(artifact.get("stages"))
    issues.extend(f"repo '{name}' missing required gate category '{gate}' in conformance stages"
                  for gate in required if gate not in present)
    return issues


def _flag_age(detected: object, now: datetime) -> tuple[float | None, str | None]:
    if not isinstance(detected, str) or not detected:
        return None, "is missing detected_at"
    try:
        detected_at = parse_rfc3339_utc(detected)
    except ValueError:
        return None, "detected_at is not RFC3339 UTC"
    return (now - detected_at).total_seconds() / 3600.0, None


def _assess_drift(name: str, flag: dict, slo: int, now: datetime) -> tuple[bool, str]:
    flag_id = flag.get("id")
    if not isinstance(flag_id, str) or not flag_id:
        flag_id = "unknown-flag"
    age, reason = _flag_age(flag.get("detected_at"), now)
    label = f"high-severity drift flag '{flag_id}'"
    if age is None:
        return True, f"repo '{name}' {label} {reason}"
    if age > float(slo):
        return True, f"repo '{name}' recovery SLO exceeded for {label} (age={age:.1f}h > {slo}h)"
    return False, f"repo '{name}' {label} is within recovery SLO window (age={age:.1f}h <= {slo}h)"


def _drift_messages(name: str, flags: object, slo: int, now: datetime):
    if not isinstance(flags, list):
        return
    for flag in flags:
        if isinstance(flag, dict) and flag.get("severity") == "high":
            yield _assess_drift(name, flag, slo, now)


def _repo_summary(name: str, path: Path, profile: str, artifact_path: Path,
                  issues: list[str], warnings: list[str]) -> dict[str, object]:
    return {
        "repo_name": name,
        "repo_path": _make_path_portable(str(path)),
        "profile_type": profile,
        "rollout_wave": PROFILE_TO_WAVE.get(profile, "wave-unclassified"),
        "artifact_path": _make_path_portable(str(artifact_path)),
        "status": "fail" if issues else "pass",
        "issues": issues,
        "warnings": warnings,
    }


def _evaluate_repo(repo: dict[str, object], required_gate_ids: tuple[str, ...],
                   recovery_slo_hours: int, now: datetime) -> dict[str, object]:
    name, path, profile = _repo_fields(repo)
    artifact_path = path / ".codex" / "hook-conformance.json"
    artifact, issues = _read_conformance(name, artifact_path)
    warnings: list[str] = []
    if artifact is not None:
        issues.extend(_artifact_issues(name, artifact, required_gate_ids))
        for blocking, message in _drift_messages(name, artifact.get("drift_flags", []), recovery_slo_hours, now):
            (issues if blocking else warnings).append(message)
    return _repo_summary(name, path, profile, artifact_path, issues, warnings)


def _inventory_repositories(path: Path) -> list:
    inventory = load_structured_file(path)
    if not isinstance(inventory, dict):
        raise RolloutCheckError("inventory payload must be an object")
    repositories = inventory.get("repositories")
    if not isinstance(repositories, list):
        raise RolloutCheckError("inventory.repositories must be a list")
    return repositories


def _rollout_time(now_rfc3339: str | None) -> datetime:
    if not now_rfc3339:
        return datetime.now(UTC).replace(microsecond=0)
    try:
        return parse_rfc3339_utc(now_rfc3339)
    except ValueError as exc:
        raise RolloutCheckError("now_rfc3339 must be RFC3339 UTC") from exc


def _summarize_repositories(repositories: list, gates: tuple[str, ...], slo: int, now: datetime):
    summaries, issues, warnings = [], [], []
    for repo in repositories:
        if not isinstance(repo, dict):
            continue
        summary = _evaluate_repo(repo, gates, slo, now)
        summaries.append(summary)
        issues.extend(summary["issues"])
        warnings.extend(summary["warnings"])
    summaries.sort(key=lambda item: str(item["repo_name"]))
    return summaries, issues, warnings


def _rollout_report(path: Path, gates: tuple[str, ...], slo: int, now: datetime, summaries) -> dict[str, object]:
    repositories, issues, warnings = summaries
    return {
        "schema_version": "hook-rollout-check.v1",
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "inventory_path": _make_path_portable(str(path)),
        "recovery_slo_hours": slo,
        "required_gate_ids": list(gates),
        "overall_ok": not issues,
        "repositories": repositories,
        "blocking_issues": issues,
        "warnings": warnings,
    }


def evaluate_rollout(inventory_path: Path, required_gate_ids: tuple[str, ...],
                     recovery_slo_hours: int, now_rfc3339: str | None = None) -> dict[str, object]:
    if recovery_slo_hours <= 0:
        raise RolloutCheckError("recovery_slo_hours must be greater than zero")
    repositories = _inventory_repositories(inventory_path)
    now = _rollout_time(now_rfc3339)
    summaries = _summarize_repositories(repositories, required_gate_ids, recovery_slo_hours, now)
    return _rollout_report(inventory_path, required_gate_ids, recovery_slo_hours, now, summaries)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--inventory",
        type=Path,
        default=Path("docs/hooks-governance/repo-profile-matrix.json"),
    )
    parser.add_argument("--recovery-slo-hours", type=int, default=24)
    parser.add_argument(
        "--required-gates",
        default=",".join(DEFAULT_REQUIRED_GATE_IDS),
        help="comma-separated gate ids",
    )
    parser.add_argument("--out", type=Path)
    return _fixture_args(parser.parse_args())


def _required_gates_from_arg(raw: str) -> tuple[str, ...]:
    gates = tuple(item.strip() for item in raw.split(",") if item.strip())
    if not gates:
        raise RolloutCheckError("--required-gates must include at least one gate id")
    return gates


def main() -> int:
    args = parse_args()
    try:
        result = evaluate_rollout(
            inventory_path=args.inventory.resolve(),
            required_gate_ids=_required_gates_from_arg(args.required_gates),
            recovery_slo_hours=args.recovery_slo_hours,
        )
    except (RolloutCheckError, FileNotFoundError) as exc:
        print(f"[rollout_check] {exc}")
        return 1
    return print_rollout(result, args.out)


def print_rollout(result: dict[str, object], out: Path | None) -> int:
    content = json.dumps(result, indent=2, sort_keys=True)
    if out is not None:
        _fixture_scope().output(out.parent).mkdir(parents=True, exist_ok=True)
        _fixture_scope().output(out).write_text(content + "\n", encoding="utf-8")
    else:
        print(content)
    if not result["overall_ok"]:
        for issue in result["blocking_issues"]:
            print(f"[rollout_check] {issue}")
        return 1
    print("[rollout_check] OK")
    return 0


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
