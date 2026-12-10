"""Summarize subagent run manifests for coordinator accountability."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass, field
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


def load_manifest(path: Path) -> tuple[dict[str, object] | None, str | None]:
    """Load one manifest and return a stable error instead of raising."""
    try:
        data = json.loads(_fixture_resource(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return (None, f"{path}: unreadable manifest ({exc})")
    if not isinstance(data, dict):
        return (None, f"{path}: manifest must be a JSON object")
    return (data, None)


@dataclass
class ManifestSummary:
    status_counts: Counter[str] = field(default_factory=Counter)
    role_counts: Counter[str] = field(default_factory=Counter)
    blocker_counts: Counter[str] = field(default_factory=Counter)
    useful_findings: list[str] = field(default_factory=list)
    good_jobs: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def accountability_items(value: object) -> list[str]:
    return [str(item) for item in value if str(item).strip()] if isinstance(value, list) else []


def record_manifest(summary: ManifestSummary, manifest: dict[str, object]) -> None:
    summary.status_counts[str(manifest.get("status") or "unknown")] += 1
    summary.role_counts[str(manifest.get("agent_role") or "unknown")] += 1
    accountability = manifest.get("accountability")
    if not isinstance(accountability, dict):
        return
    blocker = accountability.get("blocked_reason")
    if isinstance(blocker, str) and blocker.strip():
        summary.blocker_counts[blocker.strip()] += 1
    summary.good_jobs.extend(accountability_items(accountability.get("strengths")))
    summary.useful_findings.extend(accountability_items(accountability.get("findings")))


def collect_manifests(manifests: list[Path]) -> ManifestSummary:
    summary = ManifestSummary()
    for manifest_path in manifests:
        manifest, error = load_manifest(manifest_path)
        if error:
            summary.errors.append(error)
            continue
        assert manifest is not None
        record_manifest(summary, manifest)
    return summary


def count_lines(counts: Counter[str]) -> list[str]:
    return [f"- {label}: {count}" for label, count in sorted(counts.items())]


def render_summary(summary: ManifestSummary, total: int) -> str:
    lines = [
        "# Agent Artifact Summary", "", f"- Manifests: {total}", "",
        "## Status Counts", *count_lines(summary.status_counts), "",
        "## Role Counts", *count_lines(summary.role_counts), "",
        "## Blocker Counts", *(count_lines(summary.blocker_counts) or ["- None recorded."]), "",
        "## Positive Performance",
        *([f"- {item}" for item in summary.good_jobs[:20]] or ["- None recorded."]), "",
        "## Useful Findings",
        *([f"- {item}" for item in summary.useful_findings[:20]] or ["- None recorded."]), "",
    ]
    return "\n".join(lines)


def summarize(root: Path) -> tuple[str, list[str]]:
    """Return a Markdown summary and validation errors for agent run manifests."""
    manifest_root = root / "artifacts" / "agent-runs"
    manifests = sorted(_fixture_resource(manifest_root).glob("*/manifest.json"))
    if not manifests:
        return (
            "# Agent Artifact Summary\n\nNo agent run manifests found under `artifacts/agent-runs/`.\n",
            [],
        )
    summary = collect_manifests(manifests)
    return render_summary(summary, len(manifests)), summary.errors


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", default=str(DEFAULT_ROOT), help="Codex subtree root path"
    )
    parser.add_argument("--out", help="Optional Markdown output path")
    return _fixture_args(parser.parse_args())


def write_summary(root: Path, out: Path, summary: str) -> None:
    if not out.is_absolute():
        out = root / out
    _fixture_scope().output(out.parent).mkdir(parents=True, exist_ok=True)
    _fixture_scope().output(out).write_text(summary, encoding="utf-8")
    print(f"[render-agent-artifact-summary] wrote {out}")


def main() -> int:
    args = parse_args()
    root = Path(args.root).expanduser().resolve()
    summary, errors = summarize(root)
    if errors:
        print("[render-agent-artifact-summary] validation failed:")
        for error in errors:
            print(f"  - {error}")
        return 1
    if args.out:
        write_summary(root, Path(args.out), summary)
    else:
        print(summary)
    return 0


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
