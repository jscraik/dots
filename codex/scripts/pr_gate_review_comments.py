"""PR readiness review comments."""

from __future__ import annotations

import json
import re
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()

_SKIP = object()


def recorded_review_entries(pr: dict[str, Any], entries: list[dict[str, Any]], head: str) -> list[dict[str, Any]]:
    """Bind chat replies to unedited authenticated requests; never grant status clearance."""
    return RecordedReviewEntriesContext(pr, entries, head).evaluate()


class RecordedReviewEntriesContext:
    def __init__(self, pr, entries, head):
        self.pr = pr
        self.entries = entries
        self.head = head

    def evaluate(self):
        self.prefix = str(self.pr.get("url") or "") + "#issuecomment-"
        self.requests: list[tuple[Any, int]] = []
        for self.entry in self.entries:
            self.check_entry()
        self.result = []
        for self.entry in self.entries:
            self.read_body()
        return self.result

    def check_entry(self):
        user = self.entry.get('user') or {}
        self.created = api._codex_event_time(self.entry.get('created_at'))
        url = str(self.entry.get('html_url') or '')
        if not isinstance(user.get('login'), str) or not user['login'] or user.get('type') != 'User' or (type(user.get('id')) is not int) or (user['id'] <= 0) or (not self.created) or (not url.startswith(self.prefix)) or (not re.fullmatch('[1-9][0-9]*', url[len(self.prefix):])):
            return _SKIP
        self.body = api._review_body(self.entry)
        for source_url in set(re.findall(re.escape(self.prefix) + '[1-9][0-9]*', self.body)):
            ordinary = api.inspection_request_body('coderabbitai', self.head, False)
            historical = ordinary.replace(f'@coderabbitai full review\n\nIndependently inspect the current PR diff for {self.head}', f'@coderabbitai Clarify your inspection evidence at {source_url} for {self.head}. Confirm whether independent inspection completed; if it did not, identify the gap. Do not repeat inspection')
            current = api.inspection_request_body('coderabbitai', self.head, True, source_url)
            heading = current.replace(f'Only if the recorded review completed and has no actionable comments, reply with exactly `Recorded review status for {self.head}: completed; no actionable comments recorded.` Otherwise report the recorded findings or evidence limits instead of that sentence. ', f'Use the heading `Recorded review status for {self.head}`. ')
            if self.body in {current, heading, historical}:
                self.requests.append((self.created, int(url[len(self.prefix):])))

    def read_body(self):
        self.body = api._review_body(self.entry)
        self.created = api._codex_event_time(self.entry.get('created_at'))
        effective = api._codex_event_time(self.entry.get('updated_at', self.entry.get('created_at')))
        reply_url = str(self.entry.get('html_url') or '')
        reply_id = int(reply_url[len(self.prefix):]) if reply_url.startswith(self.prefix) and re.fullmatch('[1-9][0-9]*', reply_url[len(self.prefix):]) else 0
        bound = bool(self.created and effective and (effective >= self.created) and reply_id)
        previous = [time for time, _ in self.requests if bound and time <= effective]
        chat = bool(api._coderabbit_reply_body(self.body) or self.body.startswith('Recorded review status for ') or api._bot_review_has_explicit_no_findings(self.body, self.head))
        if api._review_login(self.entry) == 'coderabbitai' and chat and (not bound) and self.requests:
            self.entry = {**self.entry, 'record_only_reply': True, 'record_status_unbound': True}
        if api._review_login(self.entry) == 'coderabbitai' and chat and previous:
            self.entry = {**self.entry, 'record_only_reply': True}
        self.result.append(self.entry)


def _coderabbit_action_notification(entry: dict[str, Any]) -> bool:
    """A fixed command acknowledgement supplies neither findings nor clearance."""
    user = entry.get("user")
    if (not isinstance(user, dict) or type(user.get("id")) is not int
        or user["id"] != 136622811 or user.get("login") != "coderabbitai[bot]"
        or user.get("type") != "Bot" or not api._codex_consistent_author(entry)):
        return False
    return re.fullmatch(
        r"<!-- coderabbit-ai-generated:v1 -->\n\n"
        r"<!-- This is an auto-generated reply by CodeRabbit -->\n"
        r"<!-- CodeRabbit review command invocation: v2:[0-9a-f]{64} -->\n"
        r"<details>\n<summary>Action performed</summary>\n<dl>\n<dd>\n<br>\n\n"
        r"Full review finished\.\n\n</dd>\n</dl>\n</details>\n?", api._review_body(entry)) is not None


def _neutral_recorded_reply(entry: dict[str, Any], head: str) -> bool:
    """Recognise only complete benign record-status replies, never findings."""
    if not entry.get('record_only_reply') or entry.get('record_status_unbound'):
        return False
    status = f'Recorded review status for {head}: completed; no actionable comments recorded.'
    body = api._review_body(entry)
    if body == status or api._bot_review_has_explicit_no_findings(body, head):
        return True
    for statement in (status, f'No findings for {head}.'):
        if body == '<!-- This is an auto-generated reply by CodeRabbit -->\n\n' + statement + '\n\n_You are interacting with an AI system._':
            return True
    candidate = {**entry, 'state': 'COMMENTED', 'record_only_reply': False, 'body': body.replace(status, f'No findings for {head}.', 1)}
    return api._bot_review_is_acceptable(candidate, head)


def current_head_bot_comments(comments: list[dict[str, Any]], head_sha: str) -> dict[str, dict[str, Any]]:
    """Return the latest current-head inline review comment for each bot."""
    return CurrentHeadBotCommentsContext(comments, head_sha).evaluate()


class CurrentHeadBotCommentsContext:
    def __init__(self, comments, head_sha):
        self.comments = comments
        self.head_sha = head_sha

    def evaluate(self):
        self.select_comments()
        return self.latest

    def select_comments(self):
        self.latest: dict[str, dict[str, Any]] = {}
        for comment in self.comments:
            user = comment.get('user')
            author = comment.get('author')
            login = user.get('login') if isinstance(user, dict) else author.get('login') if isinstance(author, dict) else ''
            login = str(login or '').removesuffix('[bot]')
            if login not in api.BOT_REVIEWERS or str(comment.get('commit_id') or comment.get('commitOid') or '') != self.head_sha:
                continue
            previous = self.latest.get(login)
            timestamp = str(comment.get('created_at') or comment.get('createdAt') or '')
            previous_timestamp = str(previous.get('created_at') or previous.get('createdAt') or '') if previous else ''
            if api._should_replace_timestamped_candidate(previous, timestamp, previous_timestamp):
                self.latest[login] = comment


def current_head_bot_issue_comments(comments: list[dict[str, Any]], head_sha: str) -> dict[str, dict[str, Any]]:
    """Return each bot's latest relevant issue comment.

    Positive no-findings comments must name the current head later in the
    review lane. Blocked/error responses are relevant even when they do not
    repeat the head, so a newer unbound failure cannot leave stale positive
    evidence selected.
    """
    return CurrentHeadBotIssueCommentsContext(comments, head_sha).evaluate()


class CurrentHeadBotIssueCommentsContext:
    def __init__(self, comments, head_sha):
        self.comments = comments
        self.head_sha = head_sha

    def evaluate(self):
        self.latest: dict[str, dict[str, Any]] = {}
        for self.comment in self.comments:
            self.consider_comment()
        return self.latest

    def consider_comment(self):
        if (decision := self.read_author()) is not _NEXT:
            return decision
        if (decision := self.check_binding()) is not _NEXT:
            return decision

    def read_author(self):
        user = self.comment.get('user')
        author = self.comment.get('author')
        self.login = user.get('login') if isinstance(user, dict) else author.get('login') if isinstance(author, dict) else ''
        self.login = str(self.login or '').removesuffix('[bot]')
        self.body = str(self.comment.get('body') or '')
        if self.login not in api.BOT_REVIEWERS:
            return _SKIP
        if api._codex_informational_report(self.comment) or api._neutral_recorded_reply(self.comment, self.head_sha) or api._coderabbit_action_notification(self.comment):
            return _SKIP
        if self.login == 'coderabbitai' and api._coderabbit_unbound_positive(self.body, self.head_sha):
            return _SKIP
        self.is_current_head = api._body_has_current_head(self.body, self.head_sha) or (self.login == 'chatgpt-codex-connector' and api._codex_positive_clearance(self.body, self.head_sha))
        self.is_blocked = api._bot_review_has_blocked_response(self.body, login=self.login)
        return _NEXT

    def check_binding(self):
        is_bound_to_other_head = api._body_has_other_head(self.body, self.head_sha)
        is_positive = bool(api.BOT_REVIEW_NO_FINDINGS_RE.search(self.body))
        is_relevant = is_positive and self.is_current_head or (self.is_blocked and (not is_bound_to_other_head))
        if not (self.is_current_head or is_relevant):
            return _SKIP
        previous = self.latest.get(self.login)
        timestamp = api._comment_timestamp(self.comment)
        previous_timestamp = api._comment_timestamp(previous) if previous else ""
        if api._should_replace_timestamped_candidate(previous, timestamp, previous_timestamp):
            self.latest[self.login] = self.comment
        return _NEXT


def _comment_timestamp(comment: dict[str, Any]) -> str:
    created = api._ordered_event_time(comment.get("created_at") or comment.get("createdAt"))
    updated = api._ordered_event_time(comment.get("updated_at") or comment.get("updatedAt"))
    return max(created, updated)


def _review_timestamp(review: dict[str, Any]) -> str:
    """Return the latest submitted or updated timestamp, or an empty string."""
    submitted = api._ordered_event_time(review.get("submittedAt") or review.get("submitted_at"))
    updated = api._ordered_event_time(review.get("updatedAt") or review.get("updated_at"))
    return max(submitted, updated)


def _ordered_event_time(value: Any) -> str:
    """Order UTC event times consistently with and without subsecond precision."""
    parsed = api._codex_event_time(value)
    return parsed.isoformat(timespec="microseconds") if parsed else str(value or "")


def _review_blocker_shape_hints(login: str, kind: str, body: str, head: str, *, entry: dict[str, Any] | None=None) -> set[str]:
    """Describe known evidence gaps; hints never grant or remove clearance."""
    return ReviewBlockerShapeHintsContext(login, kind, body, head, entry).evaluate()


class ReviewBlockerShapeHintsContext:
    def __init__(self, login, kind, body, head, entry):
        self.login = login
        self.kind = kind
        self.body = body
        self.head = head
        self.entry = entry

    def evaluate(self):
        if self.kind != 'comment':
            return set()
        if self.login == 'coderabbitai' and '<!-- This is an auto-generated comment: summarize by coderabbit.ai -->' in self.body:
            return self.rabbit_hints()
        if self.login == 'chatgpt-codex-connector' and '<!-- codex-pull-request-review-summary -->' in self.body:
            if (decision := self.inspect_markers()) is not _NEXT:
                return decision
        return set()

    def rabbit_hints(self):
        hints = set()
        marker = '<!-- This is an auto-generated comment: skip review by coderabbit.ai -->'
        if marker in self.body and '> ## Review skipped' in self.body.splitlines():
            hints.add('coderabbit_review_skipped')
        if re.search(r'<!-- final_review_risk_coverage:.*"pathFiltersExcludedFiles"\s*:\s*true', self.body):
            hints.add('coderabbit_filtered_coverage')
        for name in ('walkthrough', 'pre_merge_checks_walkthrough'):
            start, end = (f'<!-- {name}_start -->', f'<!-- {name}_end -->')
            section = re.search(re.escape(start) + '(.*?)' + re.escape(end), self.body, re.DOTALL)
            if self.body.count(start) == self.body.count(end) == 1 and section and section[1].strip():
                hints.add('coderabbit_nonempty_review_sections')
        return hints

    def inspect_markers(self):
        if (decision := self.read_markers()) is not _NEXT:
            return decision
        if (decision := self.classify_body()) is not _NEXT:
            return decision
        return _NEXT

    def read_markers(self):
        markers = re.findall("<!-- codex-review-state:v1 ([^\\n]*?) -->", self.body)
        if len(markers) != 1:
            return set()
        try:
            state = json.loads(markers[0], object_pairs_hook=api._unique_provider_object)
        except (ValueError, TypeError, RecursionError):
            return set()
        if not isinstance(state, dict) or set(state) != {"code_review", "security_review"}:
            return set()
        self.code, self.security = (state["code_review"], state["security_review"])
        self.state_keys = {"commit_sha", "has_any_findings", "has_unresolved_findings", "status"}
        self.app = self.entry.get("performed_via_github_app") if self.entry else None
        return _NEXT

    def classify_body(self):
        if self.split_heads():
            hints = {"codex_code_and_security_heads_differ"}
            flags = ("has_any_findings", "has_unresolved_findings")
            if self.code["commit_sha"] == self.head and any(self.security[key] is None for key in flags):
                hints.add("codex_security_findings_unknown")
            return hints
        hints = self.running_hints()
        code_known = self.matches_state(self.code, "completed", False) or "codex_code_review_in_progress" in hints
        if code_known and self.matches_state(self.security, "completed", None):
            hints.add("codex_security_findings_unknown")
        return hints

    def matches_state(self, row, status, findings):
        return (isinstance(row, dict) and set(row) == self.state_keys
                and row["commit_sha"] == self.head and row["status"] == status
                and row["has_any_findings"] is findings and row["has_unresolved_findings"] is findings)

    def running_hints(self):
        if not (self.body.startswith('<!-- codex-pull-request-review-summary -->\n<!-- codex-review-state:v1 ')
                and self.entry and api._codex_service_user(self.entry) and api._codex_consistent_author(self.entry)
                and self.entry["user"]["type"] == "Bot" and isinstance(self.app, dict)
                and type(self.app.get("id")) is int and self.app["id"] == 1144995
                and self.app.get("slug") == "chatgpt-codex-connector"):
            return set()
        return {f"codex_{lane}_review_in_progress" for lane, row in (("code", self.code), ("security", self.security))
                if self.matches_state(row, "running", None)}

    def split_heads(self):
        """Explain the mismatch without treating either row as clearance."""
        for row in (self.code, self.security):
            if not isinstance(row, dict) or set(row) != self.state_keys or row["status"] != "completed":
                return False
            if not isinstance(row["commit_sha"], str) or not api.SHA_RE.fullmatch(row["commit_sha"]):
                return False
        return self.code["commit_sha"] != self.security["commit_sha"]
