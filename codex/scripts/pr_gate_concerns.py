"""PR readiness concerns."""

from __future__ import annotations

import hashlib
import re
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()

_SKIP = object()


def outstanding_bot_concerns(reviews: list[dict[str, Any]], inline: list[dict[str, Any]], comments: list[dict[str, Any]], head_sha: str, *, diagnostics: dict[str, list[str]] | None=None) -> list[str]:
    """Head advancement and unavailable responses cannot erase review concerns."""
    return OutstandingBotConcernsContext(reviews, inline, comments, head_sha, diagnostics).evaluate()


def _requires_security_evidence(body: str) -> bool:
    """Only an exact absent security state can opt out of the combined hold."""
    body = ' '.join(api._codex_receipt_body(body).split())
    if '<!-- codex-security-review:' in body or '🔒 **Security Review**' in body:
        return True
    if '<!-- codex-review-state:' not in body:
        return False
    parser = api._codex_body_gate.CodexStateSummaryBodyContext(body, False)
    if body.count('<!-- codex-review-state:') != 1 or parser.read_marker() is not api._codex_body_gate._NEXT:
        return True
    code = parser.state['code_review']
    return not (parser.code_only and isinstance(code, dict) and set(code) == set(parser.state['security_review'])
                and isinstance(code['commit_sha'], str) and api.SHA_RE.fullmatch(code['commit_sha'])
                and code['status'] == 'completed'
                and type(code['has_any_findings']) is bool and type(code['has_unresolved_findings']) is bool)


def _summary_tracks_security(report: str, head: str) -> bool:
    parser = api._codex_body_gate.CodexStateSummaryBodyContext(' '.join(report.split()), False)
    if parser.read_marker() is not api._codex_body_gate._NEXT:
        return False
    state = parser.state['security_review']
    return (isinstance(state, dict) and state.get('commit_sha') == head
            and state.get('status') in ('running', 'completed')
            and set(state) == {'commit_sha', 'status', 'has_any_findings', 'has_unresolved_findings'}
            and all(value is None or type(value) is bool
                    for value in (state['has_any_findings'], state['has_unresolved_findings'])))


class OutstandingBotConcernsContext:
    def __init__(self, reviews, inline, comments, head_sha, diagnostics):
        self.reviews = reviews
        self.inline = inline
        self.comments = comments
        self.head_sha = head_sha
        self.diagnostics = diagnostics

    def evaluate(self):
        self.concerns: dict[str, list[tuple[str, str, int]]] = {}
        self.clearances: dict[str, list[tuple[str, str, int]]] = {}
        for self.kind, self.entries in (('review', self.reviews), ('inline', self.inline), ('comment', self.comments)):
            self.collect_events()
        self.outstanding: list[str] = []
        self.sources = {'review': self.reviews, 'inline': self.inline, 'comment': self.comments}
        if self.diagnostics is not None:
            self.latest_code_activity = self.latest_codex_activity(security=False)
            self.latest_security_activity = self.latest_codex_activity(security=True)
        for self.login, self.events in self.concerns.items():
            self.reconcile_events()
        return sorted(self.outstanding)

    def latest_codex_activity(self, *, security):
        times = [api._review_timestamp(entry) if kind == 'review' else api._comment_timestamp(entry)
                 for kind, entries in self.sources.items() for entry in entries
                 if self.tracks_codex_activity(kind, entry, security=security)]
        return max(times, default='')

    def tracks_codex_activity(self, kind, entry, *, security):
        if api._review_login(entry) != 'chatgpt-codex-connector':
            return False
        body = api._review_body(entry)
        report = api._codex_receipt_body(body)
        if report.startswith('### 🛡️ Codex Security Review') and api._codex_informational_report(entry):
            commit = re.search(r'\*\*Reviewed commit:\*\* `([0-9a-f]{7,64})`', ' '.join(report.split()))
            return security and commit is not None and self.head_sha.startswith(commit[1])
        if '<!-- codex-review-state:' in report:
            return self.tracks_summary_activity(report, body, security)
        if entry.get('clearance_scope') == 'code_only' or api._codex_no_findings_report(body, None):
            candidate = entry if kind == 'review' else {**entry, 'state': 'COMMENTED'}
            return (not security and api._review_sha(entry) in (None, '', self.head_sha)
                    and api._bot_review_is_acceptable(candidate, self.head_sha))
        return True

    def tracks_summary_activity(self, report, body, security):
        if security:
            return _summary_tracks_security(report, self.head_sha)
        return _requires_security_evidence(body) or api._body_has_current_head(body, self.head_sha)

    def collect_events(self):
        for self.index, self.entry in enumerate(self.entries):
            self.consider_event()

    def consider_event(self):
        if (decision := self.check_author()) is not _NEXT:
            return decision
        if (decision := self.check_historical()) is not _NEXT:
            return decision
        if (decision := self.record_event()) is not _NEXT:
            return decision

    def check_author(self):
        self.login = api._review_login(self.entry)
        if self.login not in api.BOT_REVIEWERS:
            return _SKIP
        self.body = api._review_body(self.entry)
        if self.kind == 'comment' and self.is_neutral_comment():
            return _SKIP
        self.sha = api._review_sha(self.entry)
        self.body_bound_source = self.kind in {'review', 'inline'} and (not self.sha) and (api._body_has_current_head(self.body, self.head_sha) or (self.kind == 'review' and self.entry.get('state') == 'CHANGES_REQUESTED'))
        if self.kind != 'comment' and (not self.sha) and (not self.body_bound_source):
            return _SKIP
        if self.kind == 'comment' and (not api._body_has_current_head(self.body, self.head_sha)) and re.fullmatch('\\s*no\\s+(?:actionable\\s+)?(?:comments?|findings?)[.!]?\\s*', self.body, re.IGNORECASE):
            return _SKIP
        return _NEXT

    def is_neutral_comment(self):
        if self.login == 'chatgpt-codex-connector' and api._codex_security_report(self.body) == 'manual':
            return False
        return api._codex_informational_report(self.entry) or api._neutral_recorded_reply(self.entry, self.head_sha) or api._coderabbit_action_notification(self.entry)

    def check_historical(self):
        if self.kind == 'comment' and self.login == 'coderabbitai' and api._coderabbit_unbound_positive(self.body, self.head_sha):
            return _SKIP
        self.candidate = self.entry if self.kind == 'review' else {**self.entry, 'state': 'COMMENTED'}
        if self.kind == 'comment' and self.login == 'chatgpt-codex-connector' and api._codex_positive_clearance(self.body, None) and (not api._codex_positive_clearance(self.body, self.head_sha)):
            return _SKIP
        if self.kind == 'review' and self.sha and (self.sha != self.head_sha) and (self.entry.get('state') == 'COMMENTED') and re.fullmatch('\\s*(?:looks good|lgtm)[.!]?\\s*', self.body, re.IGNORECASE):
            return _SKIP
        if self.kind == 'comment' and any((not self.head_sha.startswith(bound.lower()) and api._bot_review_is_acceptable(self.candidate, bound) for bound in api.EXPLICIT_SHA_BINDING_RE.findall(self.body))):
            return _SKIP
        if self.kind == 'review' and self.sha and api.SHA_RE.fullmatch(self.sha) and (self.sha != self.head_sha) and (self.login == 'tessl-reviewer') and api._tessl_historical_clean_review(self.candidate):
            return _SKIP
        if self.sha and self.sha != self.head_sha and api._bot_review_is_acceptable(self.candidate, self.sha):
            return _SKIP
        return _NEXT

    def record_event(self):
        self.timestamp = api._review_timestamp(self.entry) if self.kind == 'review' else api._comment_timestamp(self.entry)
        if not self.body_bound_source and api._bot_review_is_acceptable(self.candidate, self.head_sha):
            if self.entry.get('incremental_completion') or self.login == 'tessl-reviewer' or self.entry.get('clearance_scope') == 'code_only':
                return _SKIP
            self.clearances.setdefault(self.login, []).append((self.timestamp, self.kind, self.index))
        elif str(self.candidate.get('state', '')).upper() == 'CHANGES_REQUESTED' or (self.body.strip() and (not api._bot_response_is_only_unavailability(self.body, login=self.login))):
            self.concerns.setdefault(self.login, []).append((self.timestamp, self.kind, self.index))
        return _NEXT

    def combined_review(self, record):
        return (
            record.get('source') == 'codex_completion_reaction'
            and record.get('clearance_scope') == 'code_and_security'
            and record.get('commit_id') == self.head_sha
        )

    def clears(self, event, clearance):
        timestamp, kind, index = event
        cleared_at, source, position = clearance
        record = self.sources[source][position]
        if record.get('source') in {'codex_completion_reaction', 'coderabbit_completion'} and cleared_at[:19] == timestamp[:19]:
            return False
        if self.login == 'chatgpt-codex-connector' and kind == 'comment':
            body = api._review_body(self.sources[kind][index])
            if api._codex_security_report(body) == 'manual':
                return self.combined_review(record) and cleared_at > timestamp
            if api._codex_no_findings_report(api._review_body(record), self.head_sha) and _requires_security_evidence(body):
                return False
        return cleared_at > timestamp or (cleared_at == timestamp and source == kind and position > index)

    def reconcile_events(self):
        if (decision := self.select_pending()) is not _NEXT:
            return decision
        self.record_diagnostics()

    def select_pending(self):
        clearances = self.clearances.get(self.login, [])
        self.pending = [event for event in self.events if not event[0] or not any(self.clears(event, c) for c in clearances)]
        if not self.pending:
            return _SKIP
        self.label = api.BOT_REVIEWERS[self.login]
        self.outstanding.append(self.label)
        return _NEXT

    # Diagnostic labels describe evidence and never decide clearance.
    def record_diagnostics(self):
        if self.diagnostics is not None:
            categories = {'changes_requested' if kind == 'review' and str(self.sources[kind][index].get('state', '')).upper() == 'CHANGES_REQUESTED' else 'inline_review_comment' if kind == 'inline' else 'unrecognised_verdict_format' for _, kind, index in self.pending}
            for self.timestamp, self.kind, self.index in self.pending:
                self.entry = self.sources[self.kind][self.index]
                hints = api._review_blocker_shape_hints(self.login, self.kind, api._review_body(self.entry), self.head_sha, entry=self.entry)
                if not self.latest_code_activity or self.timestamp != self.latest_code_activity:
                    hints.discard('codex_code_review_in_progress')
                if not self.latest_security_activity or self.timestamp != self.latest_security_activity:
                    hints.discard('codex_security_review_in_progress')
                categories.update(hints)
            self.diagnostics[self.label] = sorted(categories)


def review_clearance_guidance(head_sha: str, reviewer_names: list[str] | None=None, *, diagnostics: dict[str, list[str]] | None=None) -> str:
    """Describe a request the caller may make; never send it or grant authority."""
    if 'coderabbit_filtered_coverage' in (diagnostics or {}).get('CodeRabbit', []):
        return (f'CodeRabbit excluded changed files on {head_sha}. Check the excluded paths and outstanding findings. '
                'Require complete independent coverage of the current diff after correcting the filters. '
                'A partial summary cannot clear the review. All other gates still apply.')
    reviewer_request = 'request each outstanding or still-missing required reviewer to inspect the current head' if not reviewer_names else f"request current-head inspection from each outstanding or still-missing required reviewer: {', '.join(sorted(set(reviewer_names)))}"
    formal = 'CodeRabbit may supply a verified metadata-only or structured automatic completion, or qualifying formal review evidence; narrative alone cannot clear it. When inspection already completed, use qualifying formal review evidence, or authenticated pr-repair-endorsement/v1 only where the owning repository supports its protected CI route; a coordinator-written note or local digest is not an endorsement. Do not repeat completed inspection merely to change wording. ' if not reviewer_names or 'CodeRabbit' in reviewer_names else ''
    codex = 'When Codex leaves finding flags unset, corroborate the completed summary with both authenticated native reports for the same head, or obtain a later qualifying Codex review. A standalone code receipt cannot settle an unknown security result. ' if not reviewer_names or 'Codex' in reviewer_names else ''
    hints = (diagnostics or {}).get("Codex", [])
    security_running = "codex_security_review_in_progress" in hints
    if not security_running and "codex_security_findings_unknown" in hints:
        codex = f"Obtain a fresh Codex security review for {head_sha} through an authorised provider route. " + codex
    codex_pending = f'Check whether Codex is still reviewing security for {head_sha}. If it is, wait for that run before requesting another Codex security review. ' if security_running else ''
    return f"Inspect the outstanding review sources and resolve any findings first. {codex_pending}With matching user authorization and execution approval, {reviewer_request}; do not repeat a reviewer who already provided current-head clearance unless that reviewer subsequently raised an outstanding concern. Review current head {head_sha}; report any remaining findings or publish the normal supported completion result. The explicit statement 'No findings for {head_sha}.' is also supported, not required after native completion. Do not request duplicate clearance when authenticated current-head completion already qualifies. {formal}{codex}If the hosted reviewDecision remains CHANGES_REQUESTED, a comment does not clear it: obtain a formal review update or a separately authorized dismissal that clears that decision. Then rerun readiness against the current head; all other gates still apply. A format label is not clearance."


def native_review_diagnostics(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Identify unclassified source sections for inspection; never grant evidence."""
    return NativeReviewDiagnosticsContext(entries).evaluate()


class NativeReviewDiagnosticsContext:
    def __init__(self, entries):
        self.entries = entries

    def evaluate(self):
        diagnostics = []
        for entry in self.entries:
            body = api._review_body(entry)
            if api._review_login(entry) != 'coderabbitai' or not body.startswith('<!-- coderabbit-ai-generated:v1 -->') or '<!-- This is an auto-generated comment: summarize by coderabbit.ai -->' not in body:
                continue
            sections = []
            for name in ('review_stack_entry', 'walkthrough', 'pre_merge_checks_walkthrough', 'finishing_touch_checkbox', 'review_details', 'final_review_risk'):
                parts = re.findall(re.escape(f'<!-- {name}_start -->') + '(.*?)' + re.escape(f'<!-- {name}_end -->'), body, re.DOTALL)
                if any((part.strip() for part in parts)):
                    sections.append(name)
            if sections:
                diagnostics.append({'source_url': entry.get('html_url'), 'body_sha256': hashlib.sha256(body.encode()).hexdigest(), 'unclassified_sections': sections, 'status': 'requires_independent_adjudication', 'qualifies_for_clearance': False})
        return diagnostics


def reviewers_for_clearance(concerns: list[str], qualifying: set[str], required_count: int, observed_reviewers: set[str] | None=None, *, required_reviewers: dict[str, str]=api.REQUIRED_BOT_REVIEWERS) -> list[str]:
    """Name concern owners, prefer unobserved reviewers, and meet only the quorum."""
    requested = {login for login, name in api.BOT_REVIEWERS.items() if name in concerns}
    remaining = max(0, required_count - len((qualifying | requested) & required_reviewers.keys()))
    observed = observed_reviewers or set()
    candidates = [login for login in required_reviewers if login not in qualifying and login not in requested]
    candidates.sort(key=lambda login: login in observed)
    for login in candidates:
        if remaining == 0:
            break
        requested.add(login)
        remaining -= 1
    return [name for login, name in api.BOT_REVIEWERS.items() if login in requested]


CODERABBIT_BOT_SEAT_SKIP_TEMPLATE = """<!-- coderabbit-ai-generated:v1 -->

<!-- This is an auto-generated comment: summarize by coderabbit.ai -->
<!-- This is an auto-generated comment: skip review by coderabbit.ai -->

> [!IMPORTANT]
> ## Review skipped
>\x20
> This PR was authored by a bot without an assigned CodeRabbit review seat. Ask an organization administrator to assign a seat to the bot. See the [seat-assignment guide](https://docs.coderabbit.ai/management/seat-assignment). After the seat is assigned, request a review again.
>\x20
> <details>
> <summary><strong><picture><source media="(prefers-color-scheme: dark)" srcset="https://storage.googleapis.com/coderabbit_public_assets/review-comment-icons-v1/cog-dark.svg"><img src="https://storage.googleapis.com/coderabbit_public_assets/review-comment-icons-v1/cog.svg" width="16" height="16" align="absmiddle" alt=""></picture> Run configuration</strong></summary>
> <dl>
> <dd>
>\x20
> - **Source mode**: Auto
> - **Repository**: Unavailable
> - **Branch**: Unavailable
> - **File**: No configuration file from this repository applied
> - **Commit**: Unavailable
> - **Layers**: Organization UI; Enforced overrides: Organization
> - **Review profile**: CHILL
> - **Plan**: Advanced
> - **Run ID**: `{run}`
>\x20
> </dd>
> </dl>
> </details>
>\x20
> You can disable this status message by setting the `reviews.review_status` to `false` in the CodeRabbit configuration file.

<!-- end of auto-generated comment: skip review by coderabbit.ai -->

<!-- autopilot:start -->
- [ ] <!-- {{"checkboxId":"{checkbox}"}} --> <strong title="Keep fixing CodeRabbit findings and required CI, and resolving merge conflicts">Autofix</strong> · Keep fixing CodeRabbit findings and required CI, and resolving merge conflicts
<!-- autopilot:end -->"""


def _bot_response_is_only_unavailability(body: str, *, login: str='') -> bool:
    """Ignore only standalone service statuses, never finding prose."""
    if login == 'coderabbitai':
        uuid_pattern = '[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
        skip_pattern = re.escape(CODERABBIT_BOT_SEAT_SKIP_TEMPLATE.format(run='RUN_UUID', checkbox='CHECKBOX_UUID'))
        skip_pattern = skip_pattern.replace('RUN_UUID', uuid_pattern).replace('CHECKBOX_UUID', uuid_pattern)
        if re.fullmatch(skip_pattern, body):
            return True
    if login == 'coderabbitai' and re.fullmatch('<!-- coderabbit-ai-generated:v1 -->\\n\\n<!-- This is an auto-generated reply by CodeRabbit -->\\n<!-- CodeRabbit review command invocation: v2:[0-9a-f]{64} -->\\n<details>\\n<summary>Action not completed</summary>\\n<dl>\\n<dd>\\n\\nReview skipped\\.\\n\\n</dd>\\n</dl>\\n</details>\\n?', body):
        return True
    if login == 'chatgpt-codex-connector' and body.strip() in {'Codex usage limits have been reached for code reviews. Please check with the admins of this repo to increase the limits by adding credits.\nRepo admins can enable using credits for code reviews in their [settings](https://chatgpt.com/codex/cloud/settings/code-review).', 'You have reached your Codex usage limits for code reviews. You can see your limits in the [Codex usage dashboard](https://chatgpt.com/codex/cloud/settings/usage).'}:
        return True
    return re.fullmatch('\\s*(?:review\\s+(?:failed|error)\\s*:\\s*)?(?:(?:review\\s+)?quota\\s+(?:exceeded|exhausted)|(?:review\\s+)?rate[- ]limited|rate\\s+limit\\s+exceeded|review\\s+(?:failed|error)|unable\\s+to\\s+review|error:\\s*review\\s+unavailable|authentication\\s+failed(?:\\s+while\\s+reviewing)?|(?:http\\s+)?401(?:\\s+unauthorized)?|403\\s+forbidden|resource\\s+not\\s+accessible\\s+by\\s+integration|(?:bad|invalid)\\s+credentials)(?:\\s+for\\s+[0-9a-f]{7,64})?[.!]?\\s*', body, re.IGNORECASE) is not None
