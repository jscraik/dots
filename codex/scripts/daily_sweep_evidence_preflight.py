"""Check that daily-sweep evidence artifacts are discoverable before analysis."""

from __future__ import annotations

import argparse
import glob
import json
import os
import time
from collections.abc import Iterable
from dataclasses import dataclass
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


SCHEMA_VERSION = "daily-sweep-evidence-preflight/v1"
SERVICE = "daily_sweep_evidence_preflight"
DEFAULT_SESSION_COLLECTOR_ROOT = Path.home() / ".agents" / "session-collector"
DEFAULT_USAGE_DATA_ROOT = Path(__file__).resolve().parents[1] / "usage-data"
DEFAULT_MAX_AGE_HOURS = 36.0
SESSION_COLLECTOR_BUNDLE_GLOBS = (
    "/private/tmp/*session-collector*-bundle",
    "/tmp/*session-collector*-bundle",
)
ARTIFACT_PATTERNS = (
    "*.json",
    "*.jsonl",
    "data/**/*.json",
    "data/**/*.jsonl",
    "runtime-cards/**/*.json",
    "session-meta/**/*.json",
    "facets/**/*.json",
    "hook-warnings.jsonl",
)
ALLOWED_FILE_ROOT_NAMES = frozenset({"session-collector.json"})


@dataclass(frozen=True)
class Artifact:
    path: Path
    mtime: float


def _add_root_options(parser: argparse.ArgumentParser, usage_default: Path) -> None:
    parser.add_argument(
        "--session-collector-root", type=Path, help="session collector artifact root"
    )
    parser.add_argument(
        "--usage-data-root",
        type=Path,
        default=usage_default,
        help="Codex usage-data artifact root",
    )


def _add_timing_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--max-age-hours",
        type=float,
        default=float(os.environ.get("DAILY_SWEEP_MAX_AGE_HOURS", DEFAULT_MAX_AGE_HOURS)),
        help="maximum age for the newest artifact in each root",
    )
    parser.add_argument("--now", type=float, default=time.time(), help=argparse.SUPPRESS)


def _select_collector_root(args: argparse.Namespace) -> Path:
    if args.session_collector_root is not None:
        return args.session_collector_root
    root = os.environ.get("DAILY_SWEEP_SESSION_COLLECTOR_ROOT")
    if root:
        return Path(root)
    return discover_default_session_collector_root(
        now=args.now, max_age_hours=args.max_age_hours
    )


def parse_args() -> argparse.Namespace:
    usage_default = Path(
        os.environ.get("DAILY_SWEEP_USAGE_DATA_ROOT", str(DEFAULT_USAGE_DATA_ROOT))
    )
    parser = argparse.ArgumentParser(
        description="Assert that the daily workflow improvement sweep can discover session collector and usage-data artifacts."
    )
    _add_root_options(parser, usage_default)
    _add_timing_options(parser)
    args = _fixture_args(parser.parse_args())
    args.session_collector_root = _select_collector_root(args)
    return args


def _artifact(path: Path) -> Artifact | None:
    try:
        metadata = _fixture_resource(path).stat()
    except OSError:
        return None
    return Artifact(path=path, mtime=metadata.st_mtime)


def _bundle_paths() -> Iterable[Path]:
    for pattern in SESSION_COLLECTOR_BUNDLE_GLOBS:
        for name in _fixture_resource(glob).glob(pattern):
            path = Path(name)
            if path.is_dir() and _artifact(path) is not None:
                yield path


def _freshness(path: Path, now: float, max_age_hours: float) -> float:
    summary = summarize_root(path, now, max_age_hours)
    age = summary["latest_age_hours"]
    return float(age) if summary["status"] == "pass" and age is not None else float("inf")


def discover_default_session_collector_root(
    *, now: float | None = None, max_age_hours: float = DEFAULT_MAX_AGE_HOURS
) -> Path:
    cutoff = time.time() if now is None else now
    canonical = summarize_root(DEFAULT_SESSION_COLLECTOR_ROOT, cutoff, max_age_hours)
    if canonical["status"] == "pass":
        return DEFAULT_SESSION_COLLECTOR_ROOT
    # Rank each bundle from one observation so filtering and ordering agree.
    candidates = [(path, _freshness(path, cutoff, max_age_hours)) for path in _bundle_paths()]
    freshest, age = min(candidates, key=lambda item: item[1], default=(None, float("inf")))
    return freshest if freshest is not None and age < float("inf") else DEFAULT_SESSION_COLLECTOR_ROOT


def _file_artifacts(root: Path) -> list[Artifact]:
    if root.name not in ALLOWED_FILE_ROOT_NAMES:
        return []
    artifact = _artifact(root)
    return [artifact] if artifact is not None else []


def _directory_artifacts(root: Path) -> list[Artifact]:
    found: dict[Path, Artifact] = {}
    for pattern in ARTIFACT_PATTERNS:
        for candidate in _fixture_resource(root).glob(pattern):
            if candidate.is_file() and (artifact := _artifact(candidate)) is not None:
                found[candidate] = artifact
    return sorted(found.values(), key=lambda item: item.mtime, reverse=True)


def discover_artifacts(root: Path) -> list[Artifact]:
    if root.is_file():
        return _file_artifacts(root)
    if not root.exists() or not root.is_dir():
        return []
    return _directory_artifacts(root)


def _base_summary(root: Path, count: int) -> dict[str, object]:
    return {
        "root": str(root),
        "exists": root.exists(),
        "artifact_count": count,
        "latest_artifact": None,
        "latest_age_hours": None,
        "status": "pass",
        "reason": None,
    }


def _latest_artifact_summary(latest: Artifact, now: float, max_age_hours: float) -> dict:
    age = max(0.0, (now - latest.mtime) / 3600)
    summary = {
        "latest_artifact": str(latest.path),
        "latest_age_hours": round(age, 3),
    }
    if age > max_age_hours:
        summary.update(status="blocked", reason=f"latest artifact is older than {max_age_hours:g} hours")
    return summary


def summarize_root(root: Path, now: float, max_age_hours: float) -> dict[str, object]:
    artifacts = discover_artifacts(root)
    base = _base_summary(root, len(artifacts))
    if not root.exists() or not (root.is_dir() or root.is_file()):
        return dict(base, status="blocked", reason="artifact root missing")
    if not artifacts:
        return dict(base, status="blocked", reason="no matching artifacts found")
    return base | _latest_artifact_summary(artifacts[0], now, max_age_hours)


def blocked_reasons(summaries: Iterable[dict[str, object]]) -> list[str]:
    reasons: list[str] = []
    for summary in summaries:
        if summary.get("status") != "blocked":
            continue
        reasons.append(f"{summary.get('root')}: {summary.get('reason')}")
    return reasons


def _fingerprint(status: str, args: argparse.Namespace, reasons: list[str]) -> str:
    return "|".join(
        [
            f"session_collector_root:{args.session_collector_root}",
            f"usage_data_root:{args.usage_data_root}",
            f"status:{status}",
            *sorted(reasons),
        ]
    )


def build_payload(roots, status, args, reasons) -> dict[str, object]:
    return {
        "service": SERVICE,
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "fingerprint": _fingerprint(status, args, reasons),
        "checked_patterns": list(ARTIFACT_PATTERNS),
        "session_collector_bundle_globs": list(SESSION_COLLECTOR_BUNDLE_GLOBS),
        "max_age_hours": args.max_age_hours,
        "roots": roots,
        "blocked_reason": "; ".join(reasons) if reasons else None,
    }


def main() -> int:
    args = parse_args()
    roots = [
        summarize_root(args.session_collector_root, args.now, args.max_age_hours),
        summarize_root(args.usage_data_root, args.now, args.max_age_hours),
    ]
    reasons = blocked_reasons(roots)
    status = "blocked" if reasons else "pass"
    payload = build_payload(roots, status, args, reasons)
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 1 if status == "blocked" else 0


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
