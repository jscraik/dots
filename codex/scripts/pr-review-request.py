"""Post a fixed inspection-only request after consuming its phase-bound receipt."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple, TypeGuard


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
        raise RuntimeError("PR review request scope is unavailable")
    scope = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scope)
    return scope


def _fixture_args(arguments):
    scope = _fixture_scope()
    scope.admit_file(__file__)
    root = (arguments.repo_root or Path.cwd()).expanduser().absolute()
    if GATE._scope.hosted_readiness_repository(root) is None:
        return scope.admit_file(__file__, arguments)
    GATE._scope.require_policy_repository_path(root, root)
    if arguments.receipt is not None:
        GATE._scope.require_policy_repository_path(root, arguments.receipt)
    return arguments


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


sys.path.insert(0, str(Path(__file__).resolve().parent))
SPEC = importlib.util.spec_from_file_location(
    "inspection_readiness", Path(__file__).with_name("pr-readiness.py")
)
assert SPEC and SPEC.loader
GATE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GATE)


def request_body(
    reviewer: str,
    head: str,
    clarify: bool,
    source: str | None = None,
    retry_source: str | None = None,
) -> str:
    """Use the collector's canonical request identity for every request mode."""
    return GATE.inspection_request_body(reviewer, head, clarify, source, retry_source)


def historical_full_request(body: str) -> str:
    """Retain the exact prior request identity for chronology and dedup only."""
    formal = "Publish the normal automatic review completion or a formal review on this exact head; a conversational reply alone cannot provide CodeRabbit clearance. "
    return body.replace(formal, "", 1)


def _review_component(filename: str) -> Any:
    scope = GATE._scope
    root = scope.policy_source_root(Path(__file__).resolve().parents[1])
    source = root / "scripts" / filename
    if source.is_symlink() or not source.is_file() or source.stat().st_nlink != 1:
        raise RuntimeError(f"Review evidence component must be a separate regular source: {filename}")
    path = scope.require_policy_path(source)
    deployed = scope.deployment_module()
    # Use the admitted source bytes instead of accepting a cached code object.
    content = deployed.read_regular(path) if deployed is not None else path.read_bytes()
    module = ModuleType(f"dots_{path.stem}")
    exec(compile(content, str(path), "exec"), module.__dict__)
    return module


def _coderabbit_evidence() -> Any:
    return _review_component("pr_review_coderabbit.py").CodeRabbitEvidence(
        GATE, datetime, authenticated_actor, request_body, historical_full_request,
        unedited_actor_requests, _matching_comment_url,
    )


def _codex_retry_evidence() -> Any:
    return _review_component("pr_review_codex.py").CodexRetryEvidence(
        GATE, authenticated_actor, request_body, quota_retry_body,
        unedited_actor_requests, _matching_comment_url, _comment_belongs_to_pr,
    )


def clarification_sources(entries: list[dict], source: str, head: str) -> list[dict]:
    return _coderabbit_evidence().clarification_sources(entries, source, head)


def request_bound_quota_source(entries: list[dict], source: str, head: str, actor: dict | None) -> list[dict]:
    return _coderabbit_evidence().request_bound_quota_source(entries, source, head, actor)


def retry_sources(entries: list[dict], source: str, head: str, actor: dict | None = None) -> list[dict]:
    return _coderabbit_evidence().retry_sources(entries, source, head, actor)


def selected_sources(root: Path, entries: list[dict], source: str, head: str, clarify: bool) -> list[dict]:
    return _coderabbit_evidence().selected_sources(root, entries, source, head, clarify)


def reinspection_source(
    root: Path, args: argparse.Namespace, head: str, entries: list[dict], receipt_base: tuple[str, str] | None,
) -> dict:
    return _coderabbit_evidence().reinspection_source(root, args, head, entries, receipt_base)


def authenticated_actor(root: Path) -> dict:
    """Share request actor validation with the readiness collector."""
    return GATE.authenticated_review_actor(root)


def _unedited_actor_request(entry: dict, actor: dict, prefix: str, bodies: set[str]) -> bool:
    text, url = entry.get("body"), entry.get("html_url")
    if not isinstance(text, str) or text not in bodies or not isinstance(url, str):
        return False
    if not url.casefold().startswith(prefix.casefold()) or not url[len(prefix):].isdigit():
        return False
    user = entry.get("user")
    if not isinstance(user, dict) or type(user.get("id")) is not int:
        return False
    if user["id"] != actor["id"] or user.get("login") != actor["login"]:
        return False
    created = GATE._codex_event_time(entry.get("created_at"))
    return created is not None and GATE._codex_event_time(entry.get("updated_at")) == created


def unedited_actor_requests(entries: list[dict], actor: dict, prefix: str, bodies: set[str]) -> list[dict]:
    """Require the exact request body, PR, actor and unedited timestamps."""
    return [entry for entry in entries if _unedited_actor_request(entry, actor, prefix, bodies)]


def _matching_comment_url(entry: dict, source: str) -> bool:
    url = entry.get("html_url")
    return isinstance(url, str) and url.casefold() == source.casefold()


def quota_retry_body(head: str, source: str) -> str:
    """Use the same fixed source-bound body for admission and deduplication."""
    return (
        request_body("codex", head, False)
        + f" Retry follows the authenticated service failure at {source}. This source permits only one deduplicated retry, not review clearance."
    )


def _comment_belongs_to_pr(url: object, prefix: str) -> TypeGuard[str]:
    return (isinstance(url, str) and url.casefold().startswith(prefix.casefold())
            and url[len(prefix):].isdigit())


def pending_codex_summary(body: str, head: str) -> bool:
    return _codex_retry_evidence().pending_codex_summary(body, head)


def failed_codex_activity(
    entry: dict, failure: dict, args: argparse.Namespace, head: str, request_time: datetime,
) -> bool:
    return _codex_retry_evidence().failed_codex_activity(entry, failure, args, head, request_time)


def quota_retry_source(root: Path, args: argparse.Namespace, head: str, entries: list[dict]) -> dict:
    return _codex_retry_evidence().quota_retry_source(root, args, head, entries)


class InspectionRun(NamedTuple):
    root: Path
    head: str
    receipt: Path
    consumer: argparse.Namespace
    payload: dict
    args: argparse.Namespace


class InspectionSource(NamedTuple):
    url: str | None
    snapshot: str | None
    retry: str | None
    concern: dict | None
    receipt_base: tuple[str, str] | None
    failure: dict | None


def _inspection_consumer(root: Path, args: argparse.Namespace) -> argparse.Namespace:
    return argparse.Namespace(
        phase="review_inspection", repo_root=root, base=getattr(args, "base", None), remote="origin",
        max_receipt_age=900, expected_repo=args.repo, expected_pr=args.pr, expected_thread_id=None,
        expected_base=None, expected_head=None,
    )


def _inspection_run(args: argparse.Namespace) -> InspectionRun:
    root = GATE.resolve_root(args.repo_root)
    _, head, _, git_dir, _ = GATE.current_worktree(root)
    receipt = args.receipt or GATE.default_receipt(root, git_dir)
    consumer = _inspection_consumer(root, args)
    if repository := GATE._scope.hosted_readiness_repository(root):
        GATE.require_hosted_repository(root, consumer, repository)
    payload, error = GATE.validate_receipt(receipt, consumer)
    if error:
        raise ValueError(error)
    if payload.get("authority") != GATE.review_inspection_authority():
        raise ValueError("receipt does not admit inspection-only requests")
    return InspectionRun(root, head, receipt, consumer, payload, args)


def _inspection_comments(run: InspectionRun) -> list[dict]:
    entries, error = GATE.issue_comments(run.root, run.args.pr)
    if error:
        raise ValueError(error)
    return entries


def _inspection_pr_url(args: argparse.Namespace) -> str:
    return f"https://github.com/{args.repo}/pull/{args.pr}"


def _inspection_receipt_base(payload: dict) -> tuple[str, str]:
    repo = payload.get("repo")
    if not isinstance(repo, dict):
        raise ValueError("inspection receipt base is malformed")
    branch, sha = repo.get("base_branch"), repo.get("remote_base_sha")
    if not isinstance(branch, str) or not branch or not isinstance(sha, str) or not GATE.SHA_RE.fullmatch(sha):
        raise ValueError("inspection receipt base is malformed")
    return branch, sha


def _initial_coderabbit_source(run: InspectionRun, retry: str | None) -> tuple[str | None, str | None]:
    args = run.args
    if not args.clarify and not retry:
        if args.clarify_source:
            raise ValueError("clarification source requires --clarify")
        return args.clarify_source, None
    source = args.clarify_source if args.clarify else retry
    if not _comment_belongs_to_pr(source, _inspection_pr_url(args) + "#issuecomment-"):
        raise ValueError("review source must belong to the exact repository and PR")
    admitted = selected_sources(run.root, _inspection_comments(run), source, run.head, args.clarify)
    if args.reviewer != "coderabbitai" or len(admitted) != 1:
        raise ValueError(_coderabbit_source_error(retry))
    return admitted[0]["html_url"], json.dumps(admitted[0], sort_keys=True)


def _coderabbit_source_error(retry: str | None) -> str:
    if retry:
        return "retry requires one authenticated, elapsed CodeRabbit rate-limit source"
    return "clarification requires one authenticated CodeRabbit source mentioning the current full head"


def _inspection_sources(run: InspectionRun) -> InspectionSource:
    args, root, head = run.args, run.root, run.head
    retry = getattr(args, "retry_unavailable_source", None)
    if retry and args.clarify_source:
        raise ValueError("retry and clarification sources are mutually exclusive")
    failure = None
    if getattr(args, "retry_source", None) is not None:
        failure = quota_retry_source(root, args, head, _inspection_comments(run))
    base, concern = None, None
    if getattr(args, "reinspect_source", None):
        base = _inspection_receipt_base(run.payload)
        concern = reinspection_source(root, args, head, _inspection_comments(run), base)
    source, snapshot = _initial_coderabbit_source(run, retry)
    return InspectionSource(source, snapshot, retry, concern, base, failure)


def _inspection_body(run: InspectionRun, source: InspectionSource) -> str:
    args, head = run.args, run.head
    body = request_body(args.reviewer, head, args.clarify,
                        source.url if args.clarify else None, source.url if source.retry else None)
    if source.concern is not None:
        body = GATE.reinspection_request_body(head, source.concern["html_url"])
    if source.failure is not None:
        body = quota_retry_body(head, source.failure["html_url"])
    return body


def _recheck_inspection_sources(run: InspectionRun, source: InspectionSource, entries: list[dict]) -> None:
    root, args, head = run.root, run.args, run.head
    if source.failure is not None and quota_retry_source(root, args, head, entries) != source.failure:
        raise ValueError("quota retry source changed before mutation")
    if source.concern is not None:
        if source.receipt_base is None:
            raise ValueError("inspection receipt base is unavailable")
        if reinspection_source(root, args, head, entries, source.receipt_base) != source.concern:
            raise ValueError("reinspection concern changed before mutation")
    if args.clarify or source.retry:
        _recheck_coderabbit_source(run, source, entries)


def _recheck_coderabbit_source(run: InspectionRun, source: InspectionSource, entries: list[dict]) -> None:
    if source.url is None:
        raise ValueError("CodeRabbit source is unavailable before mutation")
    refreshed = selected_sources(run.root, entries, source.url, run.head, run.args.clarify)
    if len(refreshed) == 1 and json.dumps(refreshed[0], sort_keys=True) == source.snapshot:
        return
    raise ValueError("clarification source changed before mutation" if run.args.clarify
                     else "retry source changed before mutation")


def _compatible_request_bodies(args: argparse.Namespace, body: str) -> set[str]:
    if args.reviewer == "coderabbitai" and not args.clarify:
        historical = historical_full_request(body)
        return {body, historical, historical.replace("\n\n", " ", 1)}
    return {body}


def _matches_inspection_request(entry: dict, prefix: str, bodies: set[str]) -> bool:
    body = entry.get("body")
    return isinstance(body, str) and body in bodies and _comment_belongs_to_pr(entry.get("html_url"), prefix)


def _verified_base(pr: dict, base: tuple[str, str] | None) -> bool:
    return base is None or (pr.get("baseRefName"), pr.get("baseRefOid")) == base


def _recheck_reused_request(run: InspectionRun, base: tuple[str, str] | None) -> None:
    pr, error = GATE.gh_pr(run.root, number=run.args.pr, for_export=True)
    url = pr.get("url") if pr else None
    if (error or not pr or pr.get("state") != "OPEN" or pr.get("headRefOid") != run.head
            or not isinstance(url, str) or url.casefold() != _inspection_pr_url(run.args).casefold()
            or not _verified_base(pr, base) or GATE.git(run.root, "rev-parse", "HEAD") != run.head):
        raise ValueError(error or "reused request current-head verification failed")


def _reusable_inspection_request(
    run: InspectionRun, entries: list[dict], bodies: set[str], base: tuple[str, str] | None,
) -> str | None:
    prefix = _inspection_pr_url(run.args) + "#issuecomment-"
    for entry in entries:
        if not _matches_inspection_request(entry, prefix, bodies):
            continue
        actor = authenticated_actor(run.root)
        if _unedited_actor_request(entry, actor, prefix, bodies):
            _recheck_reused_request(run, base)
            return entry["html_url"]
    return None


def _final_reinspection_check(run: InspectionRun, source: InspectionSource, bodies: set[str]) -> None:
    refreshed, error = GATE.validate_receipt(run.receipt, run.consumer)
    if error or refreshed != run.payload:
        raise ValueError(error or "inspection receipt changed before request mutation")
    latest = _inspection_comments(run)
    concern = reinspection_source(run.root, run.args, run.head, latest, source.receipt_base)
    if concern != source.concern:
        raise ValueError("reinspection concern changed before mutation")
    prefix = _inspection_pr_url(run.args) + "#issuecomment-"
    if any(_matches_inspection_request(item, prefix, bodies) for item in latest):
        raise ValueError("inspection request appeared during final recheck; retry to verify and reuse it")


def _verify_posted_inspection(run: InspectionRun, base: tuple[str, str] | None, url: str, body: str) -> None:
    entries, error = GATE.issue_comments(run.root, run.args.pr)
    pr, pr_error = GATE.gh_pr(run.root, number=run.args.pr, for_export=True)
    if (error or pr_error or not pr or pr.get("state") != "OPEN" or pr.get("headRefOid") != run.head
            or not _verified_base(pr, base) or GATE.git(run.root, "rev-parse", "HEAD") != run.head
            or not any(entry.get("html_url") == url and entry.get("body") == body for entry in entries)):
        raise ValueError(error or pr_error
                         or "request readback or current-head verification failed; request may have been posted")


def _post_inspection(run: InspectionRun, body: str, base: tuple[str, str] | None) -> str:
    if GATE.git(run.root, "rev-parse", "HEAD") != run.head:
        raise ValueError("HEAD changed before request mutation")
    command = ["gh", "pr", "comment", str(run.args.pr), "--repo", run.args.repo, "--body", body]
    # Approval remains necessary for this fixed remote mutation.
    url = GATE.run_command(command, run.root).stdout.strip()
    _verify_posted_inspection(run, base, url, body)
    return url


def _deliver_inspection(run: InspectionRun, source: InspectionSource, body: str) -> dict:
    entries = _inspection_comments(run)
    _recheck_inspection_sources(run, source, entries)
    bodies = _compatible_request_bodies(run.args, body)
    existing = _reusable_inspection_request(run, entries, bodies, source.receipt_base)
    if existing is not None:
        return _inspection_result(run.head, existing, reused=True)
    if source.concern is not None:
        _final_reinspection_check(run, source, bodies)
    return _inspection_result(run.head, _post_inspection(run, body, source.receipt_base))


def _inspection_result(head: str, url: str, *, reused: bool = False) -> dict:
    result = {"status": "pass", "head": head, "url": url}
    if reused:
        result["reused"] = True
    return {**result, "acceptance_claims_proven": False}


def execute(args: argparse.Namespace) -> dict:
    run = _inspection_run(args)
    source = _inspection_sources(run)
    body = _inspection_body(run, source)
    if args.dry_run:
        if GATE.git(run.root, "rev-parse", "HEAD") != run.head:
            raise ValueError("HEAD changed before dry-run completion")
        return {"status": "pass", "dry_run": True, "head": run.head, "body": body}
    return _deliver_inspection(run, source, body)


def _inspection_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--pr", type=int, required=True)
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--base", help="Selected target branch, matching the inspection receipt")
    parser.add_argument("--reviewer", choices=("codex", "coderabbitai"), required=True)
    parser.add_argument("--clarify", action="store_true")
    _add_inspection_sources(parser)
    parser.add_argument("--dry-run", action="store_true")
    return parser


def _add_inspection_sources(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--clarify-source", help="Current-head authenticated CodeRabbit issue-comment URL")
    parser.add_argument("--retry-unavailable-source",
                        help="Authenticated current-head CodeRabbit rate-limit reply URL after one hour")
    parser.add_argument("--reinspect-source",
                        help="Later outstanding CodeRabbit issue or inline review comment requiring a fresh inspection")
    parser.add_argument("--retry-source",
                        help="Authenticated Codex service-failure URL after this head's exact request; one deduplicated retry")


def main() -> int:
    parser = _inspection_parser()
    with GATE._scope.readiness_resources("review_inspection"):
        args = _fixture_args(parser.parse_args())
        try:
            result = execute(args)
        except (ValueError, GATE.CommandFailure) as exc:
            print(json.dumps({"schema_version": 1, "status": "blocked", "error": str(exc)}))
            return 2
    print(json.dumps({"schema_version": 1, **result}, indent=2))
    return 0


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
