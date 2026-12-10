"""Post a fixed inspection-only request after consuming its phase-bound receipt."""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple, TypeGuard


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


def clarification_sources(entries: list[dict], source: str, head: str) -> list[dict]:
    """Select authenticated exact-source, current-head CodeRabbit evidence."""
    return [
        entry
        for entry in entries
        if isinstance(entry.get("html_url"), str)
        and entry["html_url"].casefold() == source.casefold()
        and (GATE._review_login(entry) == "coderabbitai")
        and isinstance(entry.get("user"), dict)
        and (entry["user"].get("type") == "Bot")
        and (type(entry["user"].get("id")) is int)
        and (entry["user"]["id"] > 0)
        and (head in GATE._review_body(entry))
    ]


INCLUDED_QUOTA_NOTICE = re.compile(
        r"<!-- coderabbit-ai-generated:v1 -->\n\n"
        r"<!-- This is an auto-generated reply by CodeRabbit -->\n"
        r"<!-- CodeRabbit review command invocation: v2:[0-9a-f]{64} -->\n"
        r"<details>\n<summary>Action not completed</summary>\n<dl>\n<dd>\n<br>\n\n"
        r"Review rate limited\.\n\n---\n\n"
        r"Your included review limit is currently reached under our "
        r"\[Fair Usage Limits Policy\]\(https://docs\.coderabbit\.ai/management/rate-limits#fair-usage-limits-policy\)\. "
        r"Your current included review allowance is based on your included PR review attempts over the past 7 days\. "
        r"This review may still proceed through usage-based billing if eligible\. "
        r"Your next included review will be available in (?P<minutes>[0-9]{1,5}) minutes?\.\n\n"
        r"</dd>\n</dl>\n</details>\n?"
    )


def _is_coderabbit_notice(notice: dict) -> bool:
    user = notice.get("user")
    return (isinstance(user, dict) and user.get("id") == 136622811
            and type(user.get("id")) is int and user.get("login") == "coderabbitai[bot]"
            and user.get("type") == "Bot")


def _included_quota_notice(entries: list[dict], source: str) -> dict | None:
    selected = [item for item in entries if item.get("html_url") == source]
    if len(selected) != 1 or not _is_coderabbit_notice(selected[0]):
        return None
    return selected[0]


def _elapsed_quota_notice(notice: dict) -> datetime | None:
    match = INCLUDED_QUOTA_NOTICE.fullmatch(GATE._review_body(notice))
    if match is None or (cooldown := int(match["minutes"])) > 10080:
        return None
    response = GATE._codex_event_time(notice.get("created_at"))
    if response is None or GATE._codex_event_time(notice.get("updated_at")) != response:
        return None
    if datetime.now(UTC) - response < timedelta(minutes=max(60, cooldown)):
        return None
    return response


def _adjacent_coderabbit_invocations(entries: list[dict], response: datetime) -> list[dict]:
    # A competing or edited invocation makes the source association unknown.
    invocations = []
    for item in entries:
        created = GATE._codex_event_time(item.get("created_at"))
        if created is None:
            return []
        if not response - timedelta(seconds=60) <= created <= response:
            continue
        if GATE._codex_event_time(item.get("updated_at")) != created:
            return []
        if "@coderabbitai" in GATE._review_body(item).casefold():
            invocations.append(item)
    return invocations


def _verified_quota_request(
    invocations: list[dict], actor: dict, prefix: str, head: str, response: datetime,
) -> dict | None:
    requests = unedited_actor_requests(
        invocations, actor, prefix + "#issuecomment-", {request_body("coderabbitai", head, False)})
    if len(invocations) != 1 or len(requests) != 1:
        return None
    request = requests[0]
    if GATE._codex_event_time(request["created_at"]) >= response:
        return None
    return request


def request_bound_quota_source(
    entries: list[dict], source: str, head: str, actor: dict | None,
) -> list[dict]:
    if actor is None:
        return []
    prefix, separator, suffix = source.partition("#issuecomment-")
    if not separator or not suffix.isdigit():
        return []
    notice = _included_quota_notice(entries, source)
    if notice is None or (response := _elapsed_quota_notice(notice)) is None:
        return []
    invocations = _adjacent_coderabbit_invocations(entries, response)
    request = _verified_quota_request(invocations, actor, prefix, head, response)
    # Both records must pass the existing pre-mutation source comparison.
    return [{**notice, "retry_request_binding": request}] if request is not None else []


INCLUDED_LIMIT_MARKERS = (
    "<!-- This is an auto-generated comment: rate limited by coderabbit.ai -->",
    "> ## Review limit reached",
    "The included review limit has been reached and this organization has disabled usage-based review continuation.",
    "<!-- end of auto-generated comment: rate limited by coderabbit.ai -->",
)
INCLUDED_LIMIT_COOLDOWN = re.compile(r"\*\*Next included review available in [0-9]+ minutes?\.\*\*")


def _review_limit_reported(body: str) -> bool:
    if "Action not completed" in body and "Review rate limited." in body:
        return True
    return (all(marker in body for marker in INCLUDED_LIMIT_MARKERS)
            and INCLUDED_LIMIT_COOLDOWN.search(body) is not None)


def _retry_delay_elapsed(entry: dict) -> bool:
    try:
        response = datetime.fromisoformat(entry.get("updated_at", entry["created_at"]))
    except (KeyError, AttributeError, TypeError, ValueError):
        return False
    return response.tzinfo is not None and datetime.now(UTC) - response >= timedelta(hours=1)


def retry_sources(
    entries: list[dict], source: str, head: str, actor: dict | None = None,
) -> list[dict]:
    """Admit a delayed retry after an authenticated current-head review failed."""
    candidates = clarification_sources(entries, source, head)
    admitted = [entry for entry in candidates
                if _review_limit_reported(GATE._review_body(entry)) and _retry_delay_elapsed(entry)]
    return admitted or request_bound_quota_source(entries, source, head, actor)


def _mentions_review_invocation(item: dict, source: str) -> bool:
    prefix = ("<!-- coderabbit-ai-generated:v1 -->\n\n"
              "<!-- This is an auto-generated reply by CodeRabbit -->\n"
              "<!-- CodeRabbit review command invocation: v2:")
    return item.get("html_url") == source and GATE._review_body(item).startswith(prefix)


def selected_sources(
    root: Path, entries: list[dict], source: str, head: str, clarify: bool,
) -> list[dict]:
    if clarify:
        return clarification_sources(entries, source, head)
    selected = retry_sources(entries, source, head)
    if selected or not any(_mentions_review_invocation(item, source) for item in entries):
        return selected
    return retry_sources(entries, source, head, authenticated_actor(root))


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


REINSPECTION_SOURCE_ERROR = "reinspection requires an exact-PR CodeRabbit concern source, without clarification"
REINSPECTION_CONCERN_ERROR = "reinspection requires one authenticated current-head CodeRabbit concern"
REINSPECTION_CLEARED_ERROR = "the selected reinspection concern has already been cleared"
FULL_REVIEW_INVOCATION = re.compile(r"\s*@coderabbitai\s+full\s+review(?:\s|$)", re.IGNORECASE)


class ReinspectionTarget(NamedTuple):
    url: str
    issue_prefix: str
    source: str
    inline: bool
    suffix: str


class ReinspectionEvidence(NamedTuple):
    entry: dict
    inline: list[dict]
    created: datetime
    updated: datetime


def _reinspection_target(args: argparse.Namespace) -> ReinspectionTarget:
    source = args.reinspect_source
    url = f"https://github.com/{args.repo}/pull/{args.pr}"
    issue_prefix, inline_prefix = f"{url}#issuecomment-", f"{url}#discussion_r"
    if not isinstance(source, str) or not _allows_coderabbit_reinspection(args):
        raise ValueError(REINSPECTION_SOURCE_ERROR)
    inline = source.casefold().startswith(inline_prefix.casefold())
    prefix = inline_prefix if inline else issue_prefix
    suffix = source[len(prefix):]
    if not source.casefold().startswith(prefix.casefold()) or re.fullmatch(r"[1-9][0-9]*", suffix) is None:
        raise ValueError(REINSPECTION_SOURCE_ERROR)
    return ReinspectionTarget(url, issue_prefix, source, inline, suffix)


def _allows_coderabbit_reinspection(args: argparse.Namespace) -> bool:
    return (args.reviewer == "coderabbitai" and not args.clarify and not args.clarify_source
            and not getattr(args, "retry_unavailable_source", None))


def _authenticated_coderabbit(entry: dict) -> bool:
    user = entry.get("user")
    return (isinstance(user, dict) and GATE._review_login(entry) == "coderabbitai"
            and user.get("type") == "Bot" and type(user.get("id")) is int and user["id"] > 0)


def _inline_reinspection_entry(entry: dict, target: ReinspectionTarget, args: argparse.Namespace, head: str) -> bool:
    api_url = f"https://api.github.com/repos/{args.repo}/pulls/{args.pr}"
    reply_url, body = entry.get("pull_request_url"), entry.get("body")
    return (
        type(entry.get("id")) is int and entry["id"] == int(target.suffix)
        and entry.get("in_reply_to_id") is None
        and GATE._review_sha(entry) == head and entry.get("original_commit_id") == head
        and isinstance(reply_url, str) and reply_url.casefold() == api_url.casefold()
        and _authenticated_coderabbit(entry)
        and isinstance(body, str) and bool(body.strip())
    )


def _select_reinspection_concern(
    target: ReinspectionTarget, args: argparse.Namespace, head: str, inline: list[dict], entries: list[dict],
) -> dict:
    if target.inline:
        admitted = [item for item in inline if _matching_comment_url(item, target.source)]
    else:
        admitted = clarification_sources(entries, target.source, head)
    if len(admitted) != 1 or (target.inline and not _inline_reinspection_entry(admitted[0], target, args, head)):
        raise ValueError(REINSPECTION_CONCERN_ERROR)
    return admitted[0]


def _matching_comment_url(entry: dict, source: str) -> bool:
    url = entry.get("html_url")
    return isinstance(url, str) and url.casefold() == source.casefold()


def _load_reinspection_evidence(
    root: Path, args: argparse.Namespace, head: str, entries: list[dict], target: ReinspectionTarget,
) -> ReinspectionEvidence:
    inline, error = GATE.review_comments(root, args.pr)
    if error:
        raise ValueError(error)
    concern = _select_reinspection_concern(target, args, head, inline, entries)
    created = GATE._codex_event_time(concern.get("created_at"))
    updated = GATE._codex_event_time(concern.get("updated_at"))
    if not created or not updated or updated < created:
        raise ValueError("reinspection concern timestamps are unavailable or inconsistent")
    if not _is_reinspection_concern(concern, target.inline, head):
        raise ValueError("reinspection source is not a review concern")
    return ReinspectionEvidence(concern, inline, created, updated)


def _is_reinspection_concern(concern: dict, inline: bool, head: str) -> bool:
    return "CodeRabbit" in GATE.outstanding_bot_concerns(
        [], [concern] if inline else [], [] if inline else [concern], head,
    )


def _original_inspection_bodies(head: str) -> set[str]:
    body = request_body("coderabbitai", head, False)
    historical = historical_full_request(body)
    return {body, historical, body.replace("\n\n", " ", 1), historical.replace("\n\n", " ", 1)}


def _reusable_inspection_bodies(head: str, source: str) -> set[str]:
    body = GATE.reinspection_request_body(head, source)
    historical = historical_full_request(body)
    return {body, historical, historical.replace("\n\n", " ", 1)}


def _require_reinspection_history(
    entries: list[dict], actor: dict, target: ReinspectionTarget, evidence: ReinspectionEvidence, head: str,
) -> None:
    originals = unedited_actor_requests(entries, actor, target.issue_prefix, _original_inspection_bodies(head))
    if not any(GATE._codex_event_time(item["created_at"]) < evidence.created for item in originals):
        raise ValueError("reinspection concern must follow an authenticated current-head inspection request")
    reusable = _reusable_inspection_bodies(head, evidence.entry["html_url"])
    for item in entries:
        _check_following_review_request(item, actor, target, evidence, reusable)


def _check_following_review_request(
    item: dict, actor: dict, target: ReinspectionTarget, evidence: ReinspectionEvidence, reusable: set[str],
) -> None:
    body = item.get("body")
    if not isinstance(body, str) or FULL_REVIEW_INVOCATION.match(body) is None:
        return
    if body in reusable:
        _require_reusable_request(item, actor, target.issue_prefix, reusable, evidence.updated)
    elif target.inline:
        _require_older_inline_request(item, target.issue_prefix, evidence.created)


def _require_reusable_request(item: dict, actor: dict, prefix: str, bodies: set[str], updated: datetime) -> None:
    if not unedited_actor_requests([item], actor, prefix, bodies):
        raise ValueError("existing source-bound request is not authenticated and unedited")
    if GATE._codex_event_time(item["created_at"]) <= updated:
        raise ValueError("existing source-bound request does not follow the current finding")


def _require_older_inline_request(item: dict, prefix: str, concern_created: datetime) -> None:
    # An older inline finding cannot be reused after a subsequent full review request.
    url = item.get("html_url")
    started = GATE._codex_event_time(item.get("created_at"))
    changed = GATE._codex_event_time(item.get("updated_at"))
    if (not isinstance(url, str) or not url.casefold().startswith(prefix.casefold())
            or re.fullmatch(r"[1-9][0-9]*", url[len(prefix):]) is None
            or not started or not changed or changed < started or changed >= concern_created):
        raise ValueError("inline reinspection concern must be later than every full-review request")


def _current_reinspection_pr(
    root: Path, args: argparse.Namespace, head: str, target: ReinspectionTarget,
    receipt_base: tuple[str, str] | None,
) -> dict:
    pr, error = GATE.gh_pr(root, number=args.pr, for_export=True)
    if (error or not pr or pr.get("state") != "OPEN" or pr.get("headRefOid") != head
            or str(pr.get("url", "")).casefold() != target.url.casefold()):
        raise ValueError(error or "reinspection PR identity or head changed")
    if (pr.get("baseRefName"), pr.get("baseRefOid")) != receipt_base:
        raise ValueError("reinspection PR base no longer matches the inspection receipt")
    _require_outstanding_coderabbit_concern(root, pr, head)
    return pr


def _require_outstanding_coderabbit_concern(root: Path, pr: dict, head: str) -> None:
    lane = GATE.reviews_lane(root, pr, head)
    if "CodeRabbit" not in lane.get("details", {}).get("outstanding_bot_concerns", []):
        raise ValueError("CodeRabbit no longer has a verified outstanding review concern")
    if not isinstance(pr.get("reviews"), list):
        raise ValueError("reinspection formal review inventory is unavailable")  # noqa: TRY004 -- blocked evidence


def _has_coderabbit_summary(entries: list[dict]) -> bool:
    marker = "<!-- This is an auto-generated comment: summarize by coderabbit.ai -->"
    return any(GATE._review_login(item) == "coderabbitai" and marker in GATE._review_body(item)
               for item in entries)


def _reinspection_completion_snapshot(
    root: Path, repo: str, pr: dict, head: str, inline: list[dict], entries: list[dict],
) -> dict | None:
    has_summary = _has_coderabbit_summary(entries)
    statuses = GATE._coderabbit_statuses(root, repo, head) if has_summary else None
    if has_summary and statuses is None:
        raise ValueError("CodeRabbit completion status inventory unavailable")
    completion, error = GATE.coderabbit_completion_review(root, pr, head, inline, entries)
    if error:
        raise ValueError(error)
    verified, error = GATE._codex_completion_snapshot(root, pr, inline, entries, None, repo)
    if not verified:
        raise ValueError(error or "reinspection review inventory unavailable")
    _require_same_completion_statuses(root, repo, head, has_summary, statuses)
    return completion


def _require_same_completion_statuses(root: Path, repo: str, head: str, has_summary: bool, statuses) -> None:
    if has_summary and GATE._coderabbit_statuses(root, repo, head) != statuses:
        raise ValueError("CodeRabbit completion status inventory changed or became unavailable")


def _selected_comment_evidence(items: list[dict], selected: dict | None, head: str) -> list[dict]:
    return [item for item in items if item == selected
            or GATE._bot_review_is_acceptable({**item, "state": "COMMENTED"}, head)]


def _require_uncleared_reinspection(
    pr: dict, entries: list[dict], head: str, evidence: ReinspectionEvidence,
    inline: bool, completion: dict | None,
) -> None:
    concern = evidence.entry
    if completion is not None and completion.get("html_url") == concern.get("html_url"):
        raise ValueError(REINSPECTION_CLEARED_ERROR)
    # Other concerns cannot reopen a specifically selected concern after clearance.
    reviews = [item for item in pr["reviews"] if GATE._bot_review_is_acceptable(item, head)]
    inline_entries = _selected_comment_evidence(evidence.inline, concern if inline else None, head)
    comments = _selected_comment_evidence(entries, None if inline else concern, head)
    if completion is not None:
        comments.append(completion)
    if "CodeRabbit" not in GATE.outstanding_bot_concerns(reviews, inline_entries, comments, head):
        raise ValueError(REINSPECTION_CLEARED_ERROR)


def reinspection_source(
    root: Path, args: argparse.Namespace, head: str, entries: list[dict], receipt_base: tuple[str, str] | None,
) -> dict:
    """Admit one new inspection for a later, still-outstanding CodeRabbit concern."""
    target = _reinspection_target(args)
    evidence = _load_reinspection_evidence(root, args, head, entries, target)
    actor = authenticated_actor(root)
    _require_reinspection_history(entries, actor, target, evidence, head)
    pr = _current_reinspection_pr(root, args, head, target, receipt_base)
    completion = _reinspection_completion_snapshot(root, args.repo, pr, head, evidence.inline, entries)
    _require_uncleared_reinspection(pr, entries, head, evidence, target.inline, completion)
    return evidence.entry


def quota_retry_body(head: str, source: str) -> str:
    """Use the same fixed source-bound body for admission and deduplication."""
    return (
        request_body("codex", head, False)
        + f" Retry follows the authenticated service failure at {source}. This source permits only one deduplicated retry, not review clearance."
    )


PENDING_CODEX_SUMMARY = re.compile(
    r"<!-- codex-pull-request-review-summary -->\s+<!-- codex-review-state:v1 (.*?) -->\s+## Codex Review Summary\s*",
    re.DOTALL,
)
FAILED_CODEX_ACTIVITY = re.compile(
    '<!-- codex-pull-request-review-summary -->\\s+<!-- codex-review-state:v1 ([^\\n]+) -->\\s+<!-- codex-security-review:v1 ([^\\n]+) -->\\s+## Codex Review Summary\\s+This comment shows the latest Codex review activity on this pull request\\.\\s+\\| Review \\| Status \\| Commit \\| Review trigger \\|\\s+\\| --- \\| --- \\| --- \\| --- \\|\\s+\\| 📝 \\*\\*Code Review\\*\\* \\| ⚠️ \\*\\*Failed\\*\\* <relative-time datetime="([^"]+)">\\3</relative-time> \\| `([0-9a-f]{7,40}|[0-9a-f]{64})` \\| Manual request \\|\\s+\\| 🔒 \\*\\*Security Review\\*\\* \\| ✅ \\*\\*Completed\\*\\* <relative-time datetime="([^"]+)">\\5</relative-time> \\| `([0-9a-f]{7,40}|[0-9a-f]{64})` \\| (?:Draft marked ready|Manual request|Automatic|PR opened|New commits) \\|\\s+<details>\\s*<summary>ℹ️ About Codex in GitHub</summary>\\s*<br/>\\s*\\[Your team has set up Codex to review pull requests in this repo\\]\\(https://chatgpt\\.com/codex/cloud/settings/general\\)\\. Reviews are triggered when you\\s+- Open a pull request for review\\s+- Mark a draft as ready\\s+- Comment "@codex review" or "@codex security review"\\.\\s+Codex reacts with 👀 while any review is running, comments if it has suggestions, and reacts with 👍 once all reviews finish with no findings\\.\\s*</details>\\s*'
)
CODEX_REVIEW_STATE_KEYS = {"code_review", "security_review"}
SECURITY_ACTIVITY_KEYS = {
    "blockingSeverityThreshold", "headSha", "mergeGateEnabled", "pullRequestNumber", "repository", "status",
}


def _decode_codex_state(value: str):
    return json.loads(value, object_pairs_hook=GATE._unique_provider_object)


def pending_codex_summary(body: str, head: str) -> bool:
    """Unknown content must still block a pending retry."""
    match = PENDING_CODEX_SUMMARY.fullmatch(body)
    if not match:
        return False
    try:
        state = _decode_codex_state(match[1])
    except (ValueError, TypeError):
        return False
    if not isinstance(state, dict) or set(state) != CODEX_REVIEW_STATE_KEYS:
        return False
    pending = _codex_activity_state(head, "running", None)
    unstarted = dict.fromkeys(pending)
    return state["code_review"] == pending and state["security_review"] in (unstarted, pending)


def _codex_activity_state(head: str, status: str, findings: bool | None) -> dict:
    return {"commit_sha": head, "has_any_findings": findings,
            "has_unresolved_findings": findings, "status": status}


def _comment_belongs_to_pr(url: object, prefix: str) -> TypeGuard[str]:
    return (isinstance(url, str) and url.casefold().startswith(prefix.casefold())
            and url[len(prefix):].isdigit())


def _codex_failure_state_is_exact(state: object, head: str) -> bool:
    if not isinstance(state, dict) or set(state) != CODEX_REVIEW_STATE_KEYS:
        return False
    if any(not _codex_activity_has_findings_flags(item) for item in state.values()):
        return False
    return state["code_review"] == _codex_activity_state(head, "failed", True)


def _codex_activity_has_findings_flags(activity: object) -> bool:
    return isinstance(activity, dict) and all(
        type(activity.get(key)) is bool for key in ("has_any_findings", "has_unresolved_findings")
    )


def _codex_security_activity_head(security: object, args: argparse.Namespace) -> str | None:
    if not isinstance(security, dict) or set(security) != SECURITY_ACTIVITY_KEYS:
        return None
    head, repository = security["headSha"], security["repository"]
    if not isinstance(head, str) or not GATE.SHA_RE.fullmatch(head):
        return None
    if (security["blockingSeverityThreshold"] not in ("P0", "P1", "P2", "P3")
            or security["mergeGateEnabled"] is not False or security["status"] != "completed"):
        return None
    if type(security["pullRequestNumber"]) is not int or security["pullRequestNumber"] != args.pr:
        return None
    if not isinstance(repository, str) or repository.casefold() != args.repo.casefold():
        return None
    return head


def _failed_codex_activity_has_exact_commits(match: re.Match[str], args: argparse.Namespace, head: str) -> bool:
    try:
        state, security = (_decode_codex_state(match[i]) for i in (1, 2))
    except (ValueError, TypeError):
        return False
    if not _codex_failure_state_is_exact(state, head):
        return False
    security_head = _codex_security_activity_head(security, args)
    return (security_head is not None and head.startswith(match[4])
            and security_head.startswith(match[6])
            and state["security_review"] == _codex_activity_state(security_head, "completed", False))


def _failed_codex_activity_chronology(
    match: re.Match[str], entry: dict, failure: dict, request_time: datetime,
) -> bool:
    completed = GATE._codex_event_time(match[3])
    security_time = GATE._codex_event_time(match[5])
    updated = GATE._codex_event_time(entry.get("updated_at"))
    failed_at = GATE._codex_event_time(failure.get("created_at"))
    return bool(completed and security_time and updated and failed_at
                and security_time <= completed and request_time <= completed < failed_at
                and updated < failed_at
                and (completed <= updated or completed.replace(microsecond=0) == updated))


def failed_codex_activity(
    entry: dict, failure: dict, args: argparse.Namespace, head: str, request_time: datetime,
) -> bool:
    """Bind a failed activity envelope to the later quota failure."""
    prefix = f"https://github.com/{args.repo}/pull/{args.pr}#issuecomment-"
    if entry.get("user") != failure.get("user") or not _comment_belongs_to_pr(entry.get("html_url"), prefix):
        return False
    match = FAILED_CODEX_ACTIVITY.fullmatch(GATE._review_body(entry))
    return (match is not None and _failed_codex_activity_has_exact_commits(match, args, head)
            and _failed_codex_activity_chronology(match, entry, failure, request_time))


CODEX_RETRY_SOURCE_ERROR = "quota retry requires an exact-PR Codex source without other request modes"
CODEX_RETRY_ORDER_ERROR = "quota failure is separated from its request by another Codex event"
CODEX_REVIEW_REQUEST = re.compile(r"@codex\s+review\b", re.IGNORECASE)
CODEX_REVIEW_LOGIN = "chatgpt-codex-connector"


class CodexQuotaHistory(NamedTuple):
    failure: dict
    created: datetime
    prefix: str
    request_time: datetime
    request_id: int
    prior: list[dict]
    retries: list[dict]


def _permits_codex_retry(args: argparse.Namespace) -> bool:
    return (args.reviewer == "codex" and not args.clarify and args.clarify_source is None
            and getattr(args, "retry_unavailable_source", None) is None
            and getattr(args, "reinspect_source", None) is None)


def _codex_retry_failure(entries: list[dict], args: argparse.Namespace, prefix: str) -> tuple[dict, datetime]:
    source = args.retry_source
    if not _permits_codex_retry(args) or not _comment_belongs_to_pr(source, prefix):
        raise ValueError(CODEX_RETRY_SOURCE_ERROR)
    matches = [entry for entry in entries if _matching_comment_url(entry, source)]
    if len(matches) != 1:
        raise ValueError("quota retry requires one authenticated Codex service-failure source")
    failure = matches[0]
    created, updated = (GATE._codex_event_time(failure.get(key)) for key in ("created_at", "updated_at"))
    if (not _authenticated_codex_failure(failure) or not created or not updated or updated < created
            or not _codex_unavailability(GATE._review_body(failure))):
        raise ValueError("quota retry requires an authenticated standalone Codex service failure")
    return failure, created


def _authenticated_codex_failure(entry: dict) -> bool:
    user = entry.get("user")
    return (isinstance(user, dict) and user.get("login") == f"{CODEX_REVIEW_LOGIN}[bot]"
            and user.get("type") == "Bot" and type(user.get("id")) is int and user["id"] > 0)


def _codex_unavailability(body: str) -> bool:
    return GATE._bot_response_is_only_unavailability(body, login=CODEX_REVIEW_LOGIN)


def _created_comment_order(entry: dict, prefix: str) -> tuple[datetime, int]:
    return GATE._codex_event_time(entry["created_at"]), int(entry["html_url"][len(prefix):])


def _codex_quota_history(
    entries: list[dict], actor: dict, head: str, prefix: str, failure: dict, created: datetime,
) -> CodexQuotaHistory:
    failure_order = created, int(failure["html_url"][len(prefix):])
    initial = unedited_actor_requests(entries, actor, prefix, {request_body("codex", head, False)})
    prior = [entry for entry in initial if _created_comment_order(entry, prefix) < failure_order]
    if not prior:
        raise ValueError("quota source must follow an authenticated exact current-head request")
    request_time, request_id = max(_created_comment_order(entry, prefix) for entry in prior)
    retries = unedited_actor_requests(entries, actor, prefix, {quota_retry_body(head, failure["html_url"])})
    later_retries = [entry for entry in retries if _created_comment_order(entry, prefix) > failure_order]
    return CodexQuotaHistory(failure, created, prefix, request_time, request_id, prior, later_retries)


def _codex_event_chronology(entry: dict, response: bool) -> tuple[datetime, datetime]:
    created = GATE._codex_event_time(entry.get("created_at"))
    event_time = GATE._codex_event_time(entry.get("updated_at")) if response else created
    if not created or not event_time or event_time < created:
        raise ValueError("Codex request or response chronology is unavailable")
    return created, event_time


def _is_older_tied_codex_event(
    entry: dict, created: datetime, event_time: datetime, history: CodexQuotaHistory,
) -> bool:
    url = entry.get("html_url")
    return (event_time == created == history.request_time and _comment_belongs_to_pr(url, history.prefix)
            and int(url[len(history.prefix):]) < history.request_id)


def _codex_response_is_admitted(
    entry: dict, body: str, event_time: datetime, args: argparse.Namespace, head: str, history: CodexQuotaHistory,
) -> bool:
    if failed_codex_activity(entry, history.failure, args, head, history.request_time):
        return True
    return (event_time < history.created or bool(history.retries)) and pending_codex_summary(body, head)


def _require_codex_event_order(entry: dict, args: argparse.Namespace, head: str, history: CodexQuotaHistory) -> None:
    if entry == history.failure:
        return
    body = GATE._review_body(entry)
    request = CODEX_REVIEW_REQUEST.search(body) is not None
    response = GATE._review_login(entry) == CODEX_REVIEW_LOGIN
    if not request and not response:
        return
    created, event_time = _codex_event_chronology(entry, response)
    if event_time < history.request_time or entry in history.prior:
        return
    if response and _codex_response_is_admitted(entry, body, event_time, args, head, history):
        return
    _require_no_intervening_codex_event(entry, body, request, created, event_time, history)


def _require_no_intervening_codex_event(
    entry: dict, body: str, request: bool, created: datetime, event_time: datetime, history: CodexQuotaHistory,
) -> None:
    if _is_older_tied_codex_event(entry, created, event_time, history) or entry in history.retries:
        return
    if event_time <= history.created or request or not _codex_unavailability(body):
        raise ValueError(CODEX_RETRY_ORDER_ERROR)


def _require_codex_retry_hosted_pr(root: Path, args: argparse.Namespace, head: str, url: str) -> None:
    pr, error = GATE.gh_pr(root, number=args.pr, for_export=True)
    if (error or not pr or pr.get("state") != "OPEN" or pr.get("headRefOid") != head
            or str(pr.get("url", "")).casefold() != url.casefold()):
        raise ValueError(error or "quota retry PR identity or head changed")
    if not isinstance(pr.get("reviews"), list):
        raise ValueError("quota retry formal review inventory is unavailable")  # noqa: TRY004 -- blocked evidence
    _require_no_current_codex_review(pr["reviews"], head)


def _require_no_current_codex_review(reviews: list[dict], head: str) -> None:
    for review in reviews:
        if GATE._review_login(review) != CODEX_REVIEW_LOGIN:
            continue
        reviewed_head = GATE._review_sha(review)
        if not isinstance(reviewed_head, str) or not GATE.SHA_RE.fullmatch(reviewed_head):
            raise ValueError("quota retry formal review commit identity is unavailable")
        if reviewed_head == head:
            raise ValueError("quota retry cannot repeat an existing current-head Codex review")


def quota_retry_source(root: Path, args: argparse.Namespace, head: str, entries: list[dict]) -> dict:
    """Admit one Codex retry after authenticated failure and this head's request."""
    url = f"https://github.com/{args.repo}/pull/{args.pr}"
    prefix = f"{url}#issuecomment-"
    failure, created = _codex_retry_failure(entries, args, prefix)
    history = _codex_quota_history(entries, authenticated_actor(root), head, prefix, failure, created)
    for entry in entries:
        _require_codex_event_order(entry, args, head, history)
    _require_codex_retry_hosted_pr(root, args, head, url)
    return failure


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
