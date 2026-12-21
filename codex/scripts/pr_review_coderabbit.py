"""Authenticate CodeRabbit notice, request and concern evidence."""

from __future__ import annotations

import argparse
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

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


INCLUDED_LIMIT_MARKERS = (
    "<!-- This is an auto-generated comment: rate limited by coderabbit.ai -->",
    "> ## Review limit reached",
    "The included review limit has been reached and this organization has disabled usage-based review continuation.",
    "<!-- end of auto-generated comment: rate limited by coderabbit.ai -->",
)

INCLUDED_LIMIT_COOLDOWN = re.compile(r"\*\*Next included review available in [0-9]+ minutes?\.\*\*")

LIMIT_REVIEW_RANGE = re.compile(
    r"^(?:> )?Reviewing files (?:that changed from the base of the PR and )?"
    r"between [0-9a-f]{40} and ([0-9a-f]{40})\.[ \t]*\r?$",
    re.MULTILINE | re.IGNORECASE,
)

REINSPECTION_SOURCE_ERROR = "reinspection requires an exact-PR CodeRabbit concern source, without clarification"

REINSPECTION_CONCERN_ERROR = "reinspection requires one authenticated current-head CodeRabbit concern"

REINSPECTION_CLEARED_ERROR = "the selected reinspection concern has already been cleared"

FULL_REVIEW_INVOCATION = re.compile(r"\s*@coderabbitai\s+full\s+review(?:\s|$)", re.IGNORECASE)


ASSETS = "https://storage.googleapis.com/coderabbit_public_assets/"
FAILED_CHECK = (
    '<summary><strong>Pre-merge checks: <sup><picture><img src="' + ASSETS
    + 'pre-merge-checks-counter-failed-14-v2.svg" width="14" height="14" align="middle" '
    'alt="Failed" title="Failed"></picture></sup> 1</strong></summary>'
)
UUID_PATTERN = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
PUBLICATION = re.compile(
    r"<!-- This is an auto-generated comment by CodeRabbit for review status -->\n\n"
    rf"<!-- coderabbit-review-publication v1 publication={UUID_PATTERN} attempt={UUID_PATTERN} batch=1/1 -->\n?\Z"
)


def _failed_table(body: str) -> bool:
    header = "<!-- coderabbit-ai-generated:v1 -->\n\n\n\n<details>\n" + FAILED_CHECK + "\n<dl>\n<dd>\n<br>\n\n"
    if not body.startswith(header):
        return False
    table, end, _ = body[len(header):].partition("\n\n</dd>\n</dl>\n</details>\n")
    rows = [[cell.strip() for cell in line.split("|")] for line in table.splitlines()]
    if not end or len(rows) != 3 or any(len(row) != 6 or row[0] or row[-1] for row in rows):
        return False
    return (rows[0][1:5] == ["Check name", "Status", "Explanation", "Resolution"]
            and all(re.fullmatch(r":-+", cell) for cell in rows[1][1:5])
            and rows[2][2] == f"![Warning]({ASSETS}pre-merge-checks-warning.svg)"
            and all(rows[2][1:5]))


def _repository_url(value: str, prefix: str, repo: str, suffix: str) -> bool:
    """Only the ASCII owner and repository can differ in case."""
    if not isinstance(value, str) or not value.isascii() or not value.startswith(prefix):
        return False
    start = len(prefix)
    end = start + len(repo)
    return value[start:end].lower() == repo.lower() and value[end:] == suffix


class ReinspectionTarget(NamedTuple):
    url: str
    issue_prefix: str
    source: str
    inline: bool
    suffix: str
    formal: bool = False


class ReinspectionEvidence(NamedTuple):
    entry: dict
    inline: list[dict]
    created: datetime
    updated: datetime


class CodeRabbitEvidence:
    def __init__(self, gate, clock, actor_reader, request_text, historical_text, actor_requests, comment_matches):
        self.gate = gate
        self.clock = clock
        self.actor_reader = actor_reader
        self.request_text = request_text
        self.historical_text = historical_text
        self.actor_requests = actor_requests
        self.comment_matches = comment_matches

    def clarification_sources(self, entries: list[dict], source: str, head: str) -> list[dict]:
        """Select authenticated exact-source, current-head CodeRabbit evidence."""
        return [
            entry
            for entry in entries
            if isinstance(entry.get("html_url"), str)
            and entry["html_url"].casefold() == source.casefold()
            and (self.gate._review_login(entry) == "coderabbitai")
            and isinstance(entry.get("user"), dict)
            and (entry["user"].get("type") == "Bot")
            and (type(entry["user"].get("id")) is int)
            and (entry["user"]["id"] > 0)
            and self._clarification_matches_head(self.gate._review_body(entry), head)
        ]

    def _clarification_matches_head(self, body: str, head: str) -> bool:
        if self._review_limit_reported(body):
            ends = LIMIT_REVIEW_RANGE.findall(body)
            if ends:
                return all(end.lower() == head for end in ends)
        return head in body

    @staticmethod
    def _is_coderabbit_notice(notice: dict) -> bool:
        user = notice.get("user")
        return (isinstance(user, dict) and user.get("id") == 136622811
                and type(user.get("id")) is int and user.get("login") == "coderabbitai[bot]"
                and user.get("type") == "Bot")

    def _included_quota_notice(self, entries: list[dict], source: str) -> dict | None:
        selected = [item for item in entries if item.get("html_url") == source]
        if len(selected) != 1 or not self._is_coderabbit_notice(selected[0]):
            return None
        return selected[0]

    def _elapsed_quota_notice(self, notice: dict) -> datetime | None:
        match = INCLUDED_QUOTA_NOTICE.fullmatch(self.gate._review_body(notice))
        if match is None or (cooldown := int(match["minutes"])) > 10080:
            return None
        response = self.gate._codex_event_time(notice.get("created_at"))
        if response is None or self.gate._codex_event_time(notice.get("updated_at")) != response:
            return None
        if self.clock.now(UTC) - response < timedelta(minutes=max(60, cooldown)):
            return None
        return response

    def _adjacent_coderabbit_invocations(self, entries: list[dict], response: datetime) -> list[dict]:
        # A competing or edited invocation makes the source association unknown.
        invocations = []
        for item in entries:
            created = self.gate._codex_event_time(item.get("created_at"))
            if created is None:
                return []
            if not response - timedelta(seconds=60) <= created <= response:
                continue
            if self.gate._codex_event_time(item.get("updated_at")) != created:
                return []
            if "@coderabbitai" in self.gate._review_body(item).casefold():
                invocations.append(item)
        return invocations

    def _verified_quota_request(
        self, invocations: list[dict], actor: dict, prefix: str, head: str, response: datetime,
    ) -> dict | None:
        requests = self.actor_requests(
            invocations, actor, prefix + "#issuecomment-", {self.request_text("coderabbitai", head, False)})
        if len(invocations) != 1 or len(requests) != 1:
            return None
        request = requests[0]
        if self.gate._codex_event_time(request["created_at"]) >= response:
            return None
        return request

    def request_bound_quota_source(
        self, entries: list[dict], source: str, head: str, actor: dict | None,
    ) -> list[dict]:
        if actor is None:
            return []
        prefix, separator, suffix = source.partition("#issuecomment-")
        if not separator or not suffix.isdigit():
            return []
        notice = self._included_quota_notice(entries, source)
        if notice is None or (response := self._elapsed_quota_notice(notice)) is None:
            return []
        invocations = self._adjacent_coderabbit_invocations(entries, response)
        request = self._verified_quota_request(invocations, actor, prefix, head, response)
        # Both records must pass the existing pre-mutation source comparison.
        return [{**notice, "retry_request_binding": request}] if request is not None else []

    @staticmethod
    def _review_limit_reported(body: str) -> bool:
        if "Action not completed" in body and "Review rate limited." in body:
            return True
        return (all(marker in body for marker in INCLUDED_LIMIT_MARKERS)
                and INCLUDED_LIMIT_COOLDOWN.search(body) is not None)

    def _retry_delay_elapsed(self, entry: dict) -> bool:
        try:
            response = self.clock.fromisoformat(entry.get("updated_at", entry["created_at"]))
        except (KeyError, AttributeError, TypeError, ValueError):
            return False
        return response.tzinfo is not None and self.clock.now(UTC) - response >= timedelta(hours=1)

    def retry_sources(
        self, entries: list[dict], source: str, head: str, actor: dict | None = None,
    ) -> list[dict]:
        """Admit a delayed retry after an authenticated current-head review failed."""
        candidates = self.clarification_sources(entries, source, head)
        admitted = [entry for entry in candidates
                    if self._review_limit_reported(self.gate._review_body(entry)) and self._retry_delay_elapsed(entry)]
        return admitted or self.request_bound_quota_source(entries, source, head, actor)

    def _mentions_review_invocation(self, item: dict, source: str) -> bool:
        prefix = ("<!-- coderabbit-ai-generated:v1 -->\n\n"
                  "<!-- This is an auto-generated reply by CodeRabbit -->\n"
                  "<!-- CodeRabbit review command invocation: v2:")
        return item.get("html_url") == source and self.gate._review_body(item).startswith(prefix)

    def selected_sources(
        self, root: Path, entries: list[dict], source: str, head: str, clarify: bool,
    ) -> list[dict]:
        if clarify:
            return self.clarification_sources(entries, source, head)
        selected = self.retry_sources(entries, source, head)
        if selected or not any(self._mentions_review_invocation(item, source) for item in entries):
            return selected
        return self.retry_sources(entries, source, head, self.actor_reader(root))

    def _reinspection_target(self, args: argparse.Namespace) -> ReinspectionTarget:
        source = args.reinspect_source
        url = f"https://github.com/{args.repo}/pull/{args.pr}"
        issue_prefix, inline_prefix = f"{url}#issuecomment-", f"{url}#discussion_r"
        if not isinstance(source, str) or not self._allows_coderabbit_reinspection(args):
            raise ValueError(REINSPECTION_SOURCE_ERROR)
        inline = source.casefold().startswith(inline_prefix.casefold())
        review_prefix = url + "#pullrequestreview-"
        formal = _repository_url(source[:len(review_prefix)], "https://github.com/", args.repo,
                                 f"/pull/{args.pr}#pullrequestreview-")
        prefix = review_prefix if formal else inline_prefix if inline else issue_prefix
        suffix = source[len(prefix):]
        if not source.casefold().startswith(prefix.casefold()) or re.fullmatch(r"[1-9][0-9]*", suffix) is None:
            raise ValueError(REINSPECTION_SOURCE_ERROR)
        return ReinspectionTarget(url, issue_prefix, source, inline, suffix, formal)

    @staticmethod
    def _allows_coderabbit_reinspection(args: argparse.Namespace) -> bool:
        return (args.reviewer == "coderabbitai" and not args.clarify and not args.clarify_source
                and not getattr(args, "retry_unavailable_source", None))

    def _authenticated_coderabbit(self, entry: dict) -> bool:
        user = entry.get("user")
        return (isinstance(user, dict) and self.gate._review_login(entry) == "coderabbitai"
                and user.get("type") == "Bot" and type(user.get("id")) is int and user["id"] > 0)

    def _matches_formal_source(self, item: dict, target: ReinspectionTarget, args, head: str) -> bool:
        return (
            self._is_coderabbit_notice(item)
            and type(item.get("id")) is int and str(item["id"]) == target.suffix
            and _repository_url(item.get("html_url"), "https://github.com/", args.repo,
                                f"/pull/{args.pr}#pullrequestreview-{target.suffix}")
            and _repository_url(item.get("pull_request_url"), "https://api.github.com/repos/", args.repo,
                                f"/pulls/{args.pr}")
            and item.get("state") == "COMMENTED" and item.get("commit_id") == head
            and self.gate._review_sha(item) == head
            and item.get("updated_at", item.get("submitted_at")) == item.get("submitted_at")
            and bool(self.gate._codex_event_time(item.get("submitted_at")))
        )

    @staticmethod
    def _formal_warning(body: str, base: str, head: str) -> bool:
        """Only a published, full-range warning can initiate another inspection."""
        if not isinstance(body, str) or not body.startswith("<!-- coderabbit-ai-generated:v1 -->\n"):
            return False
        ranges = re.findall(r"^Reviewing files .*$", body, re.MULTILINE)
        return (
            ranges == [f"Reviewing files that changed from the base of the PR and between {base} and {head}."]
            and _failed_table(body) and body.count("<!-- coderabbit-review-publication ") == 1
            and PUBLICATION.search(body) is not None
        )

    def _unchanged_publication(self, root, review) -> bool:
        node = review.get("node_id")
        if not isinstance(node, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", node):
            return False
        query = "query($id:ID!){node(id:$id){... on PullRequestReview{id url body submittedAt lastEditedAt state}}}"
        cmd = ["gh", "api", "graphql", "--hostname", "github.com", "-f", "query=" + query, "-f", "id=" + node]
        result = self.gate.run_command(cmd, root, check=False)
        expected = {"id": node, "url": review["html_url"], "body": review["body"], "state": "COMMENTED",
                    "submittedAt": review["submitted_at"], "lastEditedAt": None}
        return result.returncode == 0 and json.loads(result.stdout) == {"data": {"node": expected}}

    def _formal_evidence(self, root, args, head, target, pr) -> ReinspectionEvidence:
        matches = [r for r in pr["reviews"] if self.comment_matches(r, target.source) or str(r.get("id")) == target.suffix]
        if len(matches) != 1 or not self._matches_formal_source(matches[0], target, args, head):
            raise ValueError(REINSPECTION_CONCERN_ERROR)
        review = matches[0]
        if not self._formal_warning(review.get("body"), pr["baseRefOid"], head) or not self._unchanged_publication(root, review):
            raise ValueError(REINSPECTION_CONCERN_ERROR)
        if "CodeRabbit" not in self.gate.outstanding_bot_concerns([review], [], [], head):
            raise ValueError(REINSPECTION_CONCERN_ERROR)
        inline, error = self.gate.review_comments(root, args.pr)
        if error:
            raise ValueError(error)
        submitted = self.gate._codex_event_time(review["submitted_at"])
        return ReinspectionEvidence(review, inline, submitted, submitted)

    def _inline_reinspection_entry(self, entry: dict, target: ReinspectionTarget, args: argparse.Namespace, head: str) -> bool:
        api_url = f"https://api.github.com/repos/{args.repo}/pulls/{args.pr}"
        reply_url, body = entry.get("pull_request_url"), entry.get("body")
        return (
            type(entry.get("id")) is int and entry["id"] == int(target.suffix)
            and entry.get("in_reply_to_id") is None
            and self.gate._review_sha(entry) == head and entry.get("original_commit_id") == head
            and isinstance(reply_url, str) and reply_url.casefold() == api_url.casefold()
            and self._authenticated_coderabbit(entry)
            and isinstance(body, str) and bool(body.strip())
        )

    def _select_reinspection_concern(
        self, target: ReinspectionTarget, args: argparse.Namespace, head: str, inline: list[dict], entries: list[dict],
    ) -> dict:
        if target.inline:
            admitted = [item for item in inline if self.comment_matches(item, target.source)]
        else:
            admitted = self.clarification_sources(entries, target.source, head)
        if len(admitted) != 1 or (target.inline and not self._inline_reinspection_entry(admitted[0], target, args, head)):
            raise ValueError(REINSPECTION_CONCERN_ERROR)
        return admitted[0]

    def _load_reinspection_evidence(
        self, root: Path, args: argparse.Namespace, head: str, entries: list[dict], target: ReinspectionTarget,
    ) -> ReinspectionEvidence:
        inline, error = self.gate.review_comments(root, args.pr)
        if error:
            raise ValueError(error)
        concern = self._select_reinspection_concern(target, args, head, inline, entries)
        created = self.gate._codex_event_time(concern.get("created_at"))
        updated = self.gate._codex_event_time(concern.get("updated_at"))
        if not created or not updated or updated < created:
            raise ValueError("reinspection concern timestamps are unavailable or inconsistent")
        if not self._is_reinspection_concern(concern, target.inline, head):
            raise ValueError("reinspection source is not a review concern")
        return ReinspectionEvidence(concern, inline, created, updated)

    def _is_reinspection_concern(self, concern: dict, inline: bool, head: str) -> bool:
        return "CodeRabbit" in self.gate.outstanding_bot_concerns(
            [], [concern] if inline else [], [] if inline else [concern], head,
        )

    def _original_inspection_bodies(self, head: str) -> set[str]:
        body = self.request_text("coderabbitai", head, False)
        historical = self.historical_text(body)
        return {body, historical, body.replace("\n\n", " ", 1), historical.replace("\n\n", " ", 1)}

    def _reusable_inspection_bodies(self, head: str, source: str) -> set[str]:
        body = self.gate.reinspection_request_body(head, source)
        historical = self.historical_text(body)
        return {body, historical, historical.replace("\n\n", " ", 1)}

    def _require_reinspection_history(
        self, entries: list[dict], actor: dict, target: ReinspectionTarget, evidence: ReinspectionEvidence, head: str,
    ) -> None:
        originals = self.actor_requests(entries, actor, target.issue_prefix, self._original_inspection_bodies(head))
        if not any(self.gate._codex_event_time(item["created_at"]) < evidence.created for item in originals):
            raise ValueError("reinspection concern must follow an authenticated current-head inspection request")
        reusable = self._reusable_inspection_bodies(head, evidence.entry["html_url"])
        for item in entries:
            self._check_following_review_request(item, actor, target, evidence, reusable)

    def _check_following_review_request(
        self, item: dict, actor: dict, target: ReinspectionTarget, evidence: ReinspectionEvidence, reusable: set[str],
    ) -> None:
        body = item.get("body")
        if not isinstance(body, str) or FULL_REVIEW_INVOCATION.match(body) is None:
            return
        if body in reusable:
            self._require_reusable_request(item, actor, target.issue_prefix, reusable, evidence.updated)
        elif target.inline or target.formal or self._has_coderabbit_summary([evidence.entry]):
            self._require_older_inline_request(item, target.issue_prefix, evidence.created)

    def _require_reusable_request(self, item: dict, actor: dict, prefix: str, bodies: set[str], updated: datetime) -> None:
        if not self.actor_requests([item], actor, prefix, bodies):
            raise ValueError("existing source-bound request is not authenticated and unedited")
        if self.gate._codex_event_time(item["created_at"]) <= updated:
            raise ValueError("existing source-bound request does not follow the current finding")

    def _require_older_inline_request(self, item: dict, prefix: str, concern_created: datetime) -> None:
        # An older inline finding cannot be reused after a subsequent full review request.
        url = item.get("html_url")
        started = self.gate._codex_event_time(item.get("created_at"))
        changed = self.gate._codex_event_time(item.get("updated_at"))
        if (not isinstance(url, str) or not url.casefold().startswith(prefix.casefold())
                or re.fullmatch(r"[1-9][0-9]*", url[len(prefix):]) is None
                or not started or not changed or changed < started or changed >= concern_created):
            raise ValueError("inline reinspection concern must be later than every full-review request")

    def _current_reinspection_pr(
        self, root: Path, args: argparse.Namespace, head: str, target: ReinspectionTarget,
        receipt_base: tuple[str, str] | None,
    ) -> dict:
        pr, error = self.gate.gh_pr(root, number=args.pr, for_export=True)
        if (error or not pr or pr.get("state") != "OPEN" or pr.get("headRefOid") != head
                or str(pr.get("url", "")).casefold() != target.url.casefold()):
            raise ValueError(error or "reinspection PR identity or head changed")
        if (pr.get("baseRefName"), pr.get("baseRefOid")) != receipt_base:
            raise ValueError("reinspection PR base no longer matches the inspection receipt")
        self._require_outstanding_coderabbit_concern(root, pr, head)
        return pr

    def _require_outstanding_coderabbit_concern(self, root: Path, pr: dict, head: str) -> None:
        lane = self.gate.reviews_lane(root, pr, head)
        if "CodeRabbit" not in lane.get("details", {}).get("outstanding_bot_concerns", []):
            raise ValueError("CodeRabbit no longer has a verified outstanding review concern")
        if not isinstance(pr.get("reviews"), list):
            raise ValueError("reinspection formal review inventory is unavailable")  # noqa: TRY004 -- blocked evidence

    def _edited_source(self, target, evidence):
        if target.inline or target.formal or not self._has_coderabbit_summary([evidence.entry]):
            return False
        body = evidence.entry["body"]
        return "Failed checks:" in body or (
            "<!-- recent_review_status_start -->" in body and "<!-- recent_review_start -->" not in body
            and "<!-- final_review_risk_coverage:" in body and "<!-- pre_merge_checks_walkthrough_start -->" in body
        )

    def _has_coderabbit_summary(self, entries: list[dict]) -> bool:
        marker = "<!-- This is an auto-generated comment: summarize by coderabbit.ai -->"
        return any(self.gate._review_login(item) == "coderabbitai" and marker in self.gate._review_body(item)
                   for item in entries)

    def _reinspection_completion_snapshot(
        self, root: Path, repo: str, pr: dict, head: str, inline: list[dict], entries: list[dict],
    ) -> dict | None:
        has_summary = self._has_coderabbit_summary(entries)
        statuses = self.gate._coderabbit_statuses(root, repo, head) if has_summary else None
        if has_summary and statuses is None:
            raise ValueError("CodeRabbit completion status inventory unavailable")
        completion, error = self.gate.coderabbit_completion_review(root, pr, head, inline, entries)
        if error:
            raise ValueError(error)
        verified, error = self.gate._codex_completion_snapshot(root, pr, inline, entries, None, repo)
        if not verified:
            raise ValueError(error or "reinspection review inventory unavailable")
        self._require_same_completion_statuses(root, repo, head, has_summary, statuses)
        return completion

    def _require_same_completion_statuses(self, root: Path, repo: str, head: str, has_summary: bool, statuses) -> None:
        if has_summary and self.gate._coderabbit_statuses(root, repo, head) != statuses:
            raise ValueError("CodeRabbit completion status inventory changed or became unavailable")

    def _selected_comment_evidence(self, items: list[dict], selected: dict | None, head: str) -> list[dict]:
        return [item for item in items if item == selected
                or self.gate._bot_review_is_acceptable({**item, "state": "COMMENTED"}, head)]

    def _selected_reviews(self, pr, head, selected):
        return [item for item in pr["reviews"] if item == selected or self.gate._bot_review_is_acceptable(item, head)]

    def _require_uncleared_reinspection(
        self, pr: dict, entries: list[dict], head: str, evidence: ReinspectionEvidence,
        target: ReinspectionTarget, completion: dict | None,
    ) -> None:
        concern = evidence.entry
        if completion is not None and completion.get("html_url") == concern.get("html_url"):
            raise ValueError(REINSPECTION_CLEARED_ERROR)
        # Other concerns cannot reopen a specifically selected concern after clearance.
        reviews = self._selected_reviews(pr, head, concern if target.formal else None)
        inline_entries = self._selected_comment_evidence(evidence.inline, concern if target.inline else None, head)
        comments = self._selected_comment_evidence(entries, None if target.inline or target.formal else concern, head)
        if completion is not None:
            comments.append(completion)
        if "CodeRabbit" not in self.gate.outstanding_bot_concerns(reviews, inline_entries, comments, head):
            raise ValueError(REINSPECTION_CLEARED_ERROR)

    def reinspection_source(self, root: Path, args: argparse.Namespace, head: str,
                            entries: list[dict], receipt_base: tuple[str, str] | None) -> dict:
        """Admit one new inspection for a later, still-outstanding CodeRabbit concern."""
        target = self._reinspection_target(args)
        pr = self._current_reinspection_pr(root, args, head, target, receipt_base) if target.formal else None
        evidence = (self._formal_evidence(root, args, head, target, pr) if pr else
                    self._load_reinspection_evidence(root, args, head, entries, target))
        if self._edited_source(target, evidence):
            pr = self._current_reinspection_pr(root, args, head, target, receipt_base)
            evidence = evidence._replace(created=self.gate._edited_warning_start(root, args.repo, head, evidence.entry, pr))
        self._require_reinspection_history(entries, self.actor_reader(root), target, evidence, head)
        pr = pr or self._current_reinspection_pr(root, args, head, target, receipt_base)
        completion = self._reinspection_completion_snapshot(root, args.repo, pr, head, evidence.inline, entries)
        self._require_uncleared_reinspection(pr, entries, head, evidence, target, completion)
        return evidence.entry
