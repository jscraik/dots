"""Evaluate docstring severity ratchet state from API classification output."""

from __future__ import annotations

import argparse
import json
import math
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


PATH_ANCHOR = Path(__file__).resolve().parents[2]
FALSE_POSITIVE_THRESHOLD = 0.05


class DocstringRatchetError(ValueError):
    """Raised when ratchet inputs are invalid."""


def load_structured_file(path: Path) -> object:
    raw_text = _fixture_resource(path).read_text(encoding="utf-8")
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError:
        if yaml is not None:
            return yaml.safe_load(raw_text)
    raise DocstringRatchetError(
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


def _normalize_false_positive_rates(value: object) -> list[float]:
    if not isinstance(value, list):
        raise DocstringRatchetError("false_positive_rate_weekly must be a list")
    rates: list[float] = []
    for entry in value:
        if isinstance(entry, (int, float)):
            rates.append(float(entry))
            continue
        raise DocstringRatchetError(
            "false_positive_rate_weekly entries must be numeric"
        )
    return rates


def _rule_ids(entries: object, invalid_message: str) -> set[str]:
    if not isinstance(entries, list):
        raise DocstringRatchetError(invalid_message)
    identifiers = (entry.get("rule_id") for entry in entries if isinstance(entry, dict))
    return {identifier for identifier in identifiers if isinstance(identifier, str) and identifier}


def _collect_rule_ids(rules_payload: object) -> set[str]:
    if not isinstance(rules_payload, dict):
        raise DocstringRatchetError("rules payload must be an object")
    allowlist = _rule_ids(rules_payload.get("default_rules", []), "rules.default_rules must be a list")
    repositories = rules_payload.get("repositories", {})
    if not isinstance(repositories, dict):
        raise DocstringRatchetError("rules.repositories must be an object")
    for repo in repositories.values():
        if isinstance(repo, dict):
            allowlist.update(_rule_ids(repo.get("rules", []), "repository rules entries must be lists"))
    if not allowlist:
        raise DocstringRatchetError("rules payload produced an empty rule_id allowlist")
    return allowlist


def _find_named_rules(candidate: Path, classification_path: Path) -> Path:
    if candidate.is_absolute() or candidate.exists():
        return candidate
    classification_relative = classification_path.parent / candidate
    if classification_relative.exists():
        return classification_relative
    home_relative = Path.home() / candidate
    return home_relative if home_relative.exists() else candidate


def _resolve_rules_path(*, classification_payload: dict[str, object], classification_path: Path,
                        explicit_rules_path: Path | None) -> Path:
    if explicit_rules_path is not None:
        return explicit_rules_path
    named = classification_payload.get("rules_path")
    if isinstance(named, str) and named:
        return _find_named_rules(Path(named), classification_path)
    candidate = classification_path.parent / "public-api-rules.yaml"
    if candidate.exists():
        return candidate
    raise DocstringRatchetError("unable to resolve rules path; pass --rules or include rules_path in classification payload")


def _repo_identity(repo: dict[str, object]) -> tuple[str, str]:
    name = repo.get("repo_name")
    path = repo.get("repo_path")
    if not isinstance(name, str) or not name:
        raise DocstringRatchetError("classification repository is missing repo_name")
    if not isinstance(path, str) or not path:
        raise DocstringRatchetError(f"classification repo '{name}' is missing repo_path")
    return name, path


def _mapping_or_empty(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _repo_measurements(name: str, metrics: dict[str, object]) -> tuple[list[float], int]:
    repositories = _mapping_or_empty(metrics.get("repositories", {}))
    measurement = _mapping_or_empty(repositories.get(name, {}))
    rates = _normalize_false_positive_rates(measurement.get("false_positive_rate_weekly", []))
    unresolved = measurement.get("unresolved_high_conf_suppressions_over_7d", 0)
    if not isinstance(unresolved, int):
        raise DocstringRatchetError("unresolved_high_conf_suppressions_over_7d must be an integer")
    return rates, unresolved


def _ratchet_reasons(rates: list[float], unresolved: int, window: int) -> list[str]:
    expected = math.ceil(window / 7)
    reasons: list[str] = []
    if len(rates) < expected:
        reasons.append(f"insufficient false-positive metrics for the full {window}-day window ({len(rates)}/{expected} weeks)")
    elif max(rates) > FALSE_POSITIVE_THRESHOLD:
        reasons.append(f"false-positive rate exceeds threshold ({max(rates):.3f} > {FALSE_POSITIVE_THRESHOLD:.3f})")
    if unresolved > 0:
        reasons.append(f"{unresolved} high-confidence suppression(s) unresolved over 7d")
    return reasons


def _file_decision(entry: object, name: str, allowlist: set[str], ready: bool) -> dict[str, object] | None:
    if not isinstance(entry, dict):
        return None
    path, label = entry.get("path"), entry.get("label")
    if not isinstance(path, str) or not path or not isinstance(label, str) or not label:
        return None
    matched = entry.get("matched_rule_id")
    rule_id = matched if isinstance(matched, str) else ""
    if rule_id and rule_id not in allowlist:
        raise DocstringRatchetError(f"classification repo '{name}' path '{path}' references unknown matched_rule_id '{rule_id}'")
    return {
        "path": path, "label": label, "matched_rule_id": rule_id,
        "severity_mode": "hard-block" if label == "public" and ready else "warning",
        "drift_flags": ["classifier-drift"] if label == "unknown-surface" else [],
    }


def _evaluate_files(name: str, payload: object, allowlist: set[str], ready: bool) -> list[dict[str, object]]:
    if not isinstance(payload, list):
        raise DocstringRatchetError(f"classification files for '{name}' must be a list")
    evaluated = [row for entry in payload if (row := _file_decision(entry, name, allowlist, ready)) is not None]
    return sorted(evaluated, key=lambda item: item["path"])


def evaluate_repo(repo_payload: dict[str, object], metrics_payload: dict[str, object],
                  rule_id_allowlist: set[str], window_days: int) -> dict[str, object]:
    name, path = _repo_identity(repo_payload)
    rates, unresolved = _repo_measurements(name, metrics_payload)
    reasons = _ratchet_reasons(rates, unresolved, window_days)
    files = _evaluate_files(name, repo_payload.get("files", []), rule_id_allowlist, not reasons)
    return {
        "repo_name": name, "repo_path": path, "ratchet_ready": not reasons,
        "ratchet_reasons": reasons, "false_positive_rate_weekly": rates,
        "unresolved_high_conf_suppressions_over_7d": unresolved, "files": files,
    }


def _read_classification(classification_path: Path, rules_path: Path | None) -> tuple[list, Path, set[str]]:
    classification = load_structured_file(classification_path)
    if not isinstance(classification, dict):
        raise DocstringRatchetError("classification payload must be an object")
    resolved_rules = _resolve_rules_path(
        classification_payload=classification, classification_path=classification_path,
        explicit_rules_path=rules_path,
    )
    allowlist = _collect_rule_ids(load_structured_file(resolved_rules))
    repositories = classification.get("repositories", [])
    if not isinstance(repositories, list):
        raise DocstringRatchetError("classification.repositories must be a list")
    return repositories, resolved_rules, allowlist


def _ratchet_report(classification_path: Path, metrics_path: Path, rules_path: Path,
                    window_days: int, evaluated: list[dict[str, object]]) -> dict[str, object]:
    return {
        "schema_version": "docstring-ratchet-evaluation.v1",
        "evaluated_at": utc_now_rfc3339(),
        "window_days": window_days,
        "classification_path": portable_path(classification_path, anchor=PATH_ANCHOR),
        "metrics_path": portable_path(metrics_path, anchor=PATH_ANCHOR),
        "rules_path": portable_path(rules_path, anchor=PATH_ANCHOR),
        "repositories": evaluated,
    }


def evaluate_docstring_ratchet(classification_path: Path, metrics_path: Path,
                               rules_path: Path | None, window_days: int) -> dict[str, object]:
    if window_days <= 0:
        raise DocstringRatchetError("--window-days must be greater than zero")
    repositories, resolved_rules, allowlist = _read_classification(classification_path, rules_path)
    metrics = load_structured_file(metrics_path)
    if not isinstance(metrics, dict):
        raise DocstringRatchetError("metrics payload must be an object")
    evaluated = [evaluate_repo(repo, metrics, allowlist, window_days)
                 for repo in repositories if isinstance(repo, dict)]
    evaluated.sort(key=lambda item: item["repo_name"])
    return _ratchet_report(classification_path, metrics_path, resolved_rules, window_days, evaluated)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--classification", type=Path, required=True,
                        help="path to public API classification JSON. Pass an explicit project-local or workspace file.")
    parser.add_argument("--metrics", type=Path, required=True,
                        help="path to docstring ratchet metrics JSON. Pass an explicit project-local or workspace file.")
    parser.add_argument("--window-days", type=int, default=14)
    parser.add_argument("--rules", type=Path,
                        help="optional path to public API rules YAML/JSON. Defaults to classification.rules_path or sibling public-api-rules.yaml.")
    parser.add_argument("--out", type=Path)
    return _fixture_args(parser.parse_args())


def emit_evaluation(result: dict[str, object], out: Path | None) -> None:
    output = json.dumps(result, indent=2, sort_keys=True)
    if out is None:
        print(output)
    else:
        _fixture_scope().output(out.parent).mkdir(parents=True, exist_ok=True)
        _fixture_scope().output(out).write_text(output + "\n", encoding="utf-8")


def main() -> int:
    args = parse_args()
    try:
        result = evaluate_docstring_ratchet(args.classification, args.metrics, args.rules, args.window_days)
    except (DocstringRatchetError, FileNotFoundError) as exc:
        print(f"[evaluate_docstring_ratchet] {exc}")
        return 1
    emit_evaluation(result, args.out)
    return 0


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
