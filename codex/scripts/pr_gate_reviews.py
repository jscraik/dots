"""PR readiness reviews."""

from __future__ import annotations

from pathlib import Path
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()


def reviews_lane(root: Path, pr: dict[str, Any], head_sha: str, review_waiver: dict[str, Any] | None=None) -> dict[str, Any]:
    """Evaluate current-head review clearance and return lane status and evidence."""
    return ReviewsLaneContext(root, pr, head_sha, review_waiver).evaluate()


class ReviewsLaneContext:
    def __init__(self, root, pr, head_sha, review_waiver):
        self.root = root
        self.pr = pr
        self.head_sha = head_sha
        self.review_waiver = review_waiver

    def evaluate(self):
        if (decision := self.collect_review_data()) is not _NEXT:
            return decision
        self.reconcile_reviews()
        if (decision := self.check_provenance()) is not _NEXT:
            return decision
        if (decision := self.decide_human_approval()) is not _NEXT:
            return decision
        self.compute_quorum()
        if (decision := self.report_concerns()) is not _NEXT:
            return decision
        if (decision := self.request_missing()) is not _NEXT:
            return decision
        return self.decide_quorum()

    def choose_review(self):
        self.collect_comments()
        self.select_comment()
        self.compare_timestamp()

    def use_latest(self):
        self.selected = self.latest_comment

    # A blank approval must preserve the verified completion time for later concerns.
    def compare_review(self):
        if self.login == 'coderabbitai' and self.rabbit_completion is not None and (self.latest_comment is not None) and (type(self.rabbit_completion.get('id')) is int) and (self.rabbit_completion['id'] > 0) and (self.latest_comment.get('id') == self.rabbit_completion.get('id')) and (api._review_sha(self.rabbit_completion) == self.head_sha) and api._bot_review_is_acceptable(self.rabbit_completion, self.head_sha) and (api._review_sha(self.review) == self.head_sha) and (self.review.get('state') == 'APPROVED') and (api._review_body(self.review) == ''):
            self.selected = self.latest_comment
        elif self.latest_comment is not None:
            review_timestamp = api._review_timestamp(self.review)
            comment_is_blocked = api._bot_review_has_blocked_response(str(self.latest_comment.get('body') or ''), login=api._review_login(self.latest_comment))
            if self.latest_comment_timestamp > review_timestamp or (self.latest_comment_timestamp == review_timestamp and comment_is_blocked):
                self.selected = self.latest_comment
            else:
                self.selected = self.review
        else:
            self.selected = self.review

    def collect_comments(self):
        self.review = self.bot_reviews.get(self.login)
        self.comment_candidates: list[dict[str, Any]] = []
        if (comment := self.bot_comments.get(self.login)) is not None:
            self.comment_candidates.append({**comment, "state": "COMMENTED", "source": "inline_review_comment"})
        if (comment := self.bot_issue_comments.get(self.login)) is not None:
            self.comment_candidates.append({**comment, "state": "COMMENTED", "source": "issue_comment"})
        self.latest_comment: dict[str, Any] | None = None

    def select_comment(self):
        for candidate in self.comment_candidates:
            timestamp = api._comment_timestamp(candidate)
            previous_timestamp = api._comment_timestamp(self.latest_comment) if self.latest_comment else ""
            if api._should_replace_timestamped_candidate(self.latest_comment, timestamp, previous_timestamp):
                self.latest_comment = candidate

    def compare_timestamp(self):
        self.latest_comment_timestamp = api._comment_timestamp(self.latest_comment) if self.latest_comment else ""
        if self.review is None:
            self.use_latest()
        else:
            self.compare_review()
        if self.selected is not None:
            if self.login == "tessl-reviewer":
                self.selected = api._join_tessl_review_check(self.selected, self.pr)
            self.bot_evidence[self.login] = self.selected

    def read_reviews(self):
        self.reviews = self.pr.get("reviews")
        if not isinstance(self.reviews, list):
            return api.lane("blocked", "hosted PR review data was not returned", head_sha=self.head_sha)
        self.current_approvals = []
        self.unknown_commit = 0
        return _NEXT

    def collect_approvals(self):
        for self.review in self.reviews:
            if not isinstance(self.review, dict) or str(self.review.get("state", "")).upper() != "APPROVED":
                continue
            review_sha = api._review_sha(self.review)
            if review_sha == self.head_sha:
                self.login = api._human_review_login(self.review)
                if self.login is not None:
                    self.current_approvals.append(self.login)
            elif not review_sha:
                self.unknown_commit += 1

    def check_threads(self):
        review_host = self.pr.get('review_inventory_hostname')
        self.host_args = {'hostname': review_host} if review_host is not None else {}
        self.threads, error = api.review_threads(self.root, int(self.pr['number']), self.head_sha, **self.host_args)
        if error:
            return api.lane('blocked', error, head_sha=self.head_sha, current_head_approvals=self.current_approvals)
        if self.threads.get('truncated'):
            return api.lane('blocked', 'review-thread query exceeded its first page', head_sha=self.head_sha, current_head_approvals=self.current_approvals)
        unresolved = int(self.threads.get('unresolved_threads', 0))
        if unresolved:
            return api.lane('fail', 'unresolved review threads remain', head_sha=self.head_sha, current_head_approvals=self.current_approvals, unresolved_threads=unresolved)
        return _NEXT

    def classify_risk(self):
        try:
            self.requirement = api.review_requirement(self.root, self.pr, self.head_sha)
            self.classification_error = None
        except (ValueError, api.CommandFailure) as exc:
            self.requirement = {}
            self.classification_error = str(exc)
        self.documentation_only = self.requirement.get("documentation_only") is True
        self.approval_mode: str | None = None
        self.approval_details: dict[str, Any] = {}

    def check_waiver(self):
        if self.review_waiver is not None:
            if str(self.pr.get('reviewDecision', '')).upper() == 'CHANGES_REQUESTED':
                return api.lane('fail', 'hosted PR review decision is CHANGES_REQUESTED', head_sha=self.head_sha, current_head_approvals=self.current_approvals, unresolved_threads=0, review_waiver=self.review_waiver)
            authorized_by = str(self.review_waiver.get('authorized_by') or '').strip().casefold()
            approver_logins = {login.casefold() for login in self.current_approvals}
            if str(self.pr.get('reviewDecision', '')).upper() != 'APPROVED' or authorized_by not in approver_logins:
                return api.lane('fail', 'review waiver requires a matching current-head human APPROVED review', head_sha=self.head_sha, current_head_approvals=self.current_approvals, unresolved_threads=0, review_waiver=self.review_waiver)
            self.approval_mode = 'solo_review_waiver'
            self.approval_details['review_waiver'] = self.review_waiver
        elif self.current_approvals:
            if str(self.pr.get('reviewDecision', '')).upper() != 'APPROVED':
                return api.lane('fail', 'hosted PR review decision is not APPROVED', head_sha=self.head_sha, current_head_approvals=self.current_approvals, unresolved_threads=0)
            self.approval_mode = 'human_approval'
        return _NEXT

    def fetch_discussion(self):
        self.comments, comment_error = api.review_comments(self.root, int(self.pr['number']), **self.host_args)
        if comment_error:
            return api.lane('blocked', comment_error, head_sha=self.head_sha, current_head_approvals=self.current_approvals, current_head_bot_reviews={}, required_bot_reviewers=api.REQUIRED_BOT_REVIEWERS, unresolved_threads=0)
        self.issue_entries, issue_error = api.issue_comments(self.root, int(self.pr['number']))
        if issue_error:
            return api.lane('blocked', issue_error, head_sha=self.head_sha, current_head_approvals=self.current_approvals, current_head_bot_reviews={}, required_bot_reviewers=api.REQUIRED_BOT_REVIEWERS, unresolved_threads=0)
        self.authentic_issue_entries = self.issue_entries
        self.completion, completion_error = api.codex_completion_review(self.root, self.pr, self.head_sha, self.comments, self.authentic_issue_entries)
        if completion_error:
            return api.lane('blocked', completion_error, head_sha=self.head_sha)
        self.rabbit_completion, completion_error = api.coderabbit_completion_review(self.root, self.pr, self.head_sha, self.comments, self.authentic_issue_entries)
        if completion_error:
            return api.lane('blocked', completion_error, head_sha=self.head_sha)
        return _NEXT

    # Chat history alone cannot grant a quorum slot.
    def normalize_entries(self):
        self.issue_entries = api.recorded_review_entries(self.pr, self.authentic_issue_entries, self.head_sha)
        if self.documentation_only:
            self.issue_entries = [entry for entry in self.issue_entries if not api._standalone_coderabbit_quota(entry, self.pr, self.head_sha, self.requirement['documentary_paths'])]
        self.issue_entries = [{**entry, 'record_only_reply': True} if api._review_login(entry) == 'coderabbitai' else entry for entry in self.issue_entries]
        if self.rabbit_completion is not None:
            self.issue_entries = [entry for entry in self.issue_entries if entry.get('id') != self.rabbit_completion.get('id')]
            self.issue_entries.append(self.rabbit_completion)

    def include_completion(self):
        if self.completion is not None:
            excluded_urls = {self.completion.get("html_url")}
            evidence = self.completion.get("completion_evidence", {})
            excluded_urls.update(
                evidence[key] for key in ("code_receipt_url", "security_receipt_url")
                if isinstance(evidence.get(key), str)
            )
            self.issue_entries = [
                entry for entry in self.issue_entries if entry.get("html_url") not in excluded_urls
            ]
            self.issue_entries = [*self.issue_entries, self.completion]

    def select_evidence(self):
        self.bot_issue_comments = api.current_head_bot_issue_comments(self.issue_entries, self.head_sha)
        for self.login, completed in (('chatgpt-codex-connector', self.completion), ('coderabbitai', self.rabbit_completion)):
            self.selected = self.bot_issue_comments.get(self.login)
            if completed is not None and self.selected is not None and api._bot_response_is_only_unavailability(api._review_body(self.selected), login=self.login):
                self.bot_issue_comments[self.login] = completed
        if self.classification_error is None and any((api._review_login(entry) in api.BOT_REVIEWERS and api._review_login(entry).casefold() != api._review_login({'user': self.pr.get('author')}).casefold() and api._review_body(entry).startswith('pr-repair-endorsement/v1\n') for entry in self.reviews + self.comments + self.issue_entries)):
            return api.repair_endorsement_lane(self.root, self.pr, self.head_sha, self.reviews, self.comments, self.authentic_issue_entries, requirement=self.requirement)
        return _NEXT

    def reconcile_reviews(self):
        self.reviews = [api._join_tessl_review_check(review, self.pr) if api._review_login(review) == 'tessl-reviewer' else review for review in self.reviews]
        reconciled_reviews, reconciled_comments = api._reconciled_tessl_advisory(self.pr, self.reviews, self.comments, self.threads, self.head_sha)
        self.reviews = [review for review in self.reviews if review.get('id') not in reconciled_reviews]
        self.comments = [comment for comment in self.comments if comment.get('id') not in reconciled_comments]
        self.bot_reviews = api.current_head_bot_reviews(self.reviews, self.head_sha)
        self.bot_comments = api.current_head_bot_comments(self.comments, self.head_sha)
        self.diagnostics: dict[str, list[str]] = {}
        self.concerns = api.outstanding_bot_concerns(self.reviews, self.comments, self.issue_entries, self.head_sha, diagnostics=self.diagnostics)
        self.bot_evidence: dict[str, dict[str, Any]] = {}
        for self.login in api.BOT_REVIEWERS:
            self.choose_review()

    def check_provenance(self):
        if any((not api._inspection_provenance_matches(self.root, self.pr, self.head_sha, review, self.reviews + self.comments + self.issue_entries) for review in self.bot_evidence.values())):
            return api.lane('fail', 'CodeRabbit inspection provenance does not match this PR/base/head or authenticated source', head_sha=self.head_sha, unresolved_threads=0)
        if self.classification_error is not None:
            if not self.concerns:
                return api.lane('blocked', f'review risk could not be established: {self.classification_error}', head_sha=self.head_sha)
            self.detail = '; '.join((f"{name}={','.join(categories)}" for name, categories in sorted(self.diagnostics.items()))).replace('changes_requested', 'CHANGES_REQUESTED')
            concern_reviewers = api.reviewers_for_clearance(self.concerns, set(), 0, set(self.bot_evidence))
            return api.lane('blocked', f'review risk could not be established: {self.classification_error}; known bot concerns: {self.detail}', head_sha=self.head_sha, outstanding_bot_concerns=self.concerns, review_blocker_categories=self.diagnostics, next_action=api.review_clearance_guidance(self.head_sha, concern_reviewers, diagnostics=self.diagnostics))
        return _NEXT

    def decide_human_approval(self):
        if self.approval_mode is not None and (not self.documentation_only):
            if self.concerns:
                self.detail = '; '.join((f"{name}={','.join(categories)}" for name, categories in sorted(self.diagnostics.items()))).replace('changes_requested', 'CHANGES_REQUESTED')
                self.evidence = 'bot review evidence requires later explicit clearance: ' + self.detail
                if any(('unrecognised_verdict_format' in categories for categories in self.diagnostics.values())):
                    self.evidence += '; unrecognised text may contain findings and requires inspection'
                return api.lane('fail', self.evidence, head_sha=self.head_sha, current_head_approvals=self.current_approvals, outstanding_bot_concerns=self.concerns, review_blocker_categories=self.diagnostics, unresolved_threads=0, codex_completion_evidence=self.completion['completion_evidence'] if self.completion else None, coderabbit_completion_evidence=self.rabbit_completion['completion_evidence'] if self.rabbit_completion else None, review_source_diagnostics=api.native_review_diagnostics([entry for entry in self.authentic_issue_entries if self.rabbit_completion is None or entry.get('html_url') != self.rabbit_completion['html_url']]), next_action=api.review_clearance_guidance(self.head_sha, self.concerns, diagnostics=self.diagnostics), **self.approval_details)
            if self.approval_mode == 'solo_review_waiver':
                return api.lane('pass', 'explicit solo-review waiver accepted for missing independent bot approvals', head_sha=self.head_sha, current_head_approvals=self.current_approvals, unresolved_threads=0, review_mode=self.approval_mode, **self.approval_details)
            return api.lane('pass', 'current-head approval and resolved review threads verified', head_sha=self.head_sha, current_head_approvals=self.current_approvals, unresolved_threads=0, review_mode=self.approval_mode)
        return _NEXT

    def compute_quorum(self):
        self.required_reviewers = {'chatgpt-codex-connector': 'Codex'} if self.documentation_only else api.REQUIRED_BOT_REVIEWERS
        self.qualifying = {login for login, review in self.bot_evidence.items() if login in self.required_reviewers and api._bot_review_is_acceptable(review, self.head_sha)}
        self.required_count = self.requirement['required_bot_review_count']
        remaining_count = max(0, self.required_count - len(self.qualifying))
        self.quorum = remaining_count == 0
        self.quorum_details = {**self.requirement, 'qualifying_bot_reviewers': [label for login, label in self.required_reviewers.items() if login in self.qualifying], 'remaining_bot_review_count': remaining_count}

    def report_concerns(self):
        if self.concerns:
            self.detail = '; '.join((f"{name}={','.join(categories)}" for name, categories in sorted(self.diagnostics.items()))).replace('changes_requested', 'CHANGES_REQUESTED')
            self.evidence = 'bot review evidence requires later explicit clearance: ' + self.detail
            if any(('unrecognised_verdict_format' in categories for categories in self.diagnostics.values())):
                self.evidence += '; unrecognised text may contain findings and requires inspection'
            reviewer_names = api.reviewers_for_clearance(self.concerns, self.qualifying, self.required_count, set(self.bot_evidence), required_reviewers=self.required_reviewers)
            return api.lane('fail', self.evidence, head_sha=self.head_sha, outstanding_bot_concerns=self.concerns, unresolved_threads=0, review_blocker_categories=self.diagnostics, codex_completion_evidence=self.completion['completion_evidence'] if self.completion else None, coderabbit_completion_evidence=self.rabbit_completion['completion_evidence'] if self.rabbit_completion else None, review_source_diagnostics=api.native_review_diagnostics([entry for entry in self.authentic_issue_entries if self.rabbit_completion is None or entry.get('html_url') != self.rabbit_completion['html_url']]), next_action=api.review_clearance_guidance(self.head_sha, reviewer_names, diagnostics=self.diagnostics), **self.quorum_details)
        return _NEXT

    def request_missing(self):
        if self.documentation_only and (not self.quorum):
            return api.lane('fail', 'documentation-only PR requires qualifying current-head Codex review', head_sha=self.head_sha, unresolved_threads=0, required_bot_reviewers=self.required_reviewers, next_action=api.review_clearance_guidance(self.head_sha, ['Codex']), **self.quorum_details)
        missing = sorted(set(api.REQUIRED_BOT_REVIEWERS) - set(self.bot_evidence))
        if missing and (not self.quorum):
            labels = ', '.join((api.BOT_REVIEWERS[login] for login in sorted(set(api.REQUIRED_BOT_REVIEWERS) - self.qualifying)))
            reason = f'no current-head explicit no-findings bot review for: {labels}'
            if self.unknown_commit:
                reason += '; hosted review records omitted commit identity'
            self.missing_reviewers = api.reviewers_for_clearance(self.concerns, self.qualifying, self.required_count, set(self.bot_evidence), required_reviewers=self.required_reviewers)
            return api.lane('fail', reason, next_action=api.review_clearance_guidance(self.head_sha, self.missing_reviewers), head_sha=self.head_sha, current_head_approvals=[], current_head_bot_reviews={}, current_head_bot_comments=sorted(self.bot_comments), required_bot_reviewers=api.REQUIRED_BOT_REVIEWERS, unresolved_threads=0, **self.quorum_details)
        return _NEXT

    def decide_quorum(self):
        invalid = {api.BOT_REVIEWERS[login]: str(review.get('state', '')).upper() or 'UNKNOWN' for login, review in self.bot_evidence.items() if not api._bot_review_is_acceptable(review, self.head_sha)}
        bot_state_details = {login: str(review.get('state', '')).upper() for login, review in self.bot_evidence.items()}
        if invalid and (not self.quorum):
            self.detail = ', '.join((f"{name}={state or 'UNKNOWN'}" for name, state in sorted(invalid.items())))
            self.missing_reviewers = api.reviewers_for_clearance(self.concerns, self.qualifying, self.required_count, set(self.bot_evidence), required_reviewers=self.required_reviewers)
            return api.lane('fail', f'current-head bot review lacks explicit no-findings evidence or is blocked: {self.detail}', next_action=api.review_clearance_guidance(self.head_sha, self.missing_reviewers), head_sha=self.head_sha, current_head_approvals=[], current_head_bot_reviews=bot_state_details, current_head_bot_comments=sorted(self.bot_comments), current_head_bot_issue_comments=sorted(self.bot_issue_comments), required_bot_reviewers=api.REQUIRED_BOT_REVIEWERS, unresolved_threads=0, **self.quorum_details)
        if str(self.pr.get('reviewDecision', '')).upper() == 'CHANGES_REQUESTED':
            return api.lane('fail', 'hosted PR review decision is CHANGES_REQUESTED', next_action=api.review_clearance_guidance(self.head_sha), head_sha=self.head_sha, current_head_approvals=[], current_head_bot_reviews=bot_state_details, current_head_bot_comments=sorted(self.bot_comments), current_head_bot_issue_comments=sorted(self.bot_issue_comments), required_bot_reviewers=api.REQUIRED_BOT_REVIEWERS, unresolved_threads=0, **self.quorum_details)
        return api.lane('pass', 'current-head independent bot quorum and resolved review threads verified', head_sha=self.head_sha, current_head_approvals=[], current_head_bot_reviews=bot_state_details, current_head_bot_comments=sorted(self.bot_comments), current_head_bot_issue_comments=sorted(self.bot_issue_comments), codex_completion_evidence=self.completion['completion_evidence'] if self.completion else None, coderabbit_completion_evidence=self.rabbit_completion['completion_evidence'] if self.rabbit_completion else None, required_bot_reviewers=self.required_reviewers, unresolved_threads=0, review_mode='bot_quorum', **self.quorum_details)

    def prepare_reviews(self):
        if (decision := self.read_reviews()) is not _NEXT:
            return decision
        self.collect_approvals()
        return _NEXT

    def assess_evidence(self):
        self.normalize_entries()
        self.include_completion()

    def collect_review_data(self):
        if (decision := self.prepare_reviews()) is not _NEXT:
            return decision
        if (decision := self.check_threads()) is not _NEXT:
            return decision
        self.classify_risk()
        if (decision := self.check_waiver()) is not _NEXT:
            return decision
        if (decision := self.fetch_discussion()) is not _NEXT:
            return decision
        self.assess_evidence()
        if (decision := self.select_evidence()) is not _NEXT:
            return decision
        return _NEXT
