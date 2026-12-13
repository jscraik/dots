"""PR readiness receipts."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import UTC
from pathlib import Path
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()


def validate_receipt_schema(payload: Any) -> str | None:
    """Validate the complete persisted receipt shape before it affects commands."""
    return ValidateReceiptSchemaContext(payload).evaluate()


class ValidateReceiptSchemaContext:
    def __init__(self, payload):
        self.payload = payload

    def evaluate(self):
        if (decision := self.check_header()) is not _NEXT:
            return decision
        if (decision := self.check_scope()) is not _NEXT:
            return decision
        if (decision := self.check_revisions()) is not _NEXT:
            return decision
        if (decision := self.check_lanes()) is not _NEXT:
            return decision
        if (decision := self.check_scope_details()) is not _NEXT:
            return decision
        return self.check_receipt()

    def check_header(self):
        if not isinstance(self.payload, dict):
            return 'receipt must be a JSON object'
        self.phase = self.payload.get('phase')
        if self.phase not in api.PHASES:
            return 'receipt phase is invalid'
        expected_fields = {'schema_version', 'status', 'phase', 'checked_at', 'repo', 'lanes', 'blockers', 'evidence_refs', 'receipt'}
        if self.phase in {'review_inspection', 'review_reconciliation'}:
            expected_fields.add('authority')
        if set(self.payload) != expected_fields:
            return 'receipt must contain exactly the required fields'
        if self.payload.get('schema_version') != api.SCHEMA_VERSION:
            return 'receipt schema_version is not pr-readiness/v1'
        self.status = self.payload.get('status')
        return _NEXT

    def check_scope(self):
        if not isinstance(self.status, str) or self.status not in {'pass', 'fail', 'blocked'}:
            return 'receipt status is invalid'
        if not isinstance(self.payload.get('checked_at'), str) or not self.payload['checked_at']:
            return 'receipt checked_at is invalid'
        self.receipt_repo = self.payload.get('repo')
        repo_fields = {'root', 'branch', 'head_sha', 'base_branch', 'base_sha', 'remote', 'remote_base_sha', 'remote_head_sha'}
        if not isinstance(self.receipt_repo, dict) or set(self.receipt_repo) != repo_fields:
            return 'receipt repository details are malformed'
        for self.field in ('root', 'branch', 'base_branch'):
            if not isinstance(self.receipt_repo.get(self.field), str) or not self.receipt_repo[self.field]:
                return f'receipt repository {self.field} is invalid'
        return _NEXT

    def check_revisions(self):
        for self.field in ("head_sha", "base_sha"):
            value = self.receipt_repo.get(self.field)
            if not isinstance(value, str) or api.SHA_RE.fullmatch(value) is None:
                return f"receipt repository {self.field} is not a full commit SHA"
        for self.field in ("remote_base_sha", "remote_head_sha"):
            value = self.receipt_repo.get(self.field)
            if value is not None and (not isinstance(value, str) or api.SHA_RE.fullmatch(value) is None):
                return f"receipt repository {self.field} is invalid"
            if self.status == "pass" and value is None:
                return f"receipt repository {self.field} is not a full commit SHA"
        if self.receipt_repo.get("remote") != api.TRUSTED_REMOTE:
            return f"receipt repository remote must be {api.TRUSTED_REMOTE}"
        self.lanes = self.payload.get("lanes")
        return _NEXT

    def check_lanes(self):
        if not isinstance(self.lanes, dict) or set(self.lanes) != set(api.RECEIPT_LANES):
            return 'receipt lanes are malformed'
        for name in api.RECEIPT_LANES:
            lane_value = self.lanes[name]
            if not isinstance(lane_value, dict) or not {'status', 'evidence'} <= set(lane_value) <= {'status', 'evidence', 'details'}:
                return f'receipt lane {name} is malformed'
            lane_status = lane_value.get('status')
            if not isinstance(lane_status, str) or lane_status not in {'pass', 'fail', 'blocked', 'not_applicable'}:
                return f'receipt lane {name} status is invalid'
            if not isinstance(lane_value.get('evidence'), str) or not lane_value['evidence']:
                return f'receipt lane {name} evidence is invalid'
            if 'details' in lane_value and (not isinstance(lane_value['details'], dict)):
                return f'receipt lane {name} details are malformed'
        return _NEXT

    def check_scope_details(self):
        scope_details = self.lanes['scope'].get('details')
        declared_paths = scope_details.get('declared_paths') if isinstance(scope_details, dict) else None
        if not isinstance(declared_paths, list) or any((not isinstance(item, str) or not item for item in declared_paths)) or len(declared_paths) != len(set(declared_paths)):
            return 'receipt declared scope paths are malformed'
        blockers = self.payload.get('blockers')
        if not isinstance(blockers, list):
            return 'receipt blockers are malformed'
        for item in blockers:
            if not isinstance(item, dict) or set(item) != {'code', 'reason'} or any((not isinstance(item.get(field), str) or not item[field] for field in ('code', 'reason'))):
                return 'receipt blocker is malformed'
        evidence_refs = self.payload.get('evidence_refs')
        if not isinstance(evidence_refs, list) or any((not isinstance(item, str) or not item for item in evidence_refs)):
            return 'receipt evidence references are malformed'
        return _NEXT

    def check_receipt(self):
        receipt = self.payload.get('receipt')
        if not isinstance(receipt, dict) or set(receipt) != {'path', 'scope_digest'} or (not isinstance(receipt.get('path'), str)) or (not receipt['path']) or (not isinstance(receipt.get('scope_digest'), str)) or (api.SCOPE_DIGEST_RE.fullmatch(receipt['scope_digest']) is None):
            return 'receipt publication details are malformed'
        if self.phase == 'review_inspection':
            if self.payload.get('authority') != api.review_inspection_authority():
                return 'inspection receipt authority is malformed'
        elif self.phase == 'review_reconciliation':
            expected_authority = {'allowed_mutations': ['review_thread_reply', 'review_thread_resolve'], 'prohibited_mutations': ['source_update', 'pr_body_update', 'review_submission', 'approval', 'merge'], 'acceptance_claims_proven': False}
            if self.payload.get('authority') != expected_authority:
                return 'reconciliation receipt authority is malformed'
        return None


def validate_receipt(path: Path, args: argparse.Namespace) -> tuple[dict[str, Any], str | None]:
    return ValidateReceiptContext(path, args).evaluate()


class ValidateReceiptContext:
    def __init__(self, path, args):
        self.path = path
        self.args = args

    def evaluate(self):
        if (decision := self.check_local_state()) is not _NEXT:
            return decision
        return self.check_hosted_state()

    def read_receipt(self):
        try:
            self.payload = json.loads(api._scope.policy_repository_read(self.args.repo_root or Path.cwd(), self.path))
        except (OSError, json.JSONDecodeError) as exc:
            return ({}, f'receipt could not be read: {exc}')
        schema_error = api.validate_receipt_schema(self.payload)
        if schema_error:
            return ({}, schema_error)
        if self.args.remote != api.TRUSTED_REMOTE:
            return ({}, f'receipt checks require the trusted {api.TRUSTED_REMOTE} remote')
        if self.payload.get('status') != 'pass':
            return ({}, f"receipt status is {self.payload.get('status')!r}")
        self.root = api.resolve_root(self.args.repo_root)
        self.branch, self.head_sha, self.inferred_base, _git_dir, _common = api.current_worktree(self.root)
        return _NEXT

    def verify_branch(self):
        self.base_branch = self.args.base or self.inferred_base
        self.receipt_repo = self.payload.get('repo', {})
        checks = [('phase', self.payload.get('phase'), self.args.phase), ('branch', self.receipt_repo.get('branch'), self.branch), ('head_sha', self.receipt_repo.get('head_sha'), self.head_sha), ('base_branch', self.receipt_repo.get('base_branch'), self.base_branch)]
        for field, actual, expected in checks:
            if actual != expected:
                return ({}, f'receipt is stale for {field}: expected {expected}, got {actual}')
        self.bound_repository = api._scope.readiness_repository()
        self.slug, slug_error = (self.bound_repository, None) if self.bound_repository else api.repository_slug(self.root)
        if slug_error or not self.slug:
            return ({}, slug_error or 'repository slug unavailable while validating receipt target')
        if self.args.phase in {'review_inspection', 'update'} and self.args.expected_pr is None:
            return ({}, f'{self.args.phase} receipt consumption requires an explicit command PR target')
        self.target_error = api.validate_command_target(self.payload, repository=self.slug, expected_repo=self.args.expected_repo, expected_pr=self.args.expected_pr, expected_thread_id=self.args.expected_thread_id, expected_base=self.args.expected_base, expected_head=self.args.expected_head)
        return _NEXT

    def verify_target(self):
        if self.target_error:
            return ({}, self.target_error)
        age = api.datetime.now(UTC).timestamp() - self.path.stat().st_mtime
        if age > self.args.max_receipt_age:
            return ({}, f"receipt is older than {self.args.max_receipt_age} seconds")
        if not api.SHA_RE.fullmatch(self.head_sha):
            return ({}, "current HEAD is not a full commit SHA")
        dirty = api.dirty_lane(self.root)
        if dirty["status"] != "pass":
            return ({}, "worktree became dirty after the receipt was written")
        boundary = api.worktree_lane(self.root)
        if boundary["status"] != "pass":
            return ({}, "current checkout is no longer a registered worktree")
        return _NEXT

    def verify_remote(self):
        remote_base = api.remote_sha(self.root, api.TRUSTED_REMOTE, self.base_branch)
        remote_head = api.remote_sha(self.root, api.TRUSTED_REMOTE, self.branch)
        if remote_base != self.receipt_repo.get('remote_base_sha') or remote_head != self.receipt_repo.get('remote_head_sha'):
            return ({}, 'remote ancestry changed after the receipt was written')
        scope_details = self.payload.get('lanes', {}).get('scope', {}).get('details', {})
        self.declared_paths = scope_details.get('declared_paths')
        if not isinstance(self.declared_paths, list):
            return ({}, 'receipt does not contain declared scope paths')
        self.current_changed = api.changed_paths(self.root, str(self.receipt_repo.get('base_sha')), self.head_sha)
        undeclared = sorted(set(self.current_changed) - set(self.declared_paths))
        if undeclared:
            return ({}, f"current changes escaped the recorded scope: {', '.join(undeclared)}")
        self.expected_digest = hashlib.sha256(('\n'.join(sorted(set(self.declared_paths))) + '\n').encode('utf-8')).hexdigest()
        return _NEXT

    def verify_digest(self):
        if self.expected_digest != self.payload.get("receipt", {}).get("scope_digest"):
            return ({}, "receipt scope digest does not match its declared paths")
        self.worker_update = self.args.phase == "update" and self.bound_repository
        self.worker_stack = self.args.phase == "create" and self.bound_repository and (self.base_branch != "main")
        self.scope_file = getattr(self.args, "scope_file", None)
        if self.worker_update and self.scope_file is None:
            return ({}, "worker update receipt recheck requires the requested scope file")
        if self.worker_stack and self.scope_file is None:
            return ({}, "worker stacked receipt recheck requires the requested scope file")
        return _NEXT

    def verify_scope(self):
        if self.scope_file is not None:
            requested_paths, digest_or_error = api.parse_scope(self.scope_file.expanduser().resolve(), self.root)
            if not api.is_scope_digest(digest_or_error):
                return ({}, digest_or_error)
            if digest_or_error != self.expected_digest or requested_paths != sorted(self.declared_paths):
                return ({}, "requested scope does not match the receipt's declared paths")
        if self.worker_update and set(self.current_changed) != set(self.declared_paths):
            return ({}, "current changes do not match the worker update receipt scope")
        if self.worker_stack and set(self.current_changed) != set(self.declared_paths):
            return ({}, "current changes do not match the worker stacked receipt scope")
        self.review_waiver_record = None
        return _NEXT

    def verify_update(self):
        if self.args.phase == "update":
            review_details = self.payload.get("lanes", {}).get("reviews", {}).get("details", {})
            if isinstance(review_details, dict) and isinstance(review_details.get("review_waiver"), dict):
                self.review_waiver_record = review_details["review_waiver"]
        pull_request_details = self.payload.get("lanes", {}).get("pull_request", {}).get("details", {})
        receipt_pr_number = pull_request_details.get("number") if isinstance(pull_request_details, dict) else None
        self.recorded_pr_url = pull_request_details.get("url") if isinstance(pull_request_details, dict) else None
        if self.args.phase != "create":
            if type(receipt_pr_number) is not int or receipt_pr_number <= 0:
                return ({}, "non-create receipt does not record a valid PR number")
            if not isinstance(self.recorded_pr_url, str) or not self.recorded_pr_url:
                return ({}, "non-create receipt does not record its PR URL")
        self.recheck_pr_number = self.args.expected_pr if self.args.expected_pr is not None else receipt_pr_number
        return _NEXT

    def verify_required_policy(self):
        expected_check_policy_digest = None
        if self.args.phase in {'update', 'review_reconciliation'}:
            check_details = self.payload.get('lanes', {}).get('required_checks', {}).get('details', {})
            if not isinstance(check_details, dict):
                return ({}, 'receipt required-check details are malformed')
            expected_check_policy_digest = check_details.get('policy_digest')
            if not isinstance(expected_check_policy_digest, str) or not api.SCOPE_DIGEST_RE.fullmatch(expected_check_policy_digest):
                return ({}, 'receipt does not bind an authenticated required-check policy')
        hosted_error = api.recheck_hosted_state(self.root, self.args.phase, self.head_sha, expected_pr=self.recheck_pr_number, expected_repo=self.slug, expected_head_branch=self.branch, base_branch=str(self.receipt_repo.get('base_branch')), base_sha=str(self.receipt_repo.get('remote_base_sha')), review_waiver_record=self.review_waiver_record, expected_thread_id=self.args.expected_thread_id, expected_pr_url=self.recorded_pr_url, expected_check_policy_digest=expected_check_policy_digest)
        if hosted_error:
            return ({}, hosted_error)
        return (self.payload, None)

    def check_local_state(self):
        if (decision := self.read_receipt()) is not _NEXT:
            return decision
        if (decision := self.verify_branch()) is not _NEXT:
            return decision
        if (decision := self.verify_target()) is not _NEXT:
            return decision
        if (decision := self.verify_remote()) is not _NEXT:
            return decision
        if (decision := self.verify_digest()) is not _NEXT:
            return decision
        if (decision := self.verify_scope()) is not _NEXT:
            return decision
        return _NEXT

    def check_hosted_state(self):
        if (decision := self.verify_update()) is not _NEXT:
            return decision
        return self.verify_required_policy()
