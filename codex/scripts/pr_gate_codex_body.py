"""PR readiness codex body."""

from __future__ import annotations

import json
import re
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()


_CODEX_ABOUT_GITHUB_INTRO = (
    '<details> <summary>ℹ️ About Codex in GitHub</summary> <br/> '
    '[Your team has set up Codex to review pull requests in this repo]'
    '(https://chatgpt.com/codex/cloud/settings/general). Reviews are triggered when you '
    '- Open a pull request for review - Mark a draft as ready - Comment "@codex review". '
    'If Codex has suggestions, it will comment; otherwise it will react with 👍. '
)
_CODEX_ABOUT_GITHUB_COMPACT_FOOTER = _CODEX_ABOUT_GITHUB_INTRO + '</details>'
_CODEX_ABOUT_GITHUB_FOOTER = _CODEX_ABOUT_GITHUB_INTRO + (
    'Codex can also answer questions or update the PR. Try commenting '
    '"@codex address that feedback". </details>'
)


_CODEX_NATIVE_RECEIPT_FOOTERS = (_CODEX_ABOUT_GITHUB_FOOTER, _CODEX_ABOUT_GITHUB_COMPACT_FOOTER)

_CODEX_VIEW_TASK_FOOTER_RE = re.compile(
    r"\[View task →\]\(https://chatgpt\.com/s/cd_[A-Za-z0-9]+\)"
)


def _codex_clearance_footer(remainder: str) -> bool:
    """True when trailing text is only Codex's known auto-appended footer."""
    normalized = " ".join(remainder.split())
    if not normalized:
        return True
    view_task = _CODEX_VIEW_TASK_FOOTER_RE.fullmatch(normalized)
    if view_task:
        return True
    if normalized == _CODEX_ABOUT_GITHUB_FOOTER:
        return True
    combined = re.fullmatch(
        r"(\[View task →\]\(https://chatgpt\.com/s/cd_[A-Za-z0-9]+\)) (.+)",
        normalized,
    )
    return bool(combined and combined[2] == _CODEX_ABOUT_GITHUB_FOOTER)


def _codex_receipt_body(body: str) -> str:
    """Remove one exact provider receipt prefix, retaining all report content."""
    stripped = re.sub(r"\A<!-- codex-review-receipt:v1 -->\r?\n(?:[ \t]*\r?\n)+", "", body, count=1)
    return stripped if "<!-- codex-review-receipt:" not in stripped else body


def _codex_no_findings_reply(body: str, head_sha: str | None) -> bool:
    """Accept exact full-sha clearance plus optional known Codex footer only."""
    return CodexNoFindingsReplyContext(body, head_sha).evaluate()


class CodexNoFindingsReplyContext:
    def __init__(self, body, head_sha):
        self.body = body
        self.head_sha = head_sha

    def evaluate(self):
        if (decision := self.parse_lines()) is not _NEXT:
            return decision
        return api._codex_clearance_footer("\n".join(self.lines[self.first_index + 1 :]))

    def parse_lines(self):
        self.lines = api._codex_receipt_body(self.body).splitlines()
        self.first_index = next((index for index, line in enumerate(self.lines) if line.strip()), None)
        if self.first_index is None:
            return False
        statement = re.fullmatch('No findings for ([0-9a-f]{40}|[0-9a-f]{64})\\.', self.lines[self.first_index].strip())
        if not statement:
            return False
        sha = statement[1].lower()
        if self.head_sha is None:
            if not re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}', sha):
                return False
        elif sha != self.head_sha.lower():
            return False
        return _NEXT


def _codex_no_findings_report(body: str, head_sha: str | None) -> bool:
    """Recognise the complete fixed positive layout, optionally head-bound."""
    report = re.fullmatch(
        r"Codex Review: Didn't find any major issues\. "
        r"(?:Already looking forward to the next diff\.|Keep them coming!|"
        r"More of your lovely PRs please\.|Chef's kiss\.|You're on a roll\.|:tada:|Delightful!|"
        r"Breezy!|Swish!|Hooray!|Bravo\.|Keep it up!|Nice work!|:rocket:|:\+1:|Can't wait for the next one!|"
        r"Another round soon, please!|What shall we delve into next\?)"
        r"\s+\*\*Reviewed commit:\*\* `([0-9a-f]{7,40}|[0-9a-f]{64})`\s+(.+?)\s*",
        api._codex_receipt_body(body), re.DOTALL,
    )
    if not report or (head_sha is not None and not head_sha.lower().startswith(report[1])):
        return False
    return " ".join(report[2].split()) in _CODEX_NATIVE_RECEIPT_FOOTERS


def _codex_positive_clearance(body: str, head_sha: str | None) -> bool:
    """Codex-only clearance layouts: fixed report or exact statement + footer."""
    body = body.removeprefix("<!-- codex-review-receipt:v1 -->\n\n")
    return api._codex_no_findings_report(body, head_sha) or api._codex_no_findings_reply(body, head_sha)


def _unique_provider_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate fields in versioned provider metadata."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate provider metadata field")
        result[key] = value
    return result


def _codex_state_summary_body(text: str, *, corroborated_receipts: bool=False) -> tuple[str, str | None]:
    """Validate the observed state envelope before using the existing parser."""
    return CodexStateSummaryBodyContext(text, corroborated_receipts).evaluate()


class CodexStateSummaryBodyContext:
    def __init__(self, text, corroborated_receipts):
        self.text = text
        self.corroborated_receipts = corroborated_receipts

    def evaluate(self):
        if (decision := self.read_marker()) is not _NEXT:
            return decision
        if (decision := self.read_sections()) is not _NEXT:
            return decision
        return self.match_summary()

    def read_marker(self):
        self.marker = '<!-- codex-pull-request-review-summary -->'
        self.match = re.fullmatch(re.escape(self.marker) + ' <!-- codex-review-state:v1 (.*?) --> (.+)', self.text)
        if not self.match:
            return (self.text, None)
        try:
            self.state = json.loads(self.match[1], object_pairs_hook=api._unique_provider_object)
            security = re.search('<!-- codex-security-review:v1 (.*?) -->', self.match[2])
            self.security_metadata = json.loads(security[1], object_pairs_hook=api._unique_provider_object) if security else None
        except (ValueError, TypeError, RecursionError):
            return ('', None)
        if not isinstance(self.state, dict) or set(self.state) != {'code_review', 'security_review'}:
            return ('', None)
        self.code_only = self.state['security_review'] == dict.fromkeys(('commit_sha', 'has_any_findings', 'has_unresolved_findings', 'status'))
        return _NEXT

    def read_sections(self):
        for name, label in (('code_review', '📝 **Code Review**'), ('security_review', '🔒 **Security Review**')):
            item = self.state[name]
            if name == 'security_review' and self.code_only:
                if '🔒 **Security Review**' in self.match[2] or self.security_metadata is not None:
                    return ('', None)
                continue
            unknown_findings = not self.code_only and self.corroborated_receipts and (item.get('has_any_findings') is None) and (item.get('has_unresolved_findings') is None) if isinstance(item, dict) else False
            if not isinstance(item, dict) or set(item) != {'commit_sha', 'has_any_findings', 'has_unresolved_findings', 'status'} or (not isinstance(item['commit_sha'], str)) or (not api.SHA_RE.fullmatch(item['commit_sha'])) or (item['status'] != 'completed') or (not unknown_findings and (item['has_any_findings'] is not False or item['has_unresolved_findings'] is not False)):
                return ('', None)
            row = re.search(re.escape('| ' + label) + ' \\| ✅ \\*\\*Completed\\*\\* <relative-time datetime="[^"]+">[^<]+</relative-time> \\| `([0-9a-f]{7,40}|[0-9a-f]{64})` \\|', self.match[2])
            if not row or not item['commit_sha'].startswith(row[1]):
                return ('', None)
        self.head = self.state['code_review']['commit_sha']
        return _NEXT

    def match_summary(self):
        if not self.code_only and (
            self.state["security_review"]["commit_sha"] != self.head
            or not isinstance(self.security_metadata, dict)
            or self.security_metadata.get("headSha") != self.head
        ):
            return ("", None)
        return (self.marker + " " + self.match[2], self.head)


def _codex_security_findings(body: str) -> str:
    """Describe security evidence after complete layout validation, not clearance."""
    match = re.search(r"<!-- codex-review-state:v1 (.*?) -->", " ".join(body.split()))
    if match is None:
        return "not_reported"  # Legacy activity/reactions prove only code review.
    state = json.loads(match[1], object_pairs_hook=api._unique_provider_object)["security_review"]
    if state["status"] is None:
        return "not_reported"
    return "no_findings" if state["has_any_findings"] is False else "unknown"


def _codex_code_completion(body: str, *, corroborated_receipts: bool=False) -> tuple[str, str] | None:
    """Parse complete provider layouts; security activity never clears code."""
    return CodexCodeCompletionContext(body, corroborated_receipts).evaluate()


class CodexCodeCompletionContext:
    def __init__(self, body, corroborated_receipts):
        self.body = body
        self.corroborated_receipts = corroborated_receipts

    def evaluate(self):
        if (decision := self.normalize_body()) is not _NEXT:
            return decision
        return self.conclude_report()

    def parse_report(self):
        if not self.text.startswith('<!-- codex-pull-request-review-summary --> ' + self.security[0] + ' '):
            return None
        try:
            metadata = json.loads(self.security[1], object_pairs_hook=api._unique_provider_object)
        except (ValueError, TypeError, RecursionError):
            return None
        if not isinstance(metadata, dict) or set(metadata) != {'blockingSeverityThreshold', 'headSha', 'mergeGateEnabled', 'pullRequestNumber', 'repository', 'status'} or (not isinstance(metadata['blockingSeverityThreshold'], str)) or (metadata['blockingSeverityThreshold'] not in {'P0', 'P1', 'P2', 'P3'}) or (not isinstance(metadata['headSha'], str)) or (not api.SHA_RE.fullmatch(metadata['headSha'])) or (metadata['mergeGateEnabled'] is not False) or (metadata['status'] != 'completed') or (type(metadata['pullRequestNumber']) is not int) or (metadata['pullRequestNumber'] < 1) or (not isinstance(metadata['repository'], str)) or (not re.fullmatch('[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', metadata['repository'])):
            return None
        row = re.search('\\| 🔒 \\*\\*Security Review\\*\\* \\| ✅ \\*\\*Completed\\*\\* <relative-time datetime="([^"]+)">\\1</relative-time> \\| `([0-9a-f]{7,40}|[0-9a-f]{64})` \\| (?:Manual request|Automatic|PR opened|New commits|Draft marked ready) \\| ', self.text)
        if not row or api._codex_event_time(row[1]) is None or (not metadata['headSha'].startswith(row[2])) or (not self.text[row.end():].startswith('<details> ')):
            return None
        self.text = self.text[:row.start()] + self.text[row.end():]
        self.text = self.text.replace(self.security[0] + ' ', '', 1)
        return _NEXT

    def normalize_body(self):
        self.text = ' '.join(self.body.split())
        collapsed = '<details> <summary><strong>Codex Review Summary</strong>: ✅ Completed</summary>'
        if collapsed in self.text:
            if self.text.count(collapsed) != 1 or not self.text.endswith(' </details>'):
                return None
            self.text = self.text.removesuffix(' </details>').replace(collapsed, '## Codex Review Summary', 1)
        self.text, self.state_head = api._codex_state_summary_body(self.text, corroborated_receipts=self.corroborated_receipts)
        self.security = re.search('<!-- codex-security-review:v1 (.*?) -->', self.text)
        if self.security:
            if (decision := self.parse_report()) is not _NEXT:
                return decision
        self.report = re.fullmatch('<!-- codex-pull-request-review-summary --> ## Codex Review Summary This comment shows the latest Codex review activity on this pull request\\. \\| Review \\| Status \\| Commit \\| Review trigger \\| \\| --- \\| --- \\| --- \\| --- \\| \\| 📝 \\*\\*Code Review\\*\\* \\| ✅ \\*\\*Completed\\*\\* <relative-time datetime=\\"([^\\"]+)\\">\\1</relative-time> \\| `([0-9a-f]{7,40}|[0-9a-f]{64})` \\| (?:Manual request|Automatic|PR opened|New commits|Draft marked ready) \\| <details> <summary>ℹ️ About Codex in GitHub</summary> <br/> \\[Your team has set up Codex to review pull requests in this repo\\]\\(https://chatgpt\\.com/codex/cloud/settings/general\\)\\. Reviews are triggered when you - Open a pull request for review - Mark a draft as ready - Comment "@codex review" or "@codex security review"\\. Codex reacts with 👀 while any review is running, comments if it has suggestions, and reacts with 👍 once all reviews finish with no findings\\. </details>', self.text)
        return _NEXT

    def conclude_report(self):
        if self.report and api._codex_event_time(self.report[1]) is not None:
            return (self.state_head or self.report[2], self.report[1])
        return None


def _codex_event_time(value: Any) -> api.datetime | None:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z", value):
        return None
    try:
        return api.datetime.fromisoformat(value)
    except ValueError:
        return None


def _codex_service_user(entry: dict[str, Any]) -> bool:
    user = entry.get("user")
    # GitHub reactions serialise this app actor as User, comments as Bot.
    return (isinstance(user, dict) and user.get("login") == "chatgpt-codex-connector[bot]"
            and user.get("type") in {"Bot", "User"}
            and type(user.get("id")) is int and user["id"] > 0)
