"""PR readiness checks."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]


CHECK_COLLECTION_ERRORS = (
    "required-check policy requires an exact PR base branch and commit",
    "required-check branch policy inventory unavailable",
    "required-check ruleset inventory unavailable",
    "required workflow policy cannot be authenticated by the required-check lane",
    "required-check evidence requires an exact PR head",
    "current-head check-run inventory unavailable",
    "current-head status-context inventory unavailable",
    "current-head CircleCI status identity inventory unavailable",
    "current-head CircleCI status identity inventory malformed or unstable",
    "current-head check inventory has duplicate node identities",
    "required-check workflow identity inventory unavailable",
    "required-check workflow identity inventory malformed or unstable",
    "required-check policy changed during evidence collection",
)


def _blocked_check_collection(pr: dict[str, Any], head_sha: str, error: str | None) -> dict[str, Any]:
    reason = pr.get("requiredCheckPolicyError")
    stage = "execution" if isinstance(reason, str) and reason.startswith(
        ("current-head", "required-check workflow")
    ) else "policy"
    # Surface only messages owned by the collector, since provider errors are untrusted.
    if reason in CHECK_COLLECTION_ERRORS:
        error = reason
    elif reason:
        error = f"authenticated required-check {stage} collection is unavailable"
    return api.lane("blocked", error or "required-check policy is unavailable",
                head_sha=head_sha, collection_stage=stage)


def _required_context_label(requirement: dict[str, Any]) -> str:
    context, app_id = requirement["context"], requirement["app_id"]
    return context if app_id is None else f"{context} (App {app_id})"


def _missing_check_requirements(
    policy: dict[str, Any], evidence: list[dict[str, Any]], head_sha: str, pr_number: Any,
) -> list[dict[str, Any]]:
    return [requirement for requirement in policy["required_checks"]
            if not any(api._check_matches_requirement(item, requirement, head_sha, pr_number)
                       for item in evidence)]


def _absent_required_checks(
    missing: list[dict[str, Any]], evidence: list[dict[str, Any]], head_sha: str, digest: str,
) -> dict[str, Any]:
    statuses = [item.get("context") for item in evidence if item.get("__typename") == "StatusContext"]
    unsupported = [item["context"] for item in missing if item["app_id"] is not None and item["context"] in statuses]
    labels = [api._required_context_label(item) for item in missing]
    if unsupported:
        return api.lane("blocked", "App-bound commit-status publisher identity cannot be authenticated",
                    head_sha=head_sha, unsupported_contexts=unsupported, missing=labels)
    return api.lane("blocked", "required checks are absent: " + ", ".join(labels),
                head_sha=head_sha, policy_digest=digest, missing=labels)


def _required_attempts_outcome(
    attempts: list[dict[str, Any]], required: list[dict[str, Any]], head_sha: str, pr_number: Any,
) -> dict[str, Any] | None:
    if not required:
        return None
    eligible = [item for item in attempts if any(
        api._check_matches_requirement(item, requirement, head_sha, pr_number) for requirement in required
    )]
    return api.observed_checks_lane({"statusCheckRollup": eligible}, head_sha, attempt_order=True)


def _stronger_check_outcome(observed: dict[str, Any], candidate: dict[str, Any] | None) -> dict[str, Any]:
    if candidate is not None and (
        candidate["status"] == "fail" or (candidate["status"] == "blocked" and observed["status"] != "fail")
    ):
        return candidate
    return observed


def _combine_check_outcomes(
    observed: dict[str, Any], inventory: dict[str, Any], required: dict[str, Any] | None,
    policy: dict[str, Any],
) -> dict[str, Any]:
    # A success in any snapshot cannot clear a failure or queued rerun in another.
    unknown = any(result and result.get("details", {}).get("unknown_checks")
                  for result in (inventory, observed, required))
    combined = api._stronger_check_outcome(api._stronger_check_outcome(observed, inventory), required)
    combined.setdefault("details", {}).update(
        policy_digest=policy["digest"], required_checks=policy["required_checks"],
        missing=[], unknown_required=unknown,
    )
    return combined


def _completed_notice(row, visible, conclusion):
    return (row.get("__typename") == "CheckRun"
            and row.get("status") == "completed" and row.get("conclusion") == conclusion
            and visible.get("status") in ("COMPLETED", "completed")
            and visible.get("conclusion") in (conclusion.upper(), conclusion)
            and visible.get("workflowName") in (None, "")
            and all(visible.get(k, row.get(k)) == row.get(k) for k in ("app", "head_sha", "id", "node_id"))
            and api._rollup_attempt_identity(row) == api._rollup_attempt_identity(visible))


def _same_cubic_notice(row, visible, pr, policy, head, binding="cubicRewriteBase"):
    slug, number = policy["repository"], pr.get("number")
    started = api._codex_event_time(row.get("startedAt"))
    completed = api._codex_event_time(row.get("completedAt"))
    return (api._positive_check_id(number) and pr.get("headRefOid") == row.get("head_sha") == head
            and pr.get("url") == f"https://github.com/{slug}/pull/{number}"
            and row.get("app") == {"id": 1082092, "slug": "cubic-dev-ai"}
            and row.get(binding) == pr.get("baseRefOid") == policy["base_sha"]
            and row.get("isRequired") is False and row.get("required_for_pr") is None
            and visible.get("isRequired", False) is False and visible.get("required_for_pr") is None
            and visible.get("detailsUrl") == f"https://www.cubic.dev/pr/{slug}/pull/{number}"
            and started is not None and completed is not None and started <= completed
            and _completed_notice(row, visible, "neutral"))


def _separate_cubic(pr, policy, runs, head):
    name = "cubic · AI code reviewer"
    rollup = pr.get("statusCheckRollup")
    if not isinstance(rollup, list) or not all(isinstance(r, dict) for r in rollup):
        return runs, pr
    if any(r["context"].casefold() == name.casefold() for r in policy["required_checks"]):
        return runs, pr
    rows = [r for r in runs if r.get("name") == name]
    visible = [r for r in rollup if r.get("name") == name]
    if len(rows) != 1 or len(visible) != 1 or not _same_cubic_notice(rows[0], visible[0], pr, policy, head):
        return runs, pr
    return [r for r in runs if r is not rows[0]], {**pr, "statusCheckRollup": [r for r in rollup if r is not visible[0]]}


def _evaluate_current_check_attempts(
    pr: dict[str, Any], policy: dict[str, Any], evidence: list[dict[str, Any]],
    head_sha: str, root: Path | None,
) -> dict[str, Any]:
    remaining, visible = _separate_cubic(pr, policy, evidence, head_sha)
    result = _evaluate_remaining(visible, policy, remaining, head_sha, root)
    if remaining is not evidence:
        result["details"]["optional_notices"] = ["Cubic skipped after branch rewrite. No review credit."]
    return result


def _evaluate_remaining(pr, policy, evidence, head_sha, root):
    attempts = api._current_check_attempts(evidence, head_sha, pr.get("number"), pr.get("baseRefOid"))
    if root is not None and api._documentation_only(root, pr, head_sha):
        attempts, pr = api._optional_coderabbit_rollup(pr, attempts, policy, head_sha)
    inventory = api.observed_checks_lane({"statusCheckRollup": attempts}, head_sha, attempt_order=True)
    required = api._required_attempts_outcome(attempts, policy["required_checks"], head_sha, pr.get("number"))
    return api._combine_check_outcomes(api.observed_checks_lane(pr, head_sha), inventory, required, policy)


def checks_lane(pr: dict[str, Any], head_sha: str, *, root: Path | None = None) -> dict[str, Any]:
    """Require the provider's complete policy and retain every observed check gate."""
    policy, error = api._validated_required_check_policy(pr)
    if pr.get("requiredCheckPolicyError") or error or policy is None:
        return api._blocked_check_collection(pr, head_sha, error)
    evidence = pr.get("requiredCheckEvidence")
    if not isinstance(evidence, list) or any(not isinstance(item, dict) for item in evidence):
        return api.lane("blocked", "authenticated required-check execution inventory is unavailable",
                    head_sha=head_sha, policy_digest=policy["digest"])
    return api._checks_from_execution_inventory(pr, policy, evidence, head_sha, root)


def _osv_binding(policy: dict, number: int, head: str) -> str:
    data = [policy["repository"].lower(), number, policy["base_branch"], policy["base_sha"], head]
    return hashlib.sha256(json.dumps(data, separators=(",", ":")).encode()).hexdigest()


def _osv_current(run: dict, expected: str) -> bool:
    value = run.get("external_id")
    match = isinstance(value, str) and re.fullmatch(r"osv1:([a-f0-9]{64}):([0-9]{10})", value)
    now = datetime.now(timezone.utc).timestamp()
    return bool(match and match[1] == expected and now < int(match[2]) <= now + 86400
                and run.get("status") == "completed" and run.get("conclusion") == "success")


def _layer_binding(row: dict) -> str | None:
    value = row.get("external_id")
    if isinstance(value, str) and re.fullmatch(r"osv1:[a-f0-9]{64}:[0-9]{10}", value):
        return value.split(":")[1]
    return None


def _latest_layer(runs: list[dict], policy: dict, number: int, head: str) -> dict | None:
    expected = _osv_binding(policy, number, head)
    required = [r for r in policy["required_checks"] if r["context"] == "governance/osv"]
    ids = [row.get("id") for row in runs]
    if any(type(i) is not int or i <= 0 for i in ids) or len(set(ids)) != len(ids):
        return None
    matching = []
    for row in runs:
        binding = _layer_binding(row)
        if binding is None:
            return None
        if binding == expected and all(api._check_matches_requirement(row, r, head, number) for r in required):
            matching.append(row)
    return max(matching, key=lambda row: row["id"], default=None)


def _verified_layer(policy: dict, evidence: list[dict], number: int, head: str) -> dict | None:
    checks = [r for r in policy["required_checks"] if r["context"] == "governance/ci"]
    if len(checks) != 1 or type(number) is not int or number <= 0:
        return None
    app = checks[0].get("app_id")
    runs = [row for row in evidence if row.get("name") == "governance/osv"]
    if type(app) is not int or app <= 0 or any(
        row.get("__typename") != "CheckRun" or row.get("head_sha") != head
        or not isinstance(row.get("app"), dict) or row["app"].get("id") != app for row in runs
    ):
        return None
    expected = _osv_binding(policy, number, head)
    latest = _latest_layer(runs, policy, number, head)
    return latest if latest and _osv_current(latest, expected) else None


def _scope_layers(pr: dict, policy: dict, evidence: list[dict], head: str) -> tuple[dict, list[dict]]:
    runs = [row for row in evidence if row.get("name") == "governance/osv"]
    rollup = pr.get("statusCheckRollup")
    if not runs or not isinstance(rollup, list) or not all(isinstance(row, dict) for row in rollup):
        return pr, evidence
    expected = _osv_binding(policy, pr.get("number"), head)
    other = [row for row in runs if _layer_binding(row) not in (None, expected)]
    keys = {api._rollup_attempt_identity(row) for row in other}
    joined = {key for key in keys if api._uniquely_joined_attempt(key, runs, rollup)}
    scoped = [row for row in rollup if api._rollup_attempt_identity(row) not in joined]
    return {**pr, "statusCheckRollup": scoped}, [row for row in evidence if row not in other]


def _needs_layer(policy: dict, evidence: list[dict]) -> bool:
    return (policy["base_branch"] != policy.get("default_branch")
            or any(r["context"] == "governance/osv" for r in policy["required_checks"])
            or any(r.get("name") == "governance/osv" for r in evidence))


def _checks_from_execution_inventory(
    pr: dict, policy: dict, evidence: list[dict], head_sha: str, root: Path | None,
) -> dict[str, Any]:
    missing = api._missing_check_requirements(policy, evidence, head_sha, pr.get("number"))
    if missing:
        return api._absent_required_checks(missing, evidence, head_sha, policy["digest"])
    if not evidence or any(item.get("head_sha") != head_sha for item in evidence):
        return api.lane("blocked", "authenticated execution inventory lacks current-head evidence",
                    head_sha=head_sha, policy_digest=policy["digest"])
    return _evaluate_layers(pr, policy, evidence, head_sha, root)


def _evaluate_layers(pr: dict, policy: dict, evidence: list[dict], head_sha: str, root: Path | None) -> dict:
    pr, evidence = _scope_layers(pr, policy, evidence, head_sha)
    if _needs_layer(policy, evidence):
        latest = _verified_layer(policy, evidence, pr.get("number"), head_sha)
        if latest is None:
            return api.lane("blocked", "Refresh trusted OSV evidence for the current PR head and parent",
                            head_sha=head_sha, policy_digest=policy["digest"])
        evidence = [row for row in evidence if row.get("name") != "governance/osv" or row is latest]
    return api._evaluate_current_check_attempts(pr, policy, evidence, head_sha, root)


def _reconciliation_rate_limit_view(pr: dict[str, Any], head_sha: str) -> dict[str, Any]:
    """Treat one authenticated quota result as pending for thread actions only."""
    evidence = pr.get("requiredCheckEvidence")
    rollup = pr.get("statusCheckRollup")
    if (pr.get("headRefOid") != head_sha or not isinstance(evidence, list)
            or not isinstance(rollup, list) or any(not isinstance(item, dict) for item in evidence + rollup)):
        return pr
    matches = api._reconciliation_rate_limit_matches(pr, head_sha, evidence, rollup)
    if matches is None:
        return pr
    return api._with_rate_limit_pending(pr, evidence, rollup, *matches)


def _with_rate_limit_pending(
    pr: dict[str, Any], evidence: list[dict[str, Any]], rollup: list[dict[str, Any]],
    limit: dict[str, Any], observed: dict[str, Any],
) -> dict[str, Any]:
    return {
        **pr,
        "requiredCheckEvidence": api._queued_rate_limit(evidence, limit, "queued"),
        "statusCheckRollup": api._queued_rate_limit(rollup, observed, "QUEUED"),
    }


def _rate_limit_signature(item: dict[str, Any]) -> tuple[Any, ...]:
    return item.get("__typename"), item.get("name"), item.get("startedAt"), item.get("completedAt")


def _is_current_coderabbit_rate_limit(item: dict[str, Any], pr: dict[str, Any], head_sha: str) -> bool:
    started = api._codex_event_time(item.get("startedAt"))
    completed = api._codex_event_time(item.get("completedAt"))
    return (
        api._rate_limit_signature(item)[:2] == ("CheckRun", "CodeRabbit")
        and item.get("app") == api.CODERABBIT_CHECK_APP and item.get("head_sha") == head_sha
        and api._positive_check_id(item.get("coderabbitSuite"))
        and item.get("coderabbitPullRequest") == pr.get("number")
        and item.get("coderabbitBase") == pr.get("baseRefOid")
        and item.get("coderabbitTitle") == "Review rate limited"
        and api._check_lifecycle(item) == "neutral"
        # Allow GitHub's one-second quota inversion only with the exact timestamp join below.
        and started is not None and completed is not None
        and (started <= completed or started - completed == timedelta(seconds=1))
    )


def _reconciliation_rate_limit_matches(
    pr: dict[str, Any], head_sha: str, evidence: list[dict[str, Any]], rollup: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    limits = [item for item in evidence if api._is_current_coderabbit_rate_limit(item, pr, head_sha)]
    if len(limits) != 1:
        return None
    limit = limits[0]
    # The PR rollup lacks check IDs, so accept only an unambiguous timestamp join.
    key = api._rate_limit_signature(limit)
    matching = [item for item in rollup if api._rate_limit_signature(item) == key]
    if (sum(api._rate_limit_signature(item) == key for item in evidence) != 1
            or len(matching) != 1 or api._check_lifecycle(matching[0]) != "neutral"):
        return None
    return limit, matching[0]


def _queued_rate_limit(
    items: list[dict[str, Any]], selected: dict[str, Any], status: str,
) -> list[dict[str, Any]]:
    return [{**item, "status": status, "conclusion": None} if item is selected else item for item in items]


def _inspection_check_outcome(pr: dict[str, Any], head_sha: str, checks: dict[str, Any]) -> dict[str, Any]:
    if pr.get("headRefOid") != head_sha or not re.fullmatch(r"[0-9a-f]{40}", head_sha):
        return api.lane("blocked", "review inspection requires the current hosted head", head_sha=head_sha)
    return api.lane("pass", "inspection only; CI outcome is observed, not accepted",
                head_sha=head_sha, ci_status=checks["status"],
                ci_evidence=checks["evidence"], ci_details=checks.get("details", {}),
                acceptance_claims_proven=False)


def _reconciliation_rollup_is_known(snapshot: dict[str, Any], head_sha: str) -> bool:
    rollup = snapshot.get("statusCheckRollup")
    return (isinstance(rollup, list) and bool(rollup)
            and all(isinstance(item, dict) for item in rollup)
            and not api.observed_checks_lane(snapshot, head_sha).get("details", {}).get("unknown_checks"))


def _known_reconciliation_checks(result: dict[str, Any]) -> bool:
    details = result.get("details", {})
    if details.get("missing") != [] or details.get("unknown_required") is not False:
        return False
    if result["status"] == "fail":
        return bool(details.get("failures"))
    return (result["status"] == "blocked" and bool(details.get("pending"))
            and details.get("failures") == [])


def _paused_rabbit(row, visible, pr, policy, head):
    slug, number = policy["repository"], pr.get("number")
    started = api._codex_event_time(row.get("startedAt"))
    completed = api._codex_event_time(row.get("completedAt"))
    return (api._positive_check_id(number) and pr.get("url") == f"https://github.com/{slug}/pull/{number}"
            and row.get("coderabbitPausedBase") == pr.get("baseRefOid") == policy["base_sha"]
            and row.get("coderabbitTitle") == "Review paused" and api._optional_coderabbit_attempt(row, pr, head)
            and visible.get("isRequired", False) is False and visible.get("required_for_pr") is None
            and visible.get("detailsUrl") == f"https://app.coderabbit.ai/change-stack/{slug}/pull/{number}"
            and started is not None and completed is not None and started <= completed
            and _completed_notice(row, visible, "skipped"))


def _single_notice(items, name):
    matches = [item for item in items if isinstance(item, dict)
               and any(str(item.get(k)).casefold() == name.casefold() for k in ("name", "context"))]
    return matches[0] if len(matches) == 1 and matches[0].get("name") == name else None


def _optional_notice_view(pr, policy, head, name):
    evidence, rollup = pr.get("requiredCheckEvidence"), pr.get("statusCheckRollup")
    if not isinstance(evidence, list) or not isinstance(rollup, list):
        return pr
    row, visible = _single_notice(evidence, name), _single_notice(rollup, name)
    if not row or not visible or any(r["context"].casefold() == name.casefold() for r in policy["required_checks"]):
        return pr
    if row.get("workflowRunId") is not None:
        return pr
    if name == "CodeRabbit":
        matched = _paused_rabbit(row, visible, pr, policy, head)
    else:
        matched = _same_cubic_notice(row, visible, pr, policy, head, "cubicQuotaBase")
    return api._with_rate_limit_pending(pr, evidence, rollup, row, visible) if matched else pr


def _reconciliation_notices(pr, head):
    policy, error = api._validated_required_check_policy(pr)
    if error or policy is None or pr.get("requiredCheckPolicyError"):
        return pr, []
    notices = []
    for name, reason in (("CodeRabbit", "Review paused"), ("cubic · AI code reviewer", "AI review line limit reached")):
        view = _optional_notice_view(pr, policy, head, name)
        if view is not pr:
            notices.append(f"{name}: {reason}")
            pr = view
    return pr, notices


def _reconciliation_check_outcome(
    pr: dict[str, Any], head_sha: str, checks: dict[str, Any], root: Path | None,
) -> dict[str, Any]:
    limited = api._reconciliation_rate_limit_view(pr, head_sha)
    snapshot, notices = _reconciliation_notices(limited, head_sha)
    eligible = checks if snapshot is pr else api.checks_lane(snapshot, head_sha, root=root)
    known_states = api._reconciliation_rollup_is_known(snapshot, head_sha)
    if not _known_reconciliation_checks(eligible) or not known_states:
        return checks
    details = eligible["details"]
    return api.lane("pass", "thread reconciliation only; CI has not passed",
                head_sha=head_sha, ci_status=checks["status"],
                ci_evidence=checks["evidence"], pending=details["pending"], failures=details["failures"],
                policy_digest=details.get("policy_digest"), missing=[],
                optional_notices=notices, coderabbit_rate_limited=limited is not pr, acceptance_claims_proven=False)


def phase_checks_lane(
    pr: dict[str, Any], head_sha: str, phase: str, *, root: Path | None = None,
) -> dict[str, Any]:
    """Only an update can use CI success as merge evidence."""
    checks = api.checks_lane(pr, head_sha, root=root)
    if phase == "review_inspection":
        return api._inspection_check_outcome(pr, head_sha, checks)
    if phase == "review_reconciliation" and pr.get("headRefOid") != head_sha:
        return api.lane("blocked", "reconciliation requires the current hosted head")
    if phase == "review_reconciliation" and checks["status"] in {"blocked", "fail"}:
        return api._reconciliation_check_outcome(pr, head_sha, checks, root)
    return checks
