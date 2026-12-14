"""Refresh one PR description through the receipt-bound body-only path."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any


def _fixture_scope():
    import importlib.util
    from pathlib import Path

    directory = Path(__file__).resolve().parent
    if directory.name == "hook-governance":
        directory = directory.parent
    spec = importlib.util.spec_from_file_location(
        "dots_helper_scope", directory / "helper_fixture_scope.py"
    )
    if spec is None or spec.loader is None:
        raise RefreshBlocked("PR body helper scope is unavailable")
    scope = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scope)
    return scope


def _fixture_args(arguments):
    scope = _fixture_scope()
    scope.admit_file(__file__)
    root = arguments.repo_root.expanduser().absolute()
    with scope.SCOPE.body_repair_resources(arguments.repair):
        scope.SCOPE.require_policy_repository_path(root, root)
    # Keep the body's spelling until execute checks traversal and symlinks.
    return arguments


def _fixture_resource(value):
    return _fixture_scope().resource(value)


SERVICE = "pr-body-refresh"
SCHEMA_VERSION = "pr-body-refresh/v1"


class RefreshBlocked(RuntimeError):
    """Raised when a proposed description update does not meet its contract."""


def parse_pr_number(value: str) -> int:
    """Parse a positive pull-request number without accepting shell syntax."""
    if not value.isdecimal():
        raise ValueError("--pr must be a positive decimal pull-request number")
    number = int(value)
    if number < 1:
        raise ValueError("--pr must be a positive decimal pull-request number")
    return number


def parse_repo_slug(value: str) -> str:
    """Accept exactly one GitHub owner/name repository slug."""
    parts = value.split("/")
    if len(parts) != 2 or any(not part for part in parts):
        raise ValueError("--repo must use the owner/name form")
    if any(
        any(not (character.isalnum() or character in "-_.") for character in part)
        for part in parts
    ):
        raise ValueError("--repo may contain only owner/name characters")
    return value


def _load_body_component(filename: str) -> Any:
    helper = _fixture_scope()
    fallback = Path(helper.__file__).resolve().parents[1]
    source = helper.SCOPE.policy_source_root(fallback) / "scripts" / filename
    if source.is_symlink() or not source.is_file() or source.stat().st_nlink != 1:
        raise RefreshBlocked(f"PR body component must be a separate regular source file: {filename}")
    helper.admit_file(os.fspath(source))
    deployment = helper.SCOPE.deployment_module()
    # A validated description must use the parser from the admitted policy source.
    content = deployment.read_regular(source) if deployment is not None else source.read_bytes()
    module = ModuleType(f"dots_{source.stem}")
    exec(compile(content, str(source), "exec"), module.__dict__)
    return module


def _template_module() -> Any:
    return _load_body_component("pr_body_template.py")


def _read_markdown_lines(path: Path, unavailable_label: str) -> list[str]:
    try:
        return _fixture_resource(path).read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise RefreshBlocked(f"{unavailable_label} is unavailable: {path}: {exc}") from exc


def _required_sections(template_path: Path, sections: list[str]) -> list[str]:
    if not sections:
        raise RefreshBlocked(f"PR template has no top-level sections: {template_path}")
    return sections


def required_template_sections(template_path: Path) -> list[str]:
    lines = _read_markdown_lines(template_path, "PR template")
    return _required_sections(template_path, _template_module().section_names(lines))


def required_template_fields(template_path: Path) -> list[str]:
    lines = _read_markdown_lines(template_path, "PR template")
    return _template_module().field_names(lines)


def body_sections(body_path: Path) -> set[str]:
    body = _read_markdown_lines(body_path, "PR body file")
    return set(_template_module().section_names(body))


def missing_template_sections(template_path: Path, body_path: Path) -> list[str]:
    present = body_sections(body_path)
    return [section for section in required_template_sections(template_path) if section not in present]


def missing_template_fields(template_path: Path, body_path: Path) -> list[str]:
    template = _read_markdown_lines(template_path, "PR template")
    body = _read_markdown_lines(body_path, "PR body file")
    return _template_module().missing_fields(template, body)


def validation_command_errors(template_path: Path, body_path: Path) -> list[str]:
    required = required_template_sections(template_path)
    parser = _template_module()
    section = parser.evidence_section(required)
    if section is None:
        return []
    return parser.command_errors(_read_markdown_lines(body_path, "PR body file"), section)


def build_edit_command(pr_number: int, repo_slug: str, body_path: Path) -> list[str]:
    """Build the sole hosted mutation permitted by this helper."""
    return ["gh", "pr", "edit", str(pr_number), "--repo", repo_slug, "--body-file", str(body_path)]


def run_command(command: list[str], root: Path) -> subprocess.CompletedProcess[str]:
    """Run a fixed command with separate diagnostics and no shell."""
    return subprocess.run(command, cwd=root, text=True, capture_output=True, check=False)


def _read_result_json(
    result: subprocess.CompletedProcess[str], failed: str, invalid: str,
) -> Any:
    if result.returncode != 0:
        raise RefreshBlocked(failed)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RefreshBlocked(invalid) from exc


def receipt_for_current_pr(root: Path, pr_number: int, repo_slug: str) -> dict[str, object]:
    """Consume the passing update receipt for this exact mutation target."""
    readiness = Path(__file__).resolve().with_name("pr-readiness.py")
    if not readiness.is_file():
        raise RefreshBlocked(f"projected PR-readiness script is missing: {readiness}")
    command = [sys.executable, str(readiness), "--phase", "update", "--repo-root", str(root),
               "--check-receipt", "--expected-pr", str(pr_number), "--expected-repo", repo_slug, "--json"]
    payload = _read_result_json(run_command(command, root),
        "the current update-phase PR-readiness receipt does not pass",
        "the PR-readiness receipt did not return JSON")
    if not isinstance(payload, dict) or payload.get("status") != "pass":
        raise RefreshBlocked("the current update-phase PR-readiness receipt is not passing")
    return payload


def _repair_preflight_payload(payload: Any, pr_number: int) -> dict[str, object]:
    if not isinstance(payload, dict) or payload.get("number") != pr_number:
        raise RefreshBlocked("the pull-request head response did not match --pr")
    if str(payload.get("state", "")).upper() != "OPEN":
        raise RefreshBlocked("metadata repair requires an open pull request")
    remote_head = payload.get("headRefOid")
    if not isinstance(remote_head, str) or not remote_head:
        raise RefreshBlocked("the pull-request head response has no commit SHA")
    return {"mode": "metadata_repair", "pr": pr_number, "head_sha": remote_head, "url": payload.get("url")}


def repair_preflight_for_current_pr(root: Path, pr_number: int) -> dict[str, object]:
    """Bind body-only repair to local HEAD and the exact open hosted PR."""
    command = ["gh", "pr", "view", str(pr_number), "--json", "number,url,headRefOid,state,isDraft"]
    payload = _read_result_json(run_command(command, root),
        "the current pull-request head could not be read",
        "the pull-request head response was not JSON")
    preflight = _repair_preflight_payload(payload, pr_number)
    local = run_command(["git", "rev-parse", "HEAD"], root)
    if local.returncode != 0 or local.stdout.strip() != preflight["head_sha"]:
        raise RefreshBlocked("metadata repair requires local HEAD to match the hosted PR head")
    return preflight


def receipt_pr_number(payload: dict[str, object]) -> int:
    """Extract the current hosted PR number from a passing receipt payload."""
    lanes = payload.get("lanes")
    if not isinstance(lanes, dict):
        raise RefreshBlocked("the PR-readiness receipt has no pull-request lane")
    pull_request = lanes.get("pull_request")
    if not isinstance(pull_request, dict):
        raise RefreshBlocked("the PR-readiness receipt has no pull-request details")
    details = pull_request.get("details")
    number = details.get("number") if isinstance(details, dict) else None
    if not isinstance(number, int) or number < 1:
        raise RefreshBlocked(
            "the PR-readiness receipt has no current pull-request number"
        )
    return number


def current_repository_slug(root: Path) -> str:
    result = run_command(["gh", "repo", "view", "--json", "nameWithOwner"], root)
    payload = _read_result_json(result, "the current repository identity could not be read",
                               "the current repository identity was not JSON")
    slug = payload.get("nameWithOwner") if isinstance(payload, dict) else None
    if not isinstance(slug, str):
        raise RefreshBlocked("the current repository identity did not include nameWithOwner")
    return parse_repo_slug(slug)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pr", required=True, type=parse_pr_number)
    parser.add_argument("--repo", required=True, type=parse_repo_slug)
    parser.add_argument("--body-file", required=True, type=Path)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--repair", action="store_true",
                        help="allow only a current-head metadata repair when checks block update receipt creation")
    return _fixture_args(parser.parse_args(argv))


def repair_repository_host(pr_url: object, repo: str, pr: int) -> str:
    """Bind the extra template check and update to the host of the verified PR."""
    suffix = re.escape(f"/{repo}/pull/{pr}")
    match = re.fullmatch(r"https://([A-Za-z0-9][A-Za-z0-9.-]*)" + suffix, pr_url) if isinstance(pr_url, str) else None
    if match is None:
        raise RefreshBlocked("the hosted pull-request URL does not match the repair target")
    return match[1]


def _snapshot_module() -> Any:
    return _load_body_component("pr_body_snapshot.py")


def repository_default_tree_oid(root: Path, repo: str, host: str) -> str:
    return _snapshot_module().repository_default_tree_oid(root, repo, host, run_command, RefreshBlocked)


def require_no_template_paths(paths: list[str]) -> None:
    _snapshot_module().require_no_template_paths(paths, RefreshBlocked)


def require_no_local_template(root: Path, head_sha: object) -> None:
    _snapshot_module().require_no_local_template(root, head_sha, run_command, RefreshBlocked)


def require_no_hosted_template(root: Path, repo: str, host: str) -> None:
    tree_oid = repository_default_tree_oid(root, repo, host)
    _snapshot_module().require_no_hosted_template(root, repo, host, tree_oid, run_command, RefreshBlocked)


def _validate_template_evidence(template_path: Path, body_path: Path) -> list[str]:
    parser = _template_module()
    template = _read_markdown_lines(template_path, "PR template")
    sections = _required_sections(template_path, parser.section_names(template))
    body = _read_markdown_lines(body_path, "PR body file")
    present = set(parser.section_names(body))
    missing = [section for section in sections if section not in present]
    if missing:
        raise RefreshBlocked("PR body omits template sections: " + ", ".join(missing))
    _require_body_evidence(parser, template, body, sections)
    return sections


def _require_body_evidence(parser: Any, template: list[str], body: list[str], sections: list[str]) -> None:
    missing = parser.missing_fields(template, body)
    if missing:
        raise RefreshBlocked("PR body omits required template values: " + ", ".join(missing))
    section = parser.evidence_section(sections)
    errors = parser.command_errors(body, section) if section is not None else []
    if errors:
        raise RefreshBlocked("; ".join(errors))


def _body_update_receipt(root: Path, args: argparse.Namespace) -> dict[str, object]:
    if args.repair:
        return repair_preflight_for_current_pr(root, args.pr)
    receipt = receipt_for_current_pr(root, args.pr, args.repo)
    if receipt_pr_number(receipt) != args.pr:
        raise RefreshBlocked("--pr does not match the current receipt-bound pull request")
    return receipt


def _select_destination(root: Path, args: argparse.Namespace, receipt: dict[str, object], template: Path) -> str:
    if current_repository_slug(root) != args.repo:
        raise RefreshBlocked("--repo does not match the current repository")
    if getattr(args, "_scoped_repository", None) is not None:
        return require_scoped_repair_destination(root, args, receipt, template)
    if template.exists():
        return args.repo
    host = repair_repository_host(receipt.get("url"), args.repo, args.pr)
    require_no_local_template(root, receipt.get("head_sha"))
    require_no_hosted_template(root, args.repo, host)
    return f"{host}/{args.repo}"


def _refresh_candidate(args: argparse.Namespace, root: Path, template: Path, body: Path) -> dict[str, object]:
    sections = _snapshot_module().template_sections_for_update(
        template, body, args.repair, lambda path: _fixture_resource(path).read_text(encoding="utf-8"),
        _validate_template_evidence, RefreshBlocked)
    receipt = _body_update_receipt(root, args)
    destination = _select_destination(root, args, receipt, template)
    if hasattr(args, "_repository_identity"):
        args._repository_scope.require_policy_repository_identity(root, args._repository_identity)
    command = build_edit_command(args.pr, destination, body)
    if not args.dry_run and run_command(command, root).returncode != 0:
        raise RefreshBlocked("gh pr edit --body-file did not complete")
    return _refresh_result(args, receipt, sections)


def _refresh_result(args: argparse.Namespace, receipt: dict[str, object], sections: list[str]) -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION, "service": SERVICE, "status": "pass",
        "action": "dry_run" if args.dry_run else "updated", "pr": args.pr, "repo": args.repo,
        "mode": receipt.get("mode", "receipt_bound"), "template_sections": sections,
    }


def _execute_snapshot(args: argparse.Namespace) -> dict[str, object]:
    """Validate fixed inputs before sending the approved body file."""
    root = args.repo_root.expanduser().resolve()
    template = getattr(args, "_template_snapshot", root / _snapshot_module().template_name(args.repo))
    body = args.body_file.expanduser().resolve()
    if not body.is_file():
        raise RefreshBlocked(f"--body-file must name a regular file: {body}")
    return _refresh_candidate(args, root, template, body)


def require_scoped_repair_destination(root, args, receipt, template_path):
    if args.repo != args._scoped_repository:
        raise RefreshBlocked("The repair repository differs from the sealed grant")
    host = repair_repository_host(receipt.get("url"), args.repo, args.pr)
    if host != "github.com" or not template_path.is_file():
        raise RefreshBlocked("Scoped repair requires GitHub.com and the tracked PR template")
    ref = receipt["head_sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", ref):
        raise RefreshBlocked("Scoped repair requires the exact hosted head")
    _snapshot_module().ensure_tracked_template_matches(
        root, ref, template_path, run_command, _fixture_resource, RefreshBlocked, args.repo)
    return f"{host}/{args.repo}"


def execute(args: argparse.Namespace) -> dict[str, object]:
    scope = _fixture_scope().SCOPE
    with scope.body_repair_resources(args.repair):
        return _execute_in_scope(args, scope)


def _execute_in_scope(args: argparse.Namespace, scope) -> dict[str, object]:
    supplied = args.body_file.expanduser()
    if ".." in supplied.parts:
        raise RefreshBlocked("PR body path must not contain parent-directory traversal")
    return _snapshot_module().with_validated_inputs(
        args, supplied.absolute(), scope, lambda path: _fixture_scope().output(path),
        _execute_snapshot, RefreshBlocked)


def main(argv: list[str] | None = None) -> int:
    """Emit proof without disclosing the body or raw command output."""
    args = parse_args(argv)
    try:
        result = execute(args)
    except RefreshBlocked as exc:
        result = {"schema_version": SCHEMA_VERSION, "service": SERVICE,
                  "status": "blocked", "error": str(exc)}
        print(json.dumps(result, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
