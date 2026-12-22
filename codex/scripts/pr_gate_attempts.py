"""PR readiness attempts."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]


def _required_policy_shape_matches(policy: dict[str, Any], pr: dict[str, Any]) -> bool:
    digest = policy.get("digest")
    return (
        policy.get("schema_version") == api.REQUIRED_CHECK_POLICY_SCHEMA
        and policy.get("base_branch") == pr.get("baseRefName")
        and policy.get("base_sha") == pr.get("baseRefOid")
        and isinstance(policy.get("repository"), str)
        and isinstance(policy.get("sources"), list)
        and bool(policy["sources"])
        and isinstance(policy.get("required_checks"), list)
        and isinstance(digest, str)
        and api.SCOPE_DIGEST_RE.fullmatch(digest) is not None
    )


def _required_identities_are_canonical(records: list[Any]) -> bool:
    return all(
        isinstance(item, dict)
        and set(item) == {"context", "app_id"}
        and api._required_check_record(item.get("context"), item.get("app_id")) == item
        for item in records
    )


def _required_policy_digest(policy: dict[str, Any]) -> str:
    fields = {key: value for key, value in policy.items() if key != "digest"}
    return hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _validated_required_check_policy(pr: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    policy = pr.get("requiredCheckPolicy")
    if not isinstance(policy, dict):
        return None, "authenticated required-check policy inventory is unavailable"
    if not api._required_policy_shape_matches(policy, pr):
        return None, "authenticated required-check policy inventory is malformed"
    try:
        if not api._required_identities_are_canonical(policy["required_checks"]):
            return None, "authenticated required-check identities are malformed"
        expected = api._required_policy_digest(policy)
    except (TypeError, ValueError):
        return None, "authenticated required-check policy inventory is malformed"
    if expected != policy["digest"]:
        return None, "authenticated required-check policy digest is invalid"
    return policy, None


def _check_required_for_pr(item: dict[str, Any], pr_number: Any) -> bool:
    return (
        item.get("isRequired") is True
        and type(pr_number) is int
        and type(item.get("required_for_pr")) is int
        and item["required_for_pr"] == pr_number
    )


def _supports_required_check_attribution(item: dict[str, Any], required_app: Any) -> bool:
    kind, app = item.get("__typename"), item.get("app")
    return kind == "CheckRun" or (
        kind == "StatusContext" and required_app == api.CIRCLECI_STATUS_APP_ID
        and isinstance(app, dict) and app.get("slug") == "circleci-app"
    )


def _check_matches_requirement(
    item: dict[str, Any], requirement: dict[str, Any], head_sha: str, pr_number: Any = None,
) -> bool:
    context = item.get("context") or item.get("name")
    if item.get("head_sha") != head_sha or context != requirement["context"]:
        return False
    required_app = requirement["app_id"]
    attributed = api._supports_required_check_attribution(item, required_app)
    app = item.get("app")
    if attributed and not api._check_required_for_pr(item, pr_number):
        return False
    if required_app is None:
        return True
    return attributed and isinstance(app, dict) and type(app.get("id")) is int and app["id"] == required_app


CheckAttempt = tuple[int, datetime, datetime]


def _coderabbit_check_for_head(item: dict[str, Any], head_sha: str) -> bool:
    return (
        item.get("__typename") == "CheckRun" and item.get("name") == "CodeRabbit"
        and item.get("app") == api.CODERABBIT_CHECK_APP and item.get("head_sha") == head_sha
        and item.get("workflowRunId") is None
    )


def _positive_check_id(value: Any) -> bool:
    return type(value) is int and value > 0


def _coderabbit_attempt_is_bound(
    item: dict[str, Any], head_sha: str, pr_number: int, base_sha: str,
) -> bool:
    attempt = item.get("coderabbitAttempt")
    return (
        api._coderabbit_check_for_head(item, head_sha)
        and api._positive_check_id(item.get("coderabbitSuite"))
        and api._positive_check_id(item.get("id"))
        and isinstance(attempt, str) and api.CODERABBIT_CHECK_ATTEMPT.fullmatch(attempt) is not None
        and type(item.get("coderabbitPullRequest")) is int
        and item["coderabbitPullRequest"] == pr_number and item.get("coderabbitBase") == base_sha
        and api._has_bound_required_status(item, pr_number)
    )


def _has_bound_required_status(item: dict[str, Any], pr_number: int) -> bool:
    required = item.get("isRequired")
    if required is True:
        return api._check_required_for_pr(item, pr_number)
    return required is False and item.get("required_for_pr") is None


def _coderabbit_attempt_groups(
    evidence: list[dict[str, Any]], head_sha: str, pr_number: int, base_sha: str,
) -> dict[tuple[int, bool], list[api.CheckAttempt]]:
    groups: dict[tuple[int, bool], list[api.CheckAttempt]] = {}
    for index, item in enumerate(evidence):
        if not api._coderabbit_attempt_is_bound(item, head_sha, pr_number, base_sha):
            continue
        started = api._codex_event_time(item.get("startedAt"))
        completed = api._codex_event_time(item.get("completedAt"))
        if started is not None and completed is not None and started <= completed:
            key = item["coderabbitSuite"], item["isRequired"]
            groups.setdefault(key, []).append((index, started, completed))
    return groups


def _retired_coderabbit_attempts(
    evidence: list[dict[str, Any]], attempts: list[api.CheckAttempt],
) -> set[int]:
    if any(len({evidence[i][field] for i, _, _ in attempts}) != len(attempts)
           for field in ("id", "coderabbitAttempt")):
        return set()
    successes = [(started, evidence[i]["id"]) for i, started, _ in attempts
                 if api._check_lifecycle(evidence[i]) == "success" and evidence[i].get("coderabbitTitle") == "Finished"]
    return {i for i, _, completed in attempts if api._superseded_attempt(evidence[i], completed, successes)}


def _superseded_attempt(
    item: dict[str, Any], completed: api.datetime, successes: list[tuple[api.datetime, int]],
) -> bool:
    unavailable_titles = api.CODERABBIT_UNAVAILABLE_ATTEMPTS.get(api._check_lifecycle(item), ())
    # A base sync can produce a no-files skip before a full review. Only
    # retire it in this already-bound optional group, never as a pass itself.
    empty_diff = (
        item.get("isRequired") is False
        and api._check_lifecycle(item) == "skipped"
        and item.get("coderabbitTitle") == "No files to review"
    )
    return (empty_diff or item.get("coderabbitTitle") in unavailable_titles) and any(
        completed < started and item["id"] < check_id for started, check_id in successes
    )


def _ordered_runs(group):
    runs = {}
    for _, job in group:
        number, identity = job["actionNumber"], job["workflowRunId"]
        if runs.setdefault(number, identity) != identity:
            return False
    return (1 < len(runs) == len(set(runs.values()))
            and len({job["id"] for _, job in group}) == len(group))


def _latest_success(group):
    # Run numbers order distinct PR events. Never infer order from API pagination.
    if not _ordered_runs(group):
        return None
    newest = max(job["actionNumber"] for _, job in group)
    current = [job for _, job in group if job["actionNumber"] == newest]
    latest = max(current, key=lambda job: job["id"])
    if api._check_lifecycle(latest) != "success":
        return None
    start = api._codex_event_time(latest.get("startedAt"))
    if start and all(job is latest or _finished_before(job, start) for job in current):
        return latest
    return None


def _finished_before(job, start):
    began = api._codex_event_time(job.get("startedAt"))
    finished = api._codex_event_time(job.get("completedAt"))
    return (api._check_lifecycle(job) in {"success", "failure"} and began is not None
            and finished is not None and began <= finished < start)


def _retired_jobs(group):
    latest = _latest_success(group)
    if not latest:
        return set()
    start = api._codex_event_time(latest.get("startedAt"))
    end = api._codex_event_time(latest.get("completedAt"))
    if not start or not end or end < start:
        return set()
    return {i for i, job in group if api._check_lifecycle(job) == "failure"
            and _finished_before(job, start) and job["id"] < latest["id"]}


def _retired_actions(evidence, head, number, base):
    groups = {}
    for index, job in enumerate(evidence):
        if (job.get("actionWorkflow") and job.get("actionPull") == number
                and job.get("actionBase") == base and job.get("head_sha") == head
                and api._has_bound_required_status(job, number)):
            key = job["actionWorkflow"], job["name"], job["isRequired"]
            groups.setdefault(key, []).append((index, job))
    return {i for group in groups.values() for i in _retired_jobs(group)}


def _current_check_attempts(
    evidence: list[dict[str, Any]], head_sha: str, pr_number: Any, base_sha: Any,
) -> list[dict[str, Any]]:
    """Retire verified earlier PR workflow failures and provider availability outcomes."""
    if not api._positive_check_id(pr_number) or not isinstance(base_sha, str) or not api.SHA_RE.fullmatch(base_sha):
        return evidence
    groups = api._coderabbit_attempt_groups(evidence, head_sha, pr_number, base_sha)
    retired = {i for attempts in groups.values() for i in api._retired_coderabbit_attempts(evidence, attempts)}
    retired.update(_retired_actions(evidence, head_sha, pr_number, base_sha))
    return [item for index, item in enumerate(evidence) if index not in retired]


def _rollup_attempt_identity(item: dict[str, Any]) -> tuple[Any, ...]:
    state = api._check_lifecycle(item)
    completed = item.get("completedAt")
    if state in api.PENDING_CHECKS and completed == "0001-01-01T00:00:00Z":
        completed = None
    return item.get("__typename"), item.get("name"), item.get("startedAt"), completed, state


def _optional_coderabbit_attempt(
    item: dict[str, Any], pr: dict[str, Any], head_sha: str,
) -> bool:
    return (
        api._coderabbit_check_for_head(item, head_sha)
        and item.get("isRequired") is False and item.get("required_for_pr") is None
        and item.get("coderabbitPullRequest") == pr.get("number")
        and item.get("coderabbitBase") == pr.get("baseRefOid")
        and api._positive_check_id(item.get("coderabbitSuite"))
        and api.CODERABBIT_CHECK_ATTEMPT.fullmatch(str(item.get("coderabbitAttempt", ""))) is not None
        and api._codex_event_time(item.get("startedAt")) is not None
        and api._coderabbit_attempt_is_unavailable(item)
    )


def _coderabbit_attempt_is_unavailable(item: dict[str, Any]) -> bool:
    state = api._check_lifecycle(item)
    return state in api.PENDING_CHECKS or item.get("coderabbitTitle") in api.CODERABBIT_UNAVAILABLE_ATTEMPTS.get(state, ())


def _uniquely_joined_attempt(
    identity: tuple[Any, ...], runs: list[dict[str, Any]], rollup: list[dict[str, Any]],
) -> bool:
    return all(sum(api._rollup_attempt_identity(item) == identity for item in inventory) == 1
               for inventory in (runs, rollup))


def _optional_coderabbit_rollup(
    pr: dict[str, Any], runs: list[dict[str, Any]], policy: dict[str, Any], head_sha: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Separate optional review availability after matching both hosted inventories."""
    rollup = pr.get("statusCheckRollup")
    if not isinstance(rollup, list) or not all(isinstance(item, dict) for item in rollup):
        return runs, pr
    if any(requirement["context"] == "CodeRabbit" for requirement in policy["required_checks"]):
        return runs, pr
    keys = (api._rollup_attempt_identity(item) for item in runs if api._optional_coderabbit_attempt(item, pr, head_sha))
    optional = {key for key in keys if api._uniquely_joined_attempt(key, runs, rollup)}
    return ([item for item in runs if api._rollup_attempt_identity(item) not in optional],
            {**pr, "statusCheckRollup": [item for item in rollup if api._rollup_attempt_identity(item) not in optional]})
