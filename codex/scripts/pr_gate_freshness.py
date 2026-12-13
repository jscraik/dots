"""PR readiness freshness."""

from __future__ import annotations

from pathlib import Path
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()


def recheck_hosted_state(root: Path, phase: str, head_sha: str, *, expected_pr: int | None=None, expected_repo: str | None=None, expected_head_branch: str | None=None, base_branch: str | None=None, base_sha: str | None=None, review_waiver_record: dict[str, Any] | None=None, expected_thread_id: str | None=None, expected_pr_url: str | None=None, expected_check_policy_digest: str | None=None) -> str | None:
    """Re-read hosted PR state when a receipt is consumed, including update receipts."""
    return RecheckHostedStateContext(root, phase, head_sha, expected_pr, expected_repo, expected_head_branch, base_branch, base_sha, review_waiver_record, expected_thread_id, expected_pr_url, expected_check_policy_digest).evaluate()


class RecheckHostedStateContext:
    def __init__(self, root, phase, head_sha, expected_pr, expected_repo, expected_head_branch, base_branch, base_sha, review_waiver_record, expected_thread_id, expected_pr_url, expected_check_policy_digest):
        self.root = root
        self.phase = phase
        self.head_sha = head_sha
        self.expected_pr = expected_pr
        self.expected_repo = expected_repo
        self.expected_head_branch = expected_head_branch
        self.base_branch = base_branch
        self.base_sha = base_sha
        self.review_waiver_record = review_waiver_record
        self.expected_thread_id = expected_thread_id
        self.expected_pr_url = expected_pr_url
        self.expected_check_policy_digest = expected_check_policy_digest

    def evaluate(self):
        if (decision := self.check_create()) is not _NEXT:
            return decision
        if (decision := self.verify_pull()) is not _NEXT:
            return decision
        if (decision := self.verify_base()) is not _NEXT:
            return decision
        if (decision := self.verify_policy()) is not _NEXT:
            return decision
        return self.verify_reviews()

    def check_create(self):
        if self.phase == "create":
            self.pr, self.pr_error = api.gh_pr(self.root)
            if self.pr_error:
                return f"hosted PR state could not be rechecked: {self.pr_error}"
            return "a pull request now exists for the create-phase receipt" if self.pr is not None else None
        if type(self.expected_pr) is not int or self.expected_pr <= 0:
            return "non-create receipt recheck requires an explicit PR number"
        if not isinstance(self.expected_repo, str) or not self.expected_repo:
            return "non-create receipt recheck requires an explicit repository"
        if not isinstance(self.expected_pr_url, str) or not self.expected_pr_url:
            return "non-create receipt recheck requires a recorded PR URL"
        self.pr, self.pr_error = api.gh_pr(self.root, number=self.expected_pr)
        return _NEXT

    def verify_pull(self):
        if self.pr_error:
            return f'hosted PR state could not be rechecked: {self.pr_error}'
        if self.pr is None:
            return 'update-phase receipt requires an existing pull request'
        if self.pr.get('number') != self.expected_pr:
            return 'hosted PR number changed after the receipt was written'
        if self.phase == 'update' and api._scope.readiness_repository() and (not api.worker_update_matches(self.pr, self.expected_pr, self.expected_head_branch or '')):
            return 'worker update readiness requires the exact open pull request'
        if self.pr.get('url') != self.expected_pr_url:
            return 'hosted PR URL changed after the receipt was written'
        _hostname, identity_error = api.review_repository_host(self.pr, self.expected_repo)
        if identity_error:
            return f'hosted PR repository identity is invalid: {identity_error}'
        return _NEXT

    def verify_base(self):
        if self.base_branch is not None and self.pr.get('baseRefName') != self.base_branch:
            return 'hosted PR base branch changed after the receipt was written'
        if self.base_sha is not None and self.pr.get('baseRefOid') != self.base_sha:
            return 'hosted PR base commit changed after the receipt was written'
        if self.pr.get('headRefOid') != self.head_sha:
            return 'hosted PR head changed after the receipt was written'
        self.review_waiver = None
        if self.review_waiver_record is not None:
            self.review_waiver, waiver_error = api.validate_review_waiver_record(self.review_waiver_record, int(self.pr['number']), self.head_sha, self.root)
            if waiver_error:
                return waiver_error
        self.checks = api.phase_checks_lane(self.pr, self.head_sha, self.phase, root=self.root)
        self.current_policy_digest = self.checks.get('details', {}).get('policy_digest')
        return _NEXT

    def verify_policy(self):
        if (
            self.expected_check_policy_digest is not None
            and self.current_policy_digest != self.expected_check_policy_digest
        ):
            return "required-check policy changed after the receipt was written"
        if self.checks["status"] != "pass":
            return f"hosted checks changed after the receipt was written: {self.checks['evidence']}"
        if self.phase == "review_inspection":
            inspection = api.review_inspection_lane(self.root, self.pr, self.head_sha)
            return None if inspection["status"] == "pass" else inspection["evidence"]
        return _NEXT

    def verify_reviews(self):
        if self.phase == "review_reconciliation":
            reconciliation = api.review_reconciliation_lane(self.root, self.pr, self.head_sha)
            if reconciliation["status"] != "pass":
                return f"hosted review reconciliation state changed after the receipt was written: {reconciliation['evidence']}"
            current_thread_ids = reconciliation.get("details", {}).get("unresolved_thread_ids", [])
            if self.expected_thread_id and self.expected_thread_id not in current_thread_ids:
                return "target review thread is no longer unresolved"
            return None
        reviews = api.reviews_lane(self.root, self.pr, self.head_sha, self.review_waiver)
        if reviews["status"] != "pass":
            return f"hosted reviews changed after the receipt was written: {reviews['evidence']}"
        return None


def validate_command_target(payload: dict[str, Any], *, repository: str, expected_repo: str | None, expected_pr: int | None, expected_thread_id: str | None, expected_base: str | None=None, expected_head: str | None=None) -> str | None:
    """Bind a consuming mutation to the repository, PR, and review thread in the receipt."""
    return ValidateCommandTargetContext(payload, repository, expected_repo, expected_pr, expected_thread_id, expected_base, expected_head).evaluate()


class ValidateCommandTargetContext:
    def __init__(
        self, payload, repository, expected_repo, expected_pr, expected_thread_id, expected_base, expected_head
    ):
        self.payload = payload
        self.repository = repository
        self.expected_repo = expected_repo
        self.expected_pr = expected_pr
        self.expected_thread_id = expected_thread_id
        self.expected_base = expected_base
        self.expected_head = expected_head

    def evaluate(self):
        if (decision := self.verify_repository()) is not _NEXT:
            return decision
        return self.verify_number()

    def verify_repository(self):
        if self.expected_repo and self.expected_repo.casefold() != self.repository.casefold():
            return f"command repository target does not match receipt repository: {self.expected_repo} != {self.repository}"
        receipt_repo = self.payload.get("repo", {})
        if not isinstance(receipt_repo, dict):
            return "receipt repository details are malformed"
        if self.expected_base and self.expected_base != receipt_repo.get("base_branch"):
            return f"command base target does not match receipt base: {self.expected_base} != {receipt_repo.get('base_branch')}"
        if self.expected_head and self.expected_head != receipt_repo.get("branch"):
            return f"command head target does not match receipt branch: {self.expected_head} != {receipt_repo.get('branch')}"
        pull_request_details = self.payload.get("lanes", {}).get("pull_request", {}).get("details", {})
        self.receipt_pr_number = (
            pull_request_details.get("number") if isinstance(pull_request_details, dict) else None
        )
        return _NEXT

    def verify_number(self):
        if self.expected_pr is not None:
            if type(self.expected_pr) is not int or self.expected_pr <= 0:
                return 'command PR target is invalid'
            if type(self.receipt_pr_number) is not int or self.receipt_pr_number != self.expected_pr:
                return f'command PR target does not match receipt PR: {self.expected_pr} != {self.receipt_pr_number}'
        if self.expected_thread_id:
            reconciliation_details = self.payload.get('lanes', {}).get('reviews', {}).get('details', {})
            allowed_thread_ids = reconciliation_details.get('unresolved_thread_ids', []) if isinstance(reconciliation_details, dict) else []
            if self.expected_thread_id not in allowed_thread_ids:
                return 'command review-thread target is not admitted by the reconciliation receipt'
        return None
