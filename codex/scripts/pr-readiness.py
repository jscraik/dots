"""Run the phase-aware, evidence-first pull-request readiness gate.

The create phase proves that a pushed branch has current remote ancestry, an
explicit scope, and a clean worktree before a PR may be created. The update
phase additionally proves that the hosted PR points at the current head and
that its reported checks and reviews are current. A receipt is bound to the
branch, head, base, phase, and scope digest so hooks can reject stale proof.

Use --phase update --export-review-clearance to print an incomplete source-bound
disposition template. Export does not write a receipt or grant review clearance.
Export requires two matching source inventories and fails closed on drift or a
failed recheck; this detects observed changes, not an atomic GitHub snapshot.

Committed scope includes deletions and both sides of renames. Paths are read
without Git quoting; non-UTF-8, line-breaking, and outer-whitespace names fail
closed because the UTF-8 line-based scope file cannot declare them exactly.
"""

from __future__ import annotations

import importlib.util as _scope_import
from pathlib import Path as _ScopePath

_scope_spec = _scope_import.spec_from_file_location(
    'dots_migration_scope', _ScopePath(__file__).resolve().with_name('migration_scope.py'))
if _scope_spec is None or _scope_spec.loader is None:
    raise RuntimeError('Disposable migration scope is unavailable')
_scope = _scope_import.module_from_spec(_scope_spec)
_scope_spec.loader.exec_module(_scope)
require_policy_environment = _scope.require_policy_environment
require_policy_scope = _scope.require_policy_scope
require_policy_path = _scope.require_policy_path
require_policy_output = _scope.require_policy_output

require_policy_scope()
require_policy_environment()

import argparse as argparse  # noqa: E402
import hashlib  # noqa: E402
import importlib.util  # noqa: E402
import os as os  # noqa: E402
import re  # noqa: E402
import subprocess as subprocess  # noqa: E402
from datetime import UTC as UTC, datetime as datetime  # noqa: E402
from functools import lru_cache  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402


@lru_cache(maxsize=1)
def _coderabbit_summary_adapter() -> Any:
    """Load the trusted sibling only when structured review evidence needs it."""
    # Legacy reply parsing runs with Python -I. Do not
    # add a new import-time dependency or restore the caller's path to sys.path.
    spec = importlib.util.spec_from_file_location(
        "pr_coderabbit_summary", Path(__file__).resolve().with_name("pr_coderabbit_summary.py"))
    if spec is None or spec.loader is None:
        raise ImportError("CodeRabbit summary adapter is unavailable")
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    return adapter

SCHEMA_VERSION = "pr-readiness/v1"
SERVICE_NAME = "pr-readiness"
PHASES = ("create", "review_inspection", "review_reconciliation", "update")
TRUSTED_REMOTE = "origin"
RECEIPT_LANES = (
    "remote_ancestry",
    "dirty_worktree",
    "worktree_boundary",
    "scope",
    "pull_request",
    "required_checks",
    "reviews",
)
REVIEW_WAIVER_SCHEMA = "pr-readiness-review-waiver/v1"
REQUIRED_CHECK_POLICY_SCHEMA = "required-check-policy/v1"
REVIEW_WAIVER_SCOPE = "missing independent bot approvals only"
REVIEW_WAIVER_GOVERNANCE_FIELDS = (
    "rule_or_section",
    "tracking_ticket",
    "expiry_or_adr",
)
SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
SCOPE_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
DEFAULT_TIMEOUT = 15
REPLY_TIMEOUT = 30
SUCCESS_CHECKS = {"success", "successful"}
PENDING_CHECKS = {"queued", "pending", "in_progress", "requested", "waiting", "expected"}
FAILED_CHECKS = {"failure", "failed", "error", "cancelled", "timed_out", "startup_failure", "action_required"}
CODERABBIT_CHECK_APP = {"id": 347564, "slug": "coderabbitai"}
CODERABBIT_CHECK_ATTEMPT = re.compile(r"coderabbit-review-progress-v1:[0-9a-f]{64}")
CODERABBIT_UNAVAILABLE_ATTEMPTS = {
    "neutral": ("Review rate limited",),
    "skipped": ("Review paused", "Review skipped: reviews are disabled for this base branch"),
}
BOT_REVIEWERS = {
    "coderabbitai": "CodeRabbit",
    "chatgpt-codex-connector": "Codex",
    "tessl-reviewer": "Tessl Reviewer",
}
REQUIRED_BOT_REVIEWERS = {login: BOT_REVIEWERS[login] for login in ("coderabbitai", "chatgpt-codex-connector")}
BOT_REVIEW_NO_FINDINGS_RE = re.compile(
    r"\bno\s+(?:actionable\s+)?(?:comments?|findings?)\b",
    re.IGNORECASE,
)
BOT_REVIEW_BLOCKED_RE = re.compile(
    r"\b(?:quota\s+(?:exceeded|exhausted|limit(?:s|ed)?)|usage\s+limits?|rate[- ]limited|rate\s+limit|review\s+failed|review\s+error|unable\s+to\s+review|error\s*:\s*review\s+unavailable)\b",
    re.IGNORECASE,
)
BOT_REPLY_STATUS_PATTERN = (
    r"^\s*(?:(?:error|review\s+unavailable)\s*:\s*)?"
    r"(?:(?:API\s+)?rate\s+limit(?:\s+(?:exceeded|reached))?|rate[- ]limited|"
    r"review\s+(?:failed|error|unavailable)|unable\s+to\s+review|"
    r"quota\s+(?:exceeded|exhausted|limit(?:s|ed)?)|usage\s+limits?|"
    r"(?:authentication|authorization)\s+(?:failed|error|denied)|"
    r"(?:(?:HTTP\s+)?401\s+)?unauthorized|(?:HTTP\s+)?403\s+forbidden|permission\s+denied)"
)
BOT_REPLY_BLOCKED_RE = re.compile(
    BOT_REPLY_STATUS_PATTERN +
    r"(?:\s*:\s*(?:quota\s+(?:exceeded|exhausted)|(?:API\s+)?rate\s+limit\s+(?:exceeded|reached)))?"
    r"[.!]?(?:\s+(?:Please\s+)?(?:try\s+again\s+later|retry\s+the\s+request)[.!]?)?\s*$",
    re.IGNORECASE | re.MULTILINE,
)
BOT_OUTPUT_DIAGNOSTIC_RE = re.compile(
    BOT_REPLY_STATUS_PATTERN + r"[.!]?[ \t]*:[ \t]*\S[^\r\n]*$",
    re.IGNORECASE | re.MULTILINE,
)
AUTH_FAILURE_SEQUENCE_RE = re.compile(
    r"\b(?:auth|authentication|authorization)\b(?:\s+[a-z0-9_-]+){0,3}\s+"
    r"\b(?:failed|failure|denied|blocked|unavailable|expired)\b"
    r"(?=\s*(?:$|[.!?:;,]|while\b|during\b|from\b|on\b|request\b|response\b|review\b|reviewing\b))",
    re.IGNORECASE,
)
UNAUTHORIZED_RESPONSE_RE = re.compile(
    r"(?:\b401\s+unauthori[sz]ed\b|\bunauthori[sz]ed(?=$|[.:;!?])|\bunauthori[sz]ed\s+(?:response|error|credentials?|login|token)\b)",
    re.IGNORECASE,
)
STANDALONE_AUTH_RESPONSE_RE = re.compile(
    r"(?:^\s*(?:http\s*)?401(?:\s+unauthori[sz]ed)?[.!]?\s*$|^\s*unauthori[sz]ed request[.!]?\s*$)",
    re.IGNORECASE,
)
# Match an actual unauthorized response line, rather than every prose mention
# of 401. Review text may discuss an implementation that intentionally returns
# HTTP 401; response evidence must be bare, explicitly unauthorized, or carry
# a credential failure marker.
AUTH_STATUS_RESPONSE_RE = re.compile(
    r"(?im)^\s*(?:http\s*)?401(?:\s+unauthori[sz]ed\b|\s*[:,-]\s*(?:bad|invalid)\s+credentials?\b.*|\s*[.!]?\s*)$"
)
PERMISSION_DENIED_RESPONSE_RE = re.compile(
    r"(?im)^(?:\s*(?:http\s*)?403(?:\s+forbidden\b|\s*$).*|\s*resource\s+not\s+accessible\s+by\s+integration[.!]?\s*)$"
)
AUTH_ERROR_RESPONSE_RE = re.compile(
    r"\b(?:auth|authentication|authorization)\s+error\b"
    r"(?=\s*(?:$|[.!?:;,]|while\b|during\b|from\b|on\b|request\b|response\b|review\b|reviewing\b))",
    re.IGNORECASE,
)
CREDENTIAL_FAILURE_RESPONSE_RE = re.compile(
    r"(?im)^\s*(?:bad|invalid)\s+credentials?\b.*$|^\s*credentials?\s+expired\b.*$",
)
EXPLICIT_SHA_BINDING_RE = re.compile(
    r"\b(?:commit|sha(?:-?1)?|head|revision|ref|for)\b"
    r"(?:\s+(?:commit|sha(?:-?1)?|head|revision|ref))?"
    r"\s*(?::|=|#|is|of|for)?\s*([0-9a-f]{7,64})\b",
    re.IGNORECASE,
)




class _GateAPI:
    """Share the entry point's live bindings even under runpy and isolated imports."""

    def __getattr__(self, name):
        try:
            return globals()[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


def _component(name, expected):
    # Read once so the bytes executed under -I are exactly those checked.
    path = Path(__file__).resolve().with_name(name + ".py")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ImportError(f"Readiness component differs from the reviewed source: {name}")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    module.api = _GateAPI()
    module.api.__doc__ = __doc__
    exec(compile(raw, str(path), "exec"), module.__dict__)
    return module

_scope_gate = _component("pr_gate_scope", "7c089be174a13c00e3b9c29a3bebb5417301e267c76294ad285c771ab47a48f8")
CommandFailure = _scope_gate.CommandFailure
run_command = _scope_gate.run_command
git = _scope_gate.git
lane = _scope_gate.lane
load_review_waiver = _scope_gate.load_review_waiver
validate_review_waiver_record = _scope_gate.validate_review_waiver_record
blocker = _scope_gate.blocker
add_service_identity = _scope_gate.add_service_identity
resolve_root = _scope_gate.resolve_root
current_worktree = _scope_gate.current_worktree
origin_repository_slug = _scope_gate.origin_repository_slug
remote_sha = _scope_gate.remote_sha
parse_scope = _scope_gate.parse_scope
is_scope_digest = _scope_gate.is_scope_digest
changed_file_records = _scope_gate.changed_file_records
changed_paths = _scope_gate.changed_paths
worktree_lane = _scope_gate.worktree_lane
dirty_lane = _scope_gate.dirty_lane
_hosted_gate = _component("pr_gate_hosted", "06a27bd69303b0d1b6a855db1835881a2be3033a5c7c9dc32797e2a2da19603b")
worker_branch_pr = _hosted_gate.worker_branch_pr
gh_pr = _hosted_gate.gh_pr
repository_slug = _hosted_gate.repository_slug
hosted_remote_sha = _hosted_gate.hosted_remote_sha
_parse_review_thread_page = _hosted_gate._parse_review_thread_page
review_threads = _hosted_gate.review_threads
_requirements_gate = _component("pr_gate_requirements", "7394a15acacfabb98c79aa33ad28ce71c31963187f7e3fdef8257be2bd67576e")
_required_check_record = _requirements_gate._required_check_record
_required_check_sort_key = _requirements_gate._required_check_sort_key
_provider_inventory = _requirements_gate._provider_inventory
_required_policy_payloads = _requirements_gate._required_policy_payloads
_exact_base_snapshot = _requirements_gate._exact_base_snapshot
_record_pages = _requirements_gate._record_pages
_classic_inventory_needed = _requirements_gate._classic_inventory_needed
_fetch_classic_protection = _requirements_gate._fetch_classic_protection
_classic_protection = _requirements_gate._classic_protection
_sorted_required_checks = _requirements_gate._sorted_required_checks
_classic_check_records = _requirements_gate._classic_check_records
_classic_policy_fields = _requirements_gate._classic_policy_fields
_branch_policy_source = _requirements_gate._branch_policy_source
_ruleset_checks = _requirements_gate._ruleset_checks
_normalized_ruleset_checks = _requirements_gate._normalized_ruleset_checks
_required_ruleset_source = _requirements_gate._required_ruleset_source
_required_ruleset_sources = _requirements_gate._required_ruleset_sources
_required_policy_record = _requirements_gate._required_policy_record
_parse_required_policy = _requirements_gate._parse_required_policy
_required_check_policy = _requirements_gate._required_check_policy
_inventory_gate = _component("pr_gate_inventory", "f062a5e0d8a777c2617550d4d707d43707ca86406a76014dfd421ddbde09119d")
CIRCLECI_STATUS_APP_ID = _inventory_gate.CIRCLECI_STATUS_APP_ID
CIRCLECI_STATUS_BOT_ID = _inventory_gate.CIRCLECI_STATUS_BOT_ID
CIRCLECI_STATUS_BOT_NODE = _inventory_gate.CIRCLECI_STATUS_BOT_NODE
_circleci_status_node = _inventory_gate._circleci_status_node
_CIRCLECI_STATUS_QUERY = _inventory_gate._CIRCLECI_STATUS_QUERY
_CIRCLECI_STATUS_MALFORMED = _inventory_gate._CIRCLECI_STATUS_MALFORMED
_check_graphql_command = _inventory_gate._check_graphql_command
_circleci_node_matches = _inventory_gate._circleci_node_matches
_apply_circleci_nodes = _inventory_gate._apply_circleci_nodes
_set_circleci_requirement = _inventory_gate._set_circleci_requirement
_circleci_status_page = _inventory_gate._circleci_status_page
_enrich_circleci_statuses = _inventory_gate._enrich_circleci_statuses
_raw_check_evidence = _inventory_gate._raw_check_evidence
_check_run_pages = _inventory_gate._check_run_pages
_check_run_has_identity = _inventory_gate._check_run_has_identity
_check_run_record = _inventory_gate._check_run_record
_coderabbit_check_base = _inventory_gate._coderabbit_check_base
_add_coderabbit_join = _inventory_gate._add_coderabbit_join
_status_context_record = _inventory_gate._status_context_record
_collect_check_runs = _inventory_gate._collect_check_runs
_append_commit_statuses = _inventory_gate._append_commit_statuses
_parse_current_check_inventory = _inventory_gate._parse_current_check_inventory
_current_check_inventory = _inventory_gate._current_check_inventory
_workflows_gate = _component("pr_gate_workflows", "cf2e6b1c17f1986ca3527a4234f059d21e22a20607c0e28b0e4f812218c7e7a7")
_WORKFLOW_CHECK_QUERY = _workflows_gate._WORKFLOW_CHECK_QUERY
_WORKFLOW_CHECK_MALFORMED = _workflows_gate._WORKFLOW_CHECK_MALFORMED
_workflow_node_matches = _workflows_gate._workflow_node_matches
_workflow_run_id = _workflows_gate._workflow_run_id
_join_coderabbit_suite = _workflows_gate._join_coderabbit_suite
_workflow_joined_record = _workflows_gate._workflow_joined_record
_workflow_nodes = _workflows_gate._workflow_nodes
_workflow_identity = _workflows_gate._workflow_identity
_join_workflow_page = _workflows_gate._join_workflow_page
_chronological_check_records = _workflows_gate._chronological_check_records
_enrich_check_workflows = _workflows_gate._enrich_check_workflows
required_checks_snapshot = _workflows_gate.required_checks_snapshot
_check_timestamp = _workflows_gate._check_timestamp
_check_lifecycle = _workflows_gate._check_lifecycle
_check_run_lifecycle = _workflows_gate._check_run_lifecycle
_check_run_identity = _workflows_gate._check_run_identity
_check_app_identity = _workflows_gate._check_app_identity
_check_identity = _workflows_gate._check_identity
_group_observed_checks = _workflows_gate._group_observed_checks
_attempt_timestamp = _workflows_gate._attempt_timestamp
_observed_check_rank = _workflows_gate._observed_check_rank
_latest_observed_check = _workflows_gate._latest_observed_check
_observed_check_outcomes = _workflows_gate._observed_check_outcomes
_observed_checks_result = _workflows_gate._observed_checks_result
observed_checks_lane = _workflows_gate.observed_checks_lane
_attempts_gate = _component("pr_gate_attempts", "342ba1e007beea35d2e271237b9b00e27d81c8ab0cc504373fb829e3a3a97243")
_required_policy_shape_matches = _attempts_gate._required_policy_shape_matches
_required_identities_are_canonical = _attempts_gate._required_identities_are_canonical
_required_policy_digest = _attempts_gate._required_policy_digest
_validated_required_check_policy = _attempts_gate._validated_required_check_policy
_check_required_for_pr = _attempts_gate._check_required_for_pr
_supports_required_check_attribution = _attempts_gate._supports_required_check_attribution
_check_matches_requirement = _attempts_gate._check_matches_requirement
CheckAttempt = _attempts_gate.CheckAttempt
_coderabbit_check_for_head = _attempts_gate._coderabbit_check_for_head
_positive_check_id = _attempts_gate._positive_check_id
_coderabbit_attempt_is_bound = _attempts_gate._coderabbit_attempt_is_bound
_has_bound_required_status = _attempts_gate._has_bound_required_status
_coderabbit_attempt_groups = _attempts_gate._coderabbit_attempt_groups
_retired_coderabbit_attempts = _attempts_gate._retired_coderabbit_attempts
_superseded_attempt = _attempts_gate._superseded_attempt
_current_check_attempts = _attempts_gate._current_check_attempts
_rollup_attempt_identity = _attempts_gate._rollup_attempt_identity
_optional_coderabbit_attempt = _attempts_gate._optional_coderabbit_attempt
_coderabbit_attempt_is_unavailable = _attempts_gate._coderabbit_attempt_is_unavailable
_uniquely_joined_attempt = _attempts_gate._uniquely_joined_attempt
_optional_coderabbit_rollup = _attempts_gate._optional_coderabbit_rollup
_checks_gate = _component("pr_gate_checks", "5014e54eab1e5f7f34e9a926df8826708648e5cccdbb2ee98f2db99e4728d067")
CHECK_COLLECTION_ERRORS = _checks_gate.CHECK_COLLECTION_ERRORS
_blocked_check_collection = _checks_gate._blocked_check_collection
_required_context_label = _checks_gate._required_context_label
_missing_check_requirements = _checks_gate._missing_check_requirements
_absent_required_checks = _checks_gate._absent_required_checks
_required_attempts_outcome = _checks_gate._required_attempts_outcome
_stronger_check_outcome = _checks_gate._stronger_check_outcome
_combine_check_outcomes = _checks_gate._combine_check_outcomes
_evaluate_current_check_attempts = _checks_gate._evaluate_current_check_attempts
checks_lane = _checks_gate.checks_lane
_checks_from_execution_inventory = _checks_gate._checks_from_execution_inventory
_reconciliation_rate_limit_view = _checks_gate._reconciliation_rate_limit_view
_with_rate_limit_pending = _checks_gate._with_rate_limit_pending
_rate_limit_signature = _checks_gate._rate_limit_signature
_is_current_coderabbit_rate_limit = _checks_gate._is_current_coderabbit_rate_limit
_reconciliation_rate_limit_matches = _checks_gate._reconciliation_rate_limit_matches
_queued_rate_limit = _checks_gate._queued_rate_limit
_inspection_check_outcome = _checks_gate._inspection_check_outcome
_reconciliation_rollup_is_known = _checks_gate._reconciliation_rollup_is_known
_reconciliation_check_outcome = _checks_gate._reconciliation_check_outcome
phase_checks_lane = _checks_gate.phase_checks_lane
_review_identity_gate = _component("pr_gate_review_identity", "efa7c365e78186d5d5c1cd397ef3df9288d1d15c9872a98ab719c1a7a9e61593")
_review_login = _review_identity_gate._review_login
_human_review_login = _review_identity_gate._human_review_login
_review_sha = _review_identity_gate._review_sha
_review_submitted_at = _review_identity_gate._review_submitted_at
_review_body = _review_identity_gate._review_body
_body_has_current_head = _review_identity_gate._body_has_current_head
_body_has_other_head = _review_identity_gate._body_has_other_head
_bot_review_has_explicit_no_findings = _review_identity_gate._bot_review_has_explicit_no_findings
_reply_statement_in_pinned_runtime = _review_identity_gate._reply_statement_in_pinned_runtime
_coderabbit_reply_body = _review_identity_gate._coderabbit_reply_body
_completed_source_verdict = _review_identity_gate._completed_source_verdict
_source_inspection_disclosure = _review_identity_gate._source_inspection_disclosure
_reply_gate = _component("pr_gate_reply", "7af6b3692cdb37ffdc8bcea232f49e04ba129f15819c2c9db50131fe2e5c475e")
_coderabbit_reply_statement = _reply_gate._coderabbit_reply_statement
_codex_body_gate = _component("pr_gate_codex_body", "47efcba4f3723235640807ae0245f03aa027f62fd9d8f394e22c010636d7e731")
_CODEX_ABOUT_GITHUB_FOOTER = _codex_body_gate._CODEX_ABOUT_GITHUB_FOOTER
_CODEX_VIEW_TASK_FOOTER_RE = _codex_body_gate._CODEX_VIEW_TASK_FOOTER_RE
_codex_clearance_footer = _codex_body_gate._codex_clearance_footer
_codex_receipt_body = _codex_body_gate._codex_receipt_body
_codex_no_findings_reply = _codex_body_gate._codex_no_findings_reply
_codex_no_findings_report = _codex_body_gate._codex_no_findings_report
_codex_positive_clearance = _codex_body_gate._codex_positive_clearance
_unique_provider_object = _codex_body_gate._unique_provider_object
_codex_state_summary_body = _codex_body_gate._codex_state_summary_body
_codex_security_findings = _codex_body_gate._codex_security_findings
_codex_code_completion = _codex_body_gate._codex_code_completion
_codex_event_time = _codex_body_gate._codex_event_time
_codex_service_user = _codex_body_gate._codex_service_user
_codex_receipts_gate = _component("pr_gate_codex_receipts", "6191274f72dcc2bf3cc732c7eb2a9cc2b65bfdaf4d0fd2562bc9e025aad16668")
_codex_reactions = _codex_receipts_gate._codex_reactions
_codex_matching_reaction = _codex_receipts_gate._codex_matching_reaction
_codex_completion_snapshot = _codex_receipts_gate._codex_completion_snapshot
_codex_receipts_unedited = _codex_receipts_gate._codex_receipts_unedited
_codex_consistent_author = _codex_receipts_gate._codex_consistent_author
_codex_correlated_receipts = _codex_receipts_gate._codex_correlated_receipts
codex_completion_review = _codex_receipts_gate.codex_completion_review
_rabbit_status_gate = _component("pr_gate_rabbit_status", "e5798eed8dfd5607b50e8b0e284fd662e75e4463c996985440c8b485f29bc41d")
_coderabbit_statuses = _rabbit_status_gate._coderabbit_statuses
_coderabbit_native_sources = _rabbit_status_gate._coderabbit_native_sources
_edited_warning_start = _rabbit_status_gate.edited_warning_start
_coderabbit_commit_pulls = _rabbit_status_gate._coderabbit_commit_pulls
_coderabbit_benign_details = _rabbit_status_gate._coderabbit_benign_details
_coderabbit_recent_layout = _rabbit_status_gate._coderabbit_recent_layout
_coderabbit_status_layout = _rabbit_status_gate._coderabbit_status_layout
_rabbit_completion_gate = _component("pr_gate_rabbit_completion", "5c75358e70fcd54f92778e0174b771fc29f39ba3dbd53ed6530969c83d2eed23")
coderabbit_completion_review = _rabbit_completion_gate.coderabbit_completion_review
_reports_gate = _component("pr_gate_reports", "2ae09925434338beec6ab033548bd058c4ae7fbee99206797e29680087675bcf")
_codex_state_summary_informational = _reports_gate._codex_state_summary_informational
_codex_security_report = _reports_gate._codex_security_report
_codex_informational_report = _reports_gate._codex_informational_report
_codex_security_report = _reports_gate._codex_security_report
_tessl_gate = _component("pr_gate_tessl", "cc7e3cb8e1d225c76fed246a1528f88d74880b9d140b8d25e240dae67c8794f8")
TESSL_PROJECT_PREFLIGHT_NARRATIVE = _tessl_gate.TESSL_PROJECT_PREFLIGHT_NARRATIVE
TESSL_MISSING_DESCRIPTION_NARRATIVE = _tessl_gate.TESSL_MISSING_DESCRIPTION_NARRATIVE
TESSL_PID_MARKER_NARRATIVE = _tessl_gate.TESSL_PID_MARKER_NARRATIVE
TESSL_ZERO_FINDING_REVIEW_TEMPLATE = _tessl_gate.TESSL_ZERO_FINDING_REVIEW_TEMPLATE
TESSL_INCREMENTAL_CLEAN_NARRATIVE = _tessl_gate.TESSL_INCREMENTAL_CLEAN_NARRATIVE
TESSL_CHECKED_NARRATIVES = _tessl_gate.TESSL_CHECKED_NARRATIVES
TESSL_INCREMENTAL_ZERO_FINDING_TEMPLATE = _tessl_gate.TESSL_INCREMENTAL_ZERO_FINDING_TEMPLATE
_authoring_history_envelope = _tessl_gate._authoring_history_envelope
_tessl_bot_entry = _tessl_gate._tessl_bot_entry
_tessl_review_narrative = _tessl_gate._tessl_review_narrative
_tessl_review_is_clean = _tessl_gate._tessl_review_is_clean
_tessl_review_is_acceptable = _tessl_gate._tessl_review_is_acceptable
_tessl_historical_clean_review = _tessl_gate._tessl_historical_clean_review
tessl_check_inventory = _tessl_gate.tessl_check_inventory
_join_tessl_review_check = _tessl_gate._join_tessl_review_check
TESSL_RUN_ID_PATTERN = _tessl_gate.TESSL_RUN_ID_PATTERN
TESSL_FINDING_ID_PATTERN = _tessl_gate.TESSL_FINDING_ID_PATTERN
TESSL_AI_NOTICE = _tessl_gate.TESSL_AI_NOTICE
_tessl_single_advisory = _tessl_gate._tessl_single_advisory
_tessl_placed_finding = _tessl_gate._tessl_placed_finding
_tessl_addressed_reply = _tessl_gate._tessl_addressed_reply
_reconciled_tessl_advisory = _tessl_gate._reconciled_tessl_advisory
_review_sources_gate = _component("pr_gate_review_sources", "ec2354057e81305423529f8553250e7fe202bd69bb27c8c406954341e40724f4")
_bot_review_is_acceptable = _review_sources_gate._bot_review_is_acceptable
_bot_review_has_blocked_response = _review_sources_gate._bot_review_has_blocked_response
_coderabbit_unbound_positive = _review_sources_gate._coderabbit_unbound_positive
_should_replace_timestamped_candidate = _review_sources_gate._should_replace_timestamped_candidate
current_head_bot_reviews = _review_sources_gate.current_head_bot_reviews
review_comments = _review_sources_gate.review_comments
_paginated_comments = _review_sources_gate._paginated_comments
review_repository_host = _review_sources_gate.review_repository_host
review_inventory_collection = _review_sources_gate.review_inventory_collection
clearance_sources = _review_sources_gate.clearance_sources
collect_clearance_sources = _review_sources_gate.collect_clearance_sources
inspection_request_body = _review_sources_gate.inspection_request_body
issue_comments = _review_sources_gate.issue_comments
authenticated_review_actor = _review_sources_gate.authenticated_review_actor
reinspection_request_body = _review_sources_gate.reinspection_request_body
_review_comments_gate = _component("pr_gate_review_comments", "d7206ad2bdc29bf0fd1a9e0a3970b29fb7aef86023148240cc61013cbe58a614")
recorded_review_entries = _review_comments_gate.recorded_review_entries
_coderabbit_action_notification = _review_comments_gate._coderabbit_action_notification
_neutral_recorded_reply = _review_comments_gate._neutral_recorded_reply
current_head_bot_comments = _review_comments_gate.current_head_bot_comments
current_head_bot_issue_comments = _review_comments_gate.current_head_bot_issue_comments
_comment_timestamp = _review_comments_gate._comment_timestamp
_review_timestamp = _review_comments_gate._review_timestamp
_ordered_event_time = _review_comments_gate._ordered_event_time
_review_blocker_shape_hints = _review_comments_gate._review_blocker_shape_hints
_concerns_gate = _component("pr_gate_concerns", "201185ae3a7406c3fe8f700acf83b67ed6ecfb571f04f03673c28d881bdb47d7")
outstanding_bot_concerns = _concerns_gate.outstanding_bot_concerns
review_clearance_guidance = _concerns_gate.review_clearance_guidance
native_review_diagnostics = _concerns_gate.native_review_diagnostics
reviewers_for_clearance = _concerns_gate.reviewers_for_clearance
CODERABBIT_BOT_SEAT_SKIP_TEMPLATE = _concerns_gate.CODERABBIT_BOT_SEAT_SKIP_TEMPLATE
_bot_response_is_only_unavailability = _concerns_gate._bot_response_is_only_unavailability
_endorsements_gate = _component("pr_gate_endorsements", "450e0bbcf59fa6ebb67e7b4c83e5f1ba1fc8dba035d5188901af381e12210a3b")
repair_endorsement_lane = _endorsements_gate.repair_endorsement_lane
_review_document_blob = _endorsements_gate._review_document_blob
review_requirement = _endorsements_gate.review_requirement
_documentation_requirement = _endorsements_gate._documentation_requirement
_documentation_only = _endorsements_gate._documentation_only
_inspection_gate = _component("pr_gate_inspection", "4cec5cfd9e0c647e581c8c15afd97a6e652252484c8dc1747c901d0295ad9ba3")
_standalone_coderabbit_quota = _inspection_gate._standalone_coderabbit_quota
_normalize_standalone_quota = _inspection_gate._normalize_standalone_quota
_metadata_verification_matches = _inspection_gate._metadata_verification_matches
_independent_inspection_report = _inspection_gate._independent_inspection_report
_inspection_provenance_matches = _inspection_gate._inspection_provenance_matches
_reviews_gate = _component("pr_gate_reviews", "6600fb6cf3036c1bdfc9f0892f17565e50482d4d000811ddc64962ea6cafa4db")
reviews_lane = _reviews_gate.reviews_lane
_results_gate = _component("pr_gate_results", "c9e3cef33386723495e8a877fc4be55c299a2314b27a3a9b7abce5ae3e58022a")
review_inspection_authority = _results_gate.review_inspection_authority
review_inspection_lane = _results_gate.review_inspection_lane
review_reconciliation_lane = _results_gate.review_reconciliation_lane
default_receipt = _results_gate.default_receipt
worker_update_matches = _results_gate.worker_update_matches
readiness_pull_request = _results_gate.readiness_pull_request
build_result = _results_gate.build_result
_freshness_gate = _component("pr_gate_freshness", "3381c20b5864c5bba9062925000a60bc20f68797e7a2e3e922e31e3494599a2a")
recheck_hosted_state = _freshness_gate.recheck_hosted_state
validate_command_target = _freshness_gate.validate_command_target
_receipts_gate = _component("pr_gate_receipts", "15b5389cd69ff39cec0620cc21a02acaea9d98d8cafea4e93eaa86bf40af8255")
validate_receipt_schema = _receipts_gate.validate_receipt_schema
validate_receipt = _receipts_gate.validate_receipt
_lifecycle_gate = _component("pr_gate_lifecycle", "d3a19237593e41309d720029a905e54de147a996bb845908ec53a24c5d53e424")
LifecycleOutcomeUnverified = _lifecycle_gate.LifecycleOutcomeUnverified
_lifecycle_request = _lifecycle_gate._lifecycle_request
_github_repository_matches = _lifecycle_gate._github_repository_matches
_github_pr_url_matches = _lifecycle_gate._github_pr_url_matches
_lifecycle_target = _lifecycle_gate._lifecycle_target
_lifecycle_local_context = _lifecycle_gate._lifecycle_local_context
_lifecycle_origin_matches = _lifecycle_gate._lifecycle_origin_matches
_lifecycle_snapshot = _lifecycle_gate._lifecycle_snapshot
require_hosted_lifecycle_scope = _lifecycle_gate.require_hosted_lifecycle_scope
_lifecycle_transition = _lifecycle_gate._lifecycle_transition
_lifecycle_execute = _lifecycle_gate._lifecycle_execute
_draft_refs_match = _lifecycle_gate._draft_refs_match
_close_unexpected_draft = _lifecycle_gate._close_unexpected_draft
_command_gate = _component("pr_gate_command", "85d13169e04313e3a56ba40f41a04501cee409f3bac1e972bdcaa008a8a8fe30")
apply_draft_create = _command_gate.apply_draft_create
parse_args = _command_gate.parse_args
require_hosted_repository = _command_gate.require_hosted_repository
run_readiness = _command_gate.run_readiness


def main() -> int:
    args = parse_args()
    with _scope.readiness_resources(args.lifecycle or args.phase, request=args):
        return run_readiness(args)


if __name__ == "__main__":
    raise SystemExit(main())
