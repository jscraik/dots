"""Validate Codex subagent artifact contracts and optional produced artifacts."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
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


SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_ROOT = _fixture_scope().SCOPE.policy_source_root(SCRIPT_DIR.parent)
REQUIRED_TEMPLATES = {
    "review_artifact": ("WROTE: <artifact_path>", "Accountability Receipt"),
    "blocker_artifact": ("STATUS: blocked_runtime", "coordinator_next_step"),
    "coordinator_ledger": ("Agent Accounting", "Positive Performance"),
}
REQUIRED_FIXTURES = {
    "agent-native-gap",
    "dirty-worktree-validation",
    "good-reviewer",
    "introduced-regression",
    "local-memory-cli-unavailable",
    "missing-artifact-path",
    "overconfident-reviewer",
}
REQUIRED_MANIFEST_FIELDS = {
    "schema_version",
    "run_id",
    "agent_role",
    "status",
    "repo",
    "task",
    "inputs",
    "outputs",
    "provenance",
    "accountability",
}
REQUIRED_ARTIFACT_PHRASES = (
    "Accountability Receipt",
    "blocked_reason",
    "coverage_gaps",
    "manifest_path",
    "validation_evidence",
)
REQUIRED_RECEIPT_FIELDS = {
    "artifact_paths",
    "blocked_reason",
    "coverage_gaps",
    "failures_or_blockers",
    "findings",
    "improvement_opportunities",
    "manifest_path",
    "next_action",
    "status",
    "strengths",
    "validation_evidence",
}
PLACEHOLDER_VALUES = {
    "",
    "<artifact_path>",
    "<manifest_path>",
    "<status>",
    "n/a",
    "tbd",
    "todo",
    "unknown",
}
BLOCKER_STATUSES = {
    "STATUS: blocked_runtime",
    "STATUS: blocked_missing_artifact",
    "STATUS: blocked_validation",
    "STATUS: blocked_local_memory_cli",
}
BLOCKER_STATUS_PATTERN = re.compile(
    "^STATUS:\\s+(?:complete|blocked_(?:runtime|missing_artifact|validation|local_memory_cli))\\s*$",
    re.MULTILINE,
)


def load_json(path: Path) -> tuple[object | None, list[str]]:
    """Load JSON and return validation errors instead of raising."""
    try:
        return (json.loads(_fixture_resource(path).read_text(encoding="utf-8")), [])
    except (OSError, json.JSONDecodeError) as exc:
        return (None, [f"{path}: unreadable JSON ({exc})"])


def validate_templates(root: Path) -> list[str]:
    errors: list[str] = []
    for name, phrases in REQUIRED_TEMPLATES.items():
        template_path = Path("agents/templates") / (name.replace("_", "-") + ".md")
        path = root / template_path
        if not path.is_file():
            errors.append(f"{template_path}: template does not exist")
            continue
        text = _fixture_resource(path).read_text(encoding="utf-8")
        errors.extend(f"{template_path}: missing required phrase {phrase!r}" for phrase in phrases if phrase not in text)
    return errors


def validate_audit_statuses(policy_path: Path, statuses: set[str]) -> list[str]:
    if not policy_path.is_file():
        return [f"{policy_path}: missing audit trail policy"]
    policy_text = _fixture_resource(policy_path).read_text(encoding="utf-8")
    errors: list[str] = []
    missing = sorted(status for status in statuses if status not in policy_text)
    if missing:
        errors.append(f"{policy_path}: missing manifest status values {missing}")
    if "failed_artifact_verification" in policy_text:
        errors.append(f"{policy_path}: uses deprecated failed_artifact_verification; use failed_artifact_validation")
    return errors


def validate_manifest_schema(root: Path) -> list[str]:
    schema_path = root / "agents" / "schemas" / "agent-run-manifest.schema.json"
    schema, errors = load_json(schema_path)
    if not isinstance(schema, dict):
        return errors or [f"{schema_path}: must be a JSON object"]
    missing = sorted(REQUIRED_MANIFEST_FIELDS - set(schema.get("required", [])))
    if missing:
        errors.append(f"{schema_path}: manifest schema missing required fields {missing}")
    statuses = set(schema.get("properties", {}).get("status", {}).get("enum", []))
    policy_path = root / "instructions" / "agents" / "09-audit-trail-policy.md"
    return errors + validate_audit_statuses(policy_path, statuses)


def fixture_field_errors(path: Path, index: int, fixture: object) -> list[str]:
    if not isinstance(fixture, dict):
        return [f"{path}: fixture {index} must be an object"]
    fields = ("id", "purpose", "expected_agent_behavior", "grader_signal")
    return [f"{path}: fixture {index}.{key} must be non-empty" for key in fields
            if not isinstance(fixture.get(key), str) or not fixture[key].strip()]


def validate_quality_fixtures(root: Path) -> list[str]:
    evals_path = root / "agents" / "evals" / "subagent-artifact-quality.json"
    evals, errors = load_json(evals_path)
    if not isinstance(evals, dict):
        return errors or [f"{evals_path}: must be a JSON object"]
    fixtures = evals.get("fixtures")
    if not isinstance(fixtures, list):
        return [f"{evals_path}: fixtures must be a list"]
    fixture_ids = {fixture.get("id") for fixture in fixtures if isinstance(fixture, dict)}
    missing_fixtures = sorted(REQUIRED_FIXTURES - fixture_ids)
    if missing_fixtures:
        errors.append(f"{evals_path}: missing fixtures {missing_fixtures}")
    for index, fixture in enumerate(fixtures):
        errors.extend(fixture_field_errors(evals_path, index, fixture))
    return errors


def validate_contract(root: Path) -> list[str]:
    """Validate retained coordinator templates, historical schema and fixtures."""
    return validate_templates(root) + validate_manifest_schema(root) + validate_quality_fixtures(root)


RECEIPT_KEY = re.compile("^\\s*(?:-\\s*)?([A-Za-z_][A-Za-z0-9_]*):\\s*(.*)$")


def receipt_values(lines: list[str]) -> dict[str, str]:
    fields: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in lines:
        match = RECEIPT_KEY.match(line)
        if match and match.group(1) in REQUIRED_RECEIPT_FIELDS:
            current = [match.group(2).strip()]
            fields[match.group(1)] = current
        elif current is not None:
            current.append(line.strip())
    return {key: "\n".join(part for part in parts if part).strip() for key, parts in fields.items()}


def extract_accountability_receipt(text: str) -> dict[str, str]:
    """Extract simple key/value fields from the Accountability Receipt section."""
    match = re.search(
        "^## Accountability Receipt\\s*$([\\s\\S]*?)(?=^##\\s|^WROTE:|\\Z)",
        text,
        re.MULTILINE,
    )
    return receipt_values(match.group(1).splitlines()) if match else {}


def validate_accountability_receipt(path: Path, text: str) -> list[str]:
    """Validate produced artifacts include usable accountability receipt fields."""
    return receipt_field_errors(path, extract_accountability_receipt(text))


def receipt_field_errors(path: Path, fields: dict[str, str]) -> list[str]:
    if not fields:
        return [f"{path}: missing Accountability Receipt section"]
    errors: list[str] = []
    missing_fields = sorted(REQUIRED_RECEIPT_FIELDS - set(fields))
    if missing_fields:
        errors.append(f"{path}: Accountability Receipt missing fields {missing_fields}")
    errors.extend(f"{path}: Accountability Receipt field {field} is empty or placeholder"
                  for field in sorted(REQUIRED_RECEIPT_FIELDS & set(fields))
                  if fields[field].strip().lower() in PLACEHOLDER_VALUES)
    return errors


def validate_manifest_path(manifest: str, root: Path) -> bool:
    """Inspect a nonempty regular manifest without following child symlinks."""
    relative = Path(manifest)
    if relative.is_absolute() or ".." in relative.parts or (not relative.parts):
        return False
    descriptors: list[int] = []
    try:
        metadata = inspect_manifest(root, relative, descriptors)
        return stat.S_ISREG(metadata.st_mode) and metadata.st_size > 0
    except (OSError, ValueError):
        return False
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def track_descriptor(descriptors: list[int], path: Path | str, flags: int, **kwargs) -> int:
    descriptor = _fixture_resource(os).open(path, flags, **kwargs)
    descriptors.append(descriptor)
    return descriptor


def inspect_manifest(root: Path, relative: Path, descriptors: list[int]) -> os.stat_result:
    # Walk relative to open directories so the leaf cannot follow a replaced path alias.
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = track_descriptor(descriptors, root, directory_flags)
    for component in relative.parts[:-1]:
        directory = track_descriptor(descriptors, component, directory_flags, dir_fd=directory)
    leaf_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    leaf = track_descriptor(descriptors, relative.parts[-1], leaf_flags, dir_fd=directory)
    return os.fstat(leaf)


def artifact_text_errors(path: Path, text: str) -> list[str]:
    errors: list[str] = []
    if "WROTE:" not in text:
        errors.append(f"{path}: missing WROTE status line")
    if re.search("^STATUS:", text, re.MULTILINE) and not BLOCKER_STATUS_PATTERN.search(text):
        errors.append(f"{path}: blocker status must be an exact STATUS line")
    errors.extend(f"{path}: missing required phrase {phrase!r}"
                  for phrase in REQUIRED_ARTIFACT_PHRASES if phrase not in text)
    return errors


def manifest_path_errors(path: Path, manifest: str, root: Path) -> list[str]:
    if not manifest or manifest.lower() in PLACEHOLDER_VALUES or validate_manifest_path(manifest, root):
        return []
    return [
        f"{path}: manifest_path must name a non-empty file of regular type "
        "relative to the validation root, without traversal or symlinks"
    ]


def validate_artifact(path: Path, root: Path = DEFAULT_ROOT) -> list[str]:
    """Validate a produced Markdown artifact against the accountability contract."""
    if not path.is_file():
        return [f"{path}: artifact does not exist"]
    text = _fixture_resource(path).read_text(encoding="utf-8")
    if not text.strip():
        return [f"{path}: artifact is empty"]
    errors = artifact_text_errors(path, text)
    fields = extract_accountability_receipt(text)
    errors.extend(receipt_field_errors(path, fields))
    errors.extend(manifest_path_errors(path, fields.get("manifest_path", ""), root))
    if "file:line" in text and "Evidence" not in text:
        errors.append(f"{path}: placeholder file:line appears without evidence section")
    return errors


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", default=str(DEFAULT_ROOT), help="Codex subtree root path"
    )
    parser.add_argument(
        "artifacts", nargs="*", help="Optional produced artifact paths to validate"
    )
    return _fixture_args(parser.parse_args())


def print_result(errors: list[str]) -> int:
    if errors:
        print("[validate-agent-artifacts] validation failed:")
        for error in errors:
            print(f"  - {error}")
        return 1
    print("[validate-agent-artifacts] OK: subagent artifact contract is explicit")
    return 0


def main() -> int:
    args = parse_args()
    root = Path(args.root).expanduser().resolve()
    errors = validate_contract(root)
    for artifact in args.artifacts:
        errors.extend(validate_artifact(root / artifact, root))
    return print_result(errors)


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
