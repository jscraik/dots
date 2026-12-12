"""Authenticate Codex retry sources and provider event chronology."""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import NamedTuple, TypeGuard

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


class CodexRetryEvidence:
    def __init__(
        self, gate, actor_reader, request_text, retry_text, actor_requests, comment_matches,
        comment_belongs: Callable[[object, str], TypeGuard[str]],
    ):
        self.gate = gate
        self.actor_reader = actor_reader
        self.request_text = request_text
        self.retry_text = retry_text
        self.actor_requests = actor_requests
        self.comment_matches = comment_matches
        self.comment_belongs = comment_belongs

    def _decode_codex_state(self, value: str):
        return json.loads(value, object_pairs_hook=self.gate._unique_provider_object)

    def pending_codex_summary(self, body: str, head: str) -> bool:
        """Unknown content must still block a pending retry."""
        match = PENDING_CODEX_SUMMARY.fullmatch(body)
        if not match:
            return False
        try:
            state = self._decode_codex_state(match[1])
        except (ValueError, TypeError):
            return False
        if not isinstance(state, dict) or set(state) != CODEX_REVIEW_STATE_KEYS:
            return False
        pending = self._codex_activity_state(head, "running", None)
        unstarted = dict.fromkeys(pending)
        return state["code_review"] == pending and state["security_review"] in (unstarted, pending)

    @staticmethod
    def _codex_activity_state(head: str, status: str, findings: bool | None) -> dict:
        return {"commit_sha": head, "has_any_findings": findings,
                "has_unresolved_findings": findings, "status": status}

    def _codex_failure_state_is_exact(self, state: object, head: str) -> bool:
        if not isinstance(state, dict) or set(state) != CODEX_REVIEW_STATE_KEYS:
            return False
        if any(not self._codex_activity_has_findings_flags(item) for item in state.values()):
            return False
        return state["code_review"] == self._codex_activity_state(head, "failed", True)

    @staticmethod
    def _codex_activity_has_findings_flags(activity: object) -> bool:
        return isinstance(activity, dict) and all(
            type(activity.get(key)) is bool for key in ("has_any_findings", "has_unresolved_findings")
        )

    def _codex_security_activity_head(self, security: object, args: argparse.Namespace) -> str | None:
        if not isinstance(security, dict) or set(security) != SECURITY_ACTIVITY_KEYS:
            return None
        head, repository = security["headSha"], security["repository"]
        if not isinstance(head, str) or not self.gate.SHA_RE.fullmatch(head):
            return None
        if (security["blockingSeverityThreshold"] not in ("P0", "P1", "P2", "P3")
                or security["mergeGateEnabled"] is not False or security["status"] != "completed"):
            return None
        if type(security["pullRequestNumber"]) is not int or security["pullRequestNumber"] != args.pr:
            return None
        if not isinstance(repository, str) or repository.casefold() != args.repo.casefold():
            return None
        return head

    def _failed_codex_activity_has_exact_commits(self, match: re.Match[str], args: argparse.Namespace, head: str) -> bool:
        try:
            state, security = (self._decode_codex_state(match[i]) for i in (1, 2))
        except (ValueError, TypeError):
            return False
        if not self._codex_failure_state_is_exact(state, head):
            return False
        security_head = self._codex_security_activity_head(security, args)
        return (security_head is not None and head.startswith(match[4])
                and security_head.startswith(match[6])
                and state["security_review"] == self._codex_activity_state(security_head, "completed", False))

    def _failed_codex_activity_chronology(
        self, match: re.Match[str], entry: dict, failure: dict, request_time: datetime,
    ) -> bool:
        completed = self.gate._codex_event_time(match[3])
        security_time = self.gate._codex_event_time(match[5])
        updated = self.gate._codex_event_time(entry.get("updated_at"))
        failed_at = self.gate._codex_event_time(failure.get("created_at"))
        return bool(completed and security_time and updated and failed_at
                    and security_time <= completed and request_time <= completed < failed_at
                    and updated < failed_at
                    and (completed <= updated or completed.replace(microsecond=0) == updated))

    def failed_codex_activity(
        self, entry: dict, failure: dict, args: argparse.Namespace, head: str, request_time: datetime,
    ) -> bool:
        """Bind a failed activity envelope to the later quota failure."""
        prefix = f"https://github.com/{args.repo}/pull/{args.pr}#issuecomment-"
        if entry.get("user") != failure.get("user") or not self.comment_belongs(entry.get("html_url"), prefix):
            return False
        match = FAILED_CODEX_ACTIVITY.fullmatch(self.gate._review_body(entry))
        return (match is not None and self._failed_codex_activity_has_exact_commits(match, args, head)
                and self._failed_codex_activity_chronology(match, entry, failure, request_time))

    @staticmethod
    def _permits_codex_retry(args: argparse.Namespace) -> bool:
        return (args.reviewer == "codex" and not args.clarify and args.clarify_source is None
                and getattr(args, "retry_unavailable_source", None) is None
                and getattr(args, "reinspect_source", None) is None)

    def _codex_retry_failure(self, entries: list[dict], args: argparse.Namespace, prefix: str, head: str) -> tuple[dict, datetime]:
        source = args.retry_source
        if not self._permits_codex_retry(args) or not self.comment_belongs(source, prefix):
            raise ValueError(CODEX_RETRY_SOURCE_ERROR)
        matches = [entry for entry in entries if self.comment_matches(entry, source)]
        if len(matches) != 1:
            raise ValueError("quota retry requires one authenticated Codex service-failure source")
        failure = matches[0]
        created, updated = (self.gate._codex_event_time(failure.get(key)) for key in ("created_at", "updated_at"))
        if (not self._authenticated_codex_failure(failure) or not created or not updated or updated < created
                or not self._codex_unavailability(self.gate._review_body(failure), head)):
            raise ValueError("quota retry requires an authenticated standalone Codex service failure")
        return failure, created

    @staticmethod
    def _authenticated_codex_failure(entry: dict) -> bool:
        user = entry.get("user")
        return (isinstance(user, dict) and user.get("login") == f"{CODEX_REVIEW_LOGIN}[bot]"
                and user.get("type") == "Bot" and type(user.get("id")) is int and user["id"] > 0)

    def _codex_unavailability(self, body: str, head: str) -> bool:
        return (self.gate._bot_response_is_only_unavailability(body, login=CODEX_REVIEW_LOGIN)
                and not self.gate._body_has_other_head(body, head))

    def _created_comment_order(self, entry: dict, prefix: str) -> tuple[datetime, int]:
        return self.gate._codex_event_time(entry["created_at"]), int(entry["html_url"][len(prefix):])

    def _codex_quota_history(
        self, entries: list[dict], actor: dict, head: str, prefix: str, failure: dict, created: datetime,
    ) -> CodexQuotaHistory:
        failure_order = created, int(failure["html_url"][len(prefix):])
        initial = self.actor_requests(entries, actor, prefix, {self.request_text("codex", head, False)})
        prior = [entry for entry in initial if self._created_comment_order(entry, prefix) < failure_order]
        if not prior:
            raise ValueError("quota source must follow an authenticated exact current-head request")
        request_time, request_id = max(self._created_comment_order(entry, prefix) for entry in prior)
        retries = self.actor_requests(entries, actor, prefix, {self.retry_text(head, failure["html_url"])})
        later_retries = [entry for entry in retries if self._created_comment_order(entry, prefix) > failure_order]
        return CodexQuotaHistory(failure, created, prefix, request_time, request_id, prior, later_retries)

    def _codex_event_chronology(self, entry: dict, response: bool) -> tuple[datetime, datetime]:
        created = self.gate._codex_event_time(entry.get("created_at"))
        event_time = self.gate._codex_event_time(entry.get("updated_at")) if response else created
        if not created or not event_time or event_time < created:
            raise ValueError("Codex request or response chronology is unavailable")
        return created, event_time

    def _is_older_tied_codex_event(
        self, entry: dict, created: datetime, event_time: datetime, history: CodexQuotaHistory,
    ) -> bool:
        url = entry.get("html_url")
        return (event_time == created == history.request_time and self.comment_belongs(url, history.prefix)
                and int(url[len(history.prefix):]) < history.request_id)

    def _codex_response_is_admitted(
        self, entry: dict, body: str, event_time: datetime, args: argparse.Namespace, head: str, history: CodexQuotaHistory,
    ) -> bool:
        if self.failed_codex_activity(entry, history.failure, args, head, history.request_time):
            return True
        return (event_time < history.created or bool(history.retries)) and self.pending_codex_summary(body, head)

    def _require_codex_event_order(self, entry: dict, args: argparse.Namespace, head: str, history: CodexQuotaHistory) -> None:
        if entry == history.failure:
            return
        body = self.gate._review_body(entry)
        request = CODEX_REVIEW_REQUEST.search(body) is not None
        response = self.gate._review_login(entry) == CODEX_REVIEW_LOGIN
        if not request and not response:
            return
        created, event_time = self._codex_event_chronology(entry, response)
        if event_time < history.request_time or entry in history.prior:
            return
        if response and self._codex_response_is_admitted(entry, body, event_time, args, head, history):
            return
        self._require_no_intervening_codex_event(entry, body, request, created, event_time, head, history)

    def _require_no_intervening_codex_event(
        self, entry: dict, body: str, request: bool, created: datetime, event_time: datetime,
        head: str, history: CodexQuotaHistory,
    ) -> None:
        if self._is_older_tied_codex_event(entry, created, event_time, history) or entry in history.retries:
            return
        if event_time <= history.created or request or not self._codex_unavailability(body, head):
            raise ValueError(CODEX_RETRY_ORDER_ERROR)

    def _require_codex_retry_hosted_pr(self, root: Path, args: argparse.Namespace, head: str, url: str) -> None:
        pr, error = self.gate.gh_pr(root, number=args.pr, for_export=True)
        if (error or not pr or pr.get("state") != "OPEN" or pr.get("headRefOid") != head
                or str(pr.get("url", "")).casefold() != url.casefold()):
            raise ValueError(error or "quota retry PR identity or head changed")
        if not isinstance(pr.get("reviews"), list):
            raise ValueError("quota retry formal review inventory is unavailable")  # noqa: TRY004 -- blocked evidence
        self._require_no_current_codex_review(pr["reviews"], head)

    def _require_no_current_codex_review(self, reviews: list[dict], head: str) -> None:
        for review in reviews:
            if self.gate._review_login(review) != CODEX_REVIEW_LOGIN:
                continue
            reviewed_head = self.gate._review_sha(review)
            if not isinstance(reviewed_head, str) or not self.gate.SHA_RE.fullmatch(reviewed_head):
                raise ValueError("quota retry formal review commit identity is unavailable")
            if reviewed_head == head:
                raise ValueError("quota retry cannot repeat an existing current-head Codex review")

    def quota_retry_source(self, root: Path, args: argparse.Namespace, head: str, entries: list[dict]) -> dict:
        """Admit one Codex retry after authenticated failure and this head's request."""
        url = f"https://github.com/{args.repo}/pull/{args.pr}"
        prefix = f"{url}#issuecomment-"
        failure, created = self._codex_retry_failure(entries, args, prefix, head)
        history = self._codex_quota_history(entries, self.actor_reader(root), head, prefix, failure, created)
        for entry in entries:
            self._require_codex_event_order(entry, args, head, history)
        self._require_codex_retry_hosted_pr(root, args, head, url)
        return failure
