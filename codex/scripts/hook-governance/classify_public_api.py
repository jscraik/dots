"""Classify repository files into public/internal/unknown API surface."""

from __future__ import annotations

import argparse
import fnmatch
import json
import subprocess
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


DEFAULT_CLASSIFIABLE_EXTENSIONS = (".cjs", ".js", ".jsx", ".mjs", ".py", ".ts", ".tsx")


class PublicApiClassificationError(ValueError):
    """Raised when public API classification inputs are invalid."""


def load_structured_file(path: Path) -> object:
    raw_text = _fixture_resource(path).read_text(encoding="utf-8")
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError:
        if yaml is not None:
            return yaml.safe_load(raw_text)
    raise PublicApiClassificationError(
        f"unable to parse structured file '{path}' as JSON or YAML"
    )


def utc_now_rfc3339() -> str:
    return datetime.now(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def portable_path(path: Path, *, anchor: Path | None = None) -> str:
    """Render canonical paths relative to `anchor` when possible."""
    resolved_path = path.expanduser().resolve(strict=False)
    if anchor is not None:
        resolved_anchor = anchor.expanduser().resolve(strict=False)
        try:
            return resolved_path.relative_to(resolved_anchor).as_posix()
        except ValueError:
            pass
    return resolved_path.as_posix()


def _normalize_extension(value: object) -> str:
    if not isinstance(value, str):
        raise PublicApiClassificationError("classifiable_extensions entries must be strings")
    extension = value.strip()
    if not extension:
        raise PublicApiClassificationError("classifiable_extensions entries must be non-empty")
    return extension


def _normalize_extensions(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise PublicApiClassificationError("classifiable_extensions must be a list of file extensions")
    return tuple(sorted({_normalize_extension(item) for item in value}))


def _normalize_patterns(patterns: object, label: str) -> list[str]:
    if not isinstance(patterns, list) or not patterns:
        raise PublicApiClassificationError(f"{label} patterns must be a non-empty list")
    cleaned = []
    for pattern in patterns:
        if not isinstance(pattern, str) or not pattern.strip():
            raise PublicApiClassificationError(f"{label} patterns must contain non-empty strings")
        cleaned.append(pattern.strip())
    return cleaned


def _normalize_rule(entry: object, label: str) -> dict[str, object]:
    if not isinstance(entry, dict):
        raise PublicApiClassificationError(f"{label} must be an object")
    rule, kind, priority = (entry.get(key) for key in ("rule_id", "kind", "priority"))
    if not isinstance(rule, str) or not rule.strip():
        raise PublicApiClassificationError(f"{label} must include a non-empty rule_id")
    if kind not in ("public", "internal"):
        raise PublicApiClassificationError(f"{label} kind must be 'public' or 'internal'")
    if not isinstance(priority, int):
        raise PublicApiClassificationError(f"{label} priority must be an integer")
    return {"rule_id": rule.strip(), "kind": kind, "priority": priority,
            "patterns": _normalize_patterns(entry.get("patterns"), label)}


def _normalize_rules(value: object, context: str) -> list[dict[str, object]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise PublicApiClassificationError(f"{context} must be a list")
    return [_normalize_rule(entry, f"{context}[{index}]") for index, entry in enumerate(value)]


def _default_text(value: object, fallback: str) -> str:
    return value if isinstance(value, str) and value.strip() else fallback


def _normalize_repo_rules(name: object, entry: object) -> dict[str, object]:
    if not isinstance(name, str) or not name:
        raise PublicApiClassificationError("repositories keys must be non-empty strings")
    if not isinstance(entry, dict):
        raise PublicApiClassificationError(f"repositories.{name} must be an object")
    rules = _normalize_rules(entry.get("rules"), f"repositories.{name}.rules")
    extensions = entry.get("classifiable_extensions")
    return {
        "rules": rules,
        "classifiable_extensions": None if extensions is None else _normalize_extensions(extensions),
        "public_api_rule_id": _default_text(entry.get("public_api_rule_id"), f"{name}-default"),
        "public_api_rule_version": _default_text(entry.get("public_api_rule_version"), "unspecified"),
        "framework_mapping_source": _default_text(entry.get("framework_mapping_source"), "default"),
    }


def normalize_rule_config(payload: object) -> dict[str, object]:
    if not isinstance(payload, dict):
        raise PublicApiClassificationError("public-api rule source must be an object")
    default = payload.get("default_classifiable_extensions")
    extensions = DEFAULT_CLASSIFIABLE_EXTENSIONS if default is None else _normalize_extensions(default)
    rules = _normalize_rules(payload.get("default_rules"), "default_rules")
    repos = payload.get("repositories", {})
    if repos is None:
        repos = {}
    if not isinstance(repos, dict):
        raise PublicApiClassificationError("repositories must be an object")
    return {"default_classifiable_extensions": extensions, "default_rules": rules,
            "repositories": {name: _normalize_repo_rules(name, entry) for name, entry in repos.items()}}


def list_repo_files(repo_path: Path) -> list[str]:
    try:
        completed = subprocess.run(
            ["git", "ls-files"],
            cwd=repo_path,
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        raise PublicApiClassificationError(
            f"unable to list files for repo '{repo_path}': {exc.stderr.strip() or exc}"
        ) from exc
    files = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    return sorted(files)


def rule_matches(path: str, rule: dict[str, object]) -> bool:
    patterns = rule.get("patterns", [])
    if not isinstance(patterns, list):
        return False
    return any(fnmatch.fnmatch(path, pattern) for pattern in patterns)


def choose_rule(path: str, rules: list[dict[str, object]]) -> dict[str, object] | None:
    matches = [rule for rule in rules if rule_matches(path, rule)]
    if not matches:
        return None
    matches.sort(key=lambda item: (-int(item["priority"]), str(item["rule_id"])))
    return matches[0]


def is_classifiable(path: str, extensions: tuple[str, ...]) -> bool:
    lowered = path.lower()
    return any(lowered.endswith(extension) for extension in extensions)


def _repo_root(record: dict[str, object]) -> tuple[str, Path]:
    name, raw_path = record.get("repo_name"), record.get("repo_path")
    if not isinstance(name, str) or not name:
        raise PublicApiClassificationError("inventory repository is missing repo_name")
    if not isinstance(raw_path, str) or not raw_path:
        raise PublicApiClassificationError(f"inventory repo '{name}' is missing repo_path")
    path = Path(raw_path)
    if not path.is_dir():
        raise PublicApiClassificationError(f"inventory repo '{name}' path does not exist: {path}")
    return name, path


def _repo_rule_inputs(config: dict[str, object], repo: dict) -> tuple[list, tuple[str, ...]]:
    repo_rules = repo.get("rules", [])
    default_rules = config["default_rules"]
    effective = [*(default_rules if isinstance(default_rules, list) else []),
                 *(repo_rules if isinstance(repo_rules, list) else [])]
    extensions = repo.get("classifiable_extensions")
    if not isinstance(extensions, tuple):
        extensions = config["default_classifiable_extensions"]
    return effective, extensions


def _classification_header(name: str, path: Path, repo: dict, anchor: Path | None) -> dict[str, object]:
    return {
        "repo_name": name,
        "repo_path": portable_path(path, anchor=anchor),
        "public_api_rule_id": repo.get("public_api_rule_id", f"{name}-default"),
        "public_api_rule_version": repo.get("public_api_rule_version", "unspecified"),
        "framework_mapping_source": repo.get("framework_mapping_source", "default"),
        "classification_updated_at": utc_now_rfc3339(),
    }


def _classify_file(path: str, rules: list[dict[str, object]]) -> tuple[dict[str, str], bool]:
    winner = choose_rule(path, rules)
    if winner is None:
        return {"path": path, "label": "unknown-surface", "matched_rule_id": ""}, True
    return {"path": path, "label": str(winner["kind"]), "matched_rule_id": str(winner["rule_id"])}, False


def _classify_files(paths: list[str], rules: list, extensions: tuple[str, ...]) -> tuple[list[dict[str, str]], int]:
    rows = []
    unknown_count = 0
    for path in paths:
        if is_classifiable(path, extensions):
            row, unknown = _classify_file(path, rules)
            rows.append(row)
            unknown_count += int(unknown)
    rows.sort(key=lambda item: item["path"])
    return rows, unknown_count


def _classification_result(header: dict[str, object], rows: list[dict[str, str]],
                           unknown: int, error: str | None = None) -> dict[str, object]:
    return {
        **header,
        "classification_status": "error" if error is not None else "ok",
        "classification_error": "" if error is None else error,
        "classified_file_count": len(rows),
        "unknown_surface_file_count": unknown,
        "files": rows,
    }


def classify_repository(repo_record: dict[str, object], rule_config: dict[str, object],
                        *, path_anchor: Path | None) -> dict[str, object]:
    name, path = _repo_root(repo_record)
    repo = rule_config["repositories"].get(name, {})
    rules, extensions = _repo_rule_inputs(rule_config, repo)
    header = _classification_header(name, path, repo, path_anchor)
    try:
        paths = list_repo_files(path)
    except PublicApiClassificationError as exc:
        return _classification_result(header, [], 0, str(exc))
    rows, unknown = _classify_files(paths, rules, extensions)
    return _classification_result(header, rows, unknown)


def _inventory_repositories(path: Path) -> list:
    inventory = load_structured_file(path)
    if not isinstance(inventory, dict):
        raise PublicApiClassificationError("inventory must be a JSON object")
    if inventory.get("schema_version") != 1:
        raise PublicApiClassificationError("inventory schema_version must be 1")
    repositories = inventory.get("repositories", [])
    if not isinstance(repositories, list):
        raise PublicApiClassificationError("inventory.repositories must be a list")
    return repositories


def classify_public_api(inventory_path: Path, rules_path: Path) -> dict[str, object]:
    working_dir = Path.home()
    repositories = _inventory_repositories(inventory_path)
    rules = normalize_rule_config(load_structured_file(rules_path))
    classified = [classify_repository(repo, rules, path_anchor=working_dir)
                  for repo in repositories if isinstance(repo, dict)]
    classified.sort(key=lambda item: item["repo_name"])
    return {
        "schema_version": "public-api-classification.v1",
        "inventory_path": portable_path(inventory_path, anchor=working_dir),
        "rules_path": portable_path(rules_path, anchor=working_dir),
        "repositories": classified,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", required=True, type=Path)
    parser.add_argument("--rules", required=True, type=Path)
    parser.add_argument("--out", type=Path)
    return _fixture_args(parser.parse_args())


def main() -> int:
    args = parse_args()
    try:
        result = classify_public_api(
            inventory_path=args.inventory, rules_path=args.rules
        )
    except (PublicApiClassificationError, FileNotFoundError) as exc:
        print(f"[classify_public_api] {exc}")
        return 1
    emit_classification(result, args.out)
    return 0


def emit_classification(result: dict[str, object], out: Path | None) -> None:
    output = json.dumps(result, indent=2, sort_keys=True)
    if out is None:
        print(output)
    else:
        _fixture_scope().output(out.parent).mkdir(parents=True, exist_ok=True)
        _fixture_scope().output(out).write_text(output + "\n", encoding="utf-8")


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
