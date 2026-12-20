"""PR readiness reports."""

from __future__ import annotations

import json
import re
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()


def _codex_state_summary_informational(entry: dict[str, Any], body: str) -> bool:
    """Validate the observed state header as neutral activity, never clearance."""
    return CodexStateSummaryInformationalContext(entry, body).evaluate()


class CodexStateSummaryInformationalContext:
    def __init__(self, entry, body):
        self.entry = entry
        self.body = body

    def evaluate(self):
        self.match = re.match(
            "(<!-- codex-pull-request-review-summary -->\\n)<!-- codex-review-state:v1 ([^\\n]+) -->\\n", self.body
        )
        if self.match is None:
            return False
        try:
            if (decision := self.check_state()) is not _NEXT:
                return decision
        except (ValueError, TypeError, KeyError, RecursionError):
            return False

    def unique_object(self, pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("duplicate review state key")
        return value

    def check_state(self):
        if (decision := self.read_state()) is not _NEXT:
            return decision
        if (decision := self.check_security()) is not _NEXT:
            return decision
        return _NEXT

    def read_state(self):
        self.state = json.loads(self.match[2], object_pairs_hook=self.unique_object)
        if not isinstance(self.state, dict) or set(self.state) != {'code_review', 'security_review'}:
            return False
        code_only = self.state['security_review'] == dict.fromkeys(('commit_sha', 'has_any_findings', 'has_unresolved_findings', 'status'))
        summary = self.match[1] + self.body[self.match.end():]
        self.completion = api._codex_code_completion(self.body)
        self.security = re.search('<!-- codex-security-review:v1 (.*?) -->', ' '.join(summary.split()))
        self.source = re.fullmatch('https://[^/]+/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)#issuecomment-[1-9][0-9]*', str(self.entry.get('html_url') or self.entry.get('url') or ''))
        if self.completion is None or self.source is None:
            return False
        if code_only:
            return self.security is None and self.state['code_review']['commit_sha'].startswith(self.completion[0])
        return _NEXT

    def check_security(self):
        if self.security is None:
            return False
        metadata = json.loads(self.security[1], object_pairs_hook=self.unique_object)
        return bool(
            self.state["code_review"]["commit_sha"].startswith(self.completion[0])
            and self.state["security_review"]["commit_sha"] == metadata["headSha"]
            and (metadata["repository"] == self.source[1] + "/" + self.source[2])
            and (metadata["pullRequestNumber"] == int(self.source[3]))
        )


def _codex_security_report(body: str) -> str | None:
    """Identify the trigger of an exact standalone security report."""
    match = re.fullmatch('### 🛡️ Codex Security Review(?P<automatic> · _Automatically triggered_)? Security review completed\\. No security issues were found in this pull request\\. \\*\\*Reviewed commit:\\*\\* `([0-9a-f]{7,64})` \\[View security finding report\\]\\(https://chatgpt\\.com/codex/cloud/tasks/task_[A-Za-z0-9_]+\\) _Only the user who started this review can view the report in Codex\\._ <details> <summary>ℹ️ About Codex security reviews in GitHub</summary> <br/> This is an experimental Codex feature\\. Security reviews are triggered when: - You comment "@codex security review" - A regular code review gets triggered \\(for example, "@codex review" or when a PR is opened\\), and you’re opted in so security review runs alongside code review Once complete, Codex will leave suggestions, or a comment if no findings are found\\. </details>', ' '.join(api._codex_receipt_body(body).split()))
    if match is None:
        return None
    return "automatic" if match["automatic"] else "manual"


def _codex_informational_report(entry: dict[str, Any]) -> bool:
    """Recognise fixed non-finding reports, including stale ones, as neutral."""
    return CodexInformationalReportContext(entry).evaluate()


class CodexInformationalReportContext:
    def __init__(self, entry):
        self.entry = entry

    def evaluate(self):
        if (decision := self.classify_entry()) is not _NEXT:
            return decision
        return self.classify_summary()

    def classify_entry(self):
        if api._review_login(self.entry) != 'chatgpt-codex-connector':
            return False
        report_body = api._codex_receipt_body(api._review_body(self.entry))
        if '<!-- codex-review-state:' in report_body:
            return api._codex_state_summary_informational(self.entry, report_body)
        if api._codex_code_completion(report_body):
            return True
        body = ' '.join(report_body.split())
        if security := api._codex_security_report(api._review_body(self.entry)):
            return security == 'automatic'
        self.summary = re.fullmatch('<!-- codex-pull-request-review-summary --> <!-- codex-security-review:v1 (\\{.+?\\}) --> ## Codex Review Summary This comment shows the latest Codex review activity on this pull request\\. \\| Review \\| Status \\| Commit \\| Review trigger \\| \\| --- \\| --- \\| --- \\| --- \\| \\| 📝 \\*\\*Code Review\\*\\* \\| ✅ \\*\\*Completed\\*\\* <relative-time datetime=\\"([^\\"]+)\\">\\2</relative-time> \\| `([0-9a-f]{7,64})` \\| (?:Manual request|Automatic|PR opened|New commits|Draft marked ready) \\| \\| 🔒 \\*\\*Security Review\\*\\* \\| ✅ \\*\\*Completed\\*\\* <relative-time datetime=\\"([^\\"]+)\\">\\4</relative-time> \\| `([0-9a-f]{7,64})` \\| (?:Manual request|Automatic|PR opened|New commits|Draft marked ready) \\| <details> <summary>ℹ️ About Codex in GitHub</summary> <br/> \\[Your team has set up Codex to review pull requests in this repo\\]\\(https://chatgpt\\.com/codex/cloud/settings/general\\)\\. Reviews are triggered when you - Open a pull request for review - Mark a draft as ready - Comment "@codex review" or "@codex security review"\\. Codex reacts with 👀 while any review is running, comments if it has suggestions, and reacts with 👍 once all reviews finish with no findings\\. </details>', body)
        return _NEXT

    def classify_summary(self):
        if not self.summary:
            return False
        try:
            metadata = json.loads(self.summary[1], object_pairs_hook=api._unique_provider_object)
        except (ValueError, RecursionError):
            return False
        return isinstance(metadata, dict) and set(metadata) == {'blockingSeverityThreshold', 'headSha', 'mergeGateEnabled', 'pullRequestNumber', 'repository', 'status'} and (metadata['status'] == 'completed') and isinstance(metadata['headSha'], str) and bool(re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}', metadata['headSha'])) and all((metadata['headSha'].startswith(self.summary[index]) for index in (3, 5))) and isinstance(metadata['blockingSeverityThreshold'], str) and (metadata['blockingSeverityThreshold'] in {'P0', 'P1', 'P2', 'P3'}) and (type(metadata['mergeGateEnabled']) is bool) and (type(metadata['pullRequestNumber']) is int) and (metadata['pullRequestNumber'] > 0) and isinstance(metadata['repository'], str) and bool(re.fullmatch('[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', metadata['repository']))
