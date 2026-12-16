"""PR readiness workflows."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]


_WORKFLOW_CHECK_QUERY = (
    'query($ids:[ID!]!,$pr:Int!){nodes(ids:$ids){__typename ... on CheckRun{'
    'id databaseId name status conclusion startedAt completedAt '
    'isRequired(pullRequestNumber:$pr) '
    'checkSuite{databaseId app{databaseId slug} commit{oid} repository{nameWithOwner} '
    'matchingPullRequests(first:2){totalCount nodes{number headRefOid baseRefOid baseRepository{nameWithOwner}}} '
    'workflowRun{id event runNumber workflow{id}}}}}}'
)


_WORKFLOW_CHECK_MALFORMED = 'required-check workflow identity inventory malformed or unstable'


def _workflow_node_matches(node: dict, record: dict, suite: dict, target: tuple[str, str]) -> bool:
    slug, head = target
    return (
        type(node.get('databaseId')) is int and node['databaseId'] == record['id']
        and type(node.get('isRequired')) is bool and node.get('name') == record['name']
        and node.get('status', '').lower() == record['status'].lower()
        and (node.get('conclusion') or '').lower() == (record.get('conclusion') or '').lower()
        and node.get('startedAt') == record.get('startedAt')
        and node.get('completedAt') == record.get('completedAt')
        and suite['commit']['oid'] == head
        and suite['repository']['nameWithOwner'].casefold() == slug.casefold()
    )


def _workflow_run_id(suite: dict) -> str | None:
    run = suite.get('workflowRun')
    if run is None:
        return None
    run_id = run['id']
    if not isinstance(run_id, str) or not run_id:
        raise ValueError('invalid workflow run identity')
    return run_id


def _join_coderabbit_suite(record: dict, suite: dict, target: tuple[str, str], number: int) -> None:
    reported = record.get('coderabbitReportedSuite')
    if reported is None:
        return
    same_app = suite.get('app') == {'databaseId': api.CODERABBIT_CHECK_APP['id'], 'slug': api.CODERABBIT_CHECK_APP['slug']}
    if (record['workflowRunId'] is not None or type(suite.get('databaseId')) is not int
            or suite['databaseId'] != reported or not same_app):
        raise ValueError('CodeRabbit check suite changed during identity join')
    slug, head = target
    expected = {'number': number, 'headRefOid': head, 'baseRefOid': record['coderabbitBase'],
                'baseRepository': {'nameWithOwner': slug}}
    if suite.get('matchingPullRequests') == {'totalCount': 1, 'nodes': [expected]}:
        record['coderabbitSuite'] = reported


def _bind_action(record, suite, target, number):
    run = suite.get("workflowRun") or {}
    workflow = (run.get("workflow") or {}).get("id")
    matches = suite.get("matchingPullRequests") or {}
    if (run.get("event") != "pull_request" or not isinstance(workflow, str) or not workflow
            or not api._positive_check_id(run.get("runNumber"))
            or suite.get("app") != {"databaseId": 15368, "slug": "github-actions"}
            or record.get("app") != {"id": 15368, "slug": "github-actions"}
            or matches.get("totalCount") != 1 or len(matches.get("nodes", [])) != 1):
        return
    pull = matches["nodes"][0]
    if (pull.get("number") == number and pull.get("headRefOid") == target[1]
            and pull.get("baseRepository") == {"nameWithOwner": target[0]}):
        record.update(actionWorkflow=workflow, actionNumber=run["runNumber"], actionPull=number,
                      actionBase=pull.get("baseRefOid"))


def _workflow_joined_record(node: dict, record: dict, hostname: str,
                             target: tuple[str, str], number: int) -> dict:
    suite = node['checkSuite']
    if not api._workflow_node_matches(node, record, suite, target):
        raise ValueError('check execution changed during identity join')
    required = node['isRequired']
    joined = {**record, 'workflowRunId': api._workflow_run_id(suite), 'isRequired': required,
              'required_for_pr': number if required else None}
    if hostname == 'github.com' and record.get('coderabbitReportedSuite') is not None:
        api._join_coderabbit_suite(joined, suite, target, number)
    if hostname == 'github.com' and joined['workflowRunId']:
        _bind_action(joined, suite, target, number)
    return joined


def _workflow_nodes(payload: object, selected: list[dict]) -> list:
    if not isinstance(payload, dict) or 'errors' in payload:
        raise ValueError('GraphQL errors or malformed response')
    nodes = payload['data']['nodes']
    if not isinstance(nodes, list) or len(nodes) != len(selected):
        raise ValueError('incomplete check-node inventory')
    return nodes


def _workflow_identity(node: object, expected: dict, joined: dict) -> str:
    if not isinstance(node, dict) or node.get('__typename') != 'CheckRun':
        raise ValueError('missing or invalid check node')
    identity = node.get('id')
    if not isinstance(identity, str) or identity not in expected or identity in joined:
        raise ValueError('unexpected or duplicate check node')
    return identity


def _join_workflow_page(root: Path, hostname: str, selected: list[dict], joined: dict,
                        target: tuple[str, str], number: int) -> str | None:
    command = api._check_graphql_command(hostname, number, selected, _WORKFLOW_CHECK_QUERY)
    result = api.run_command(command, root, check=False)
    if result.returncode:
        return 'required-check workflow identity inventory unavailable'
    expected = {record['node_id']: record for record in selected}
    try:
        for node in api._workflow_nodes(json.loads(result.stdout), selected):
            identity = api._workflow_identity(node, expected, joined)
            joined[identity] = api._workflow_joined_record(node, expected[identity], hostname, target, number)
    except (KeyError, TypeError, AttributeError, ValueError, json.JSONDecodeError):
        return _WORKFLOW_CHECK_MALFORMED
    return None


def _chronological_check_records(records: list[dict], joined: dict) -> list[dict]:
    # Increasing IDs keep same-second status attempts in chronological order.
    resolved = [joined[item['node_id']] if item.get('__typename') == 'CheckRun' else item for item in records]
    return sorted(resolved, key=lambda item: item['id'])


def _enrich_check_workflows(root: Path, slug: str, head_sha: str, hostname: str,
                            records: list[dict[str, Any]], *, pr_number: int) -> tuple[list[dict], str | None]:
    """Join immutable CheckRun identity before considering workflow-aware reruns."""
    if type(pr_number) is not int or pr_number <= 0:
        return [], _WORKFLOW_CHECK_MALFORMED
    checks = [item for item in records if item.get('__typename') == 'CheckRun']
    if len({item['node_id'] for item in checks}) != len(checks):
        return [], 'current-head check inventory has duplicate node identities'
    joined = {}
    for start in range(0, len(checks), 100):
        selected = checks[start:start + 100]
        error = api._join_workflow_page(root, hostname, selected, joined, (slug, head_sha), pr_number)
        if error:
            return [], error
    return api._chronological_check_records(records, joined), None


def required_checks_snapshot(
    root: Path, slug: str, base_branch: Any, base_sha: Any, head_sha: Any,
    hostname: str, *, pr_number: int,
) -> tuple[dict[str, Any], list[dict[str, Any]], str | None]:
    policy, error = api._required_check_policy(root, slug, base_branch, base_sha, hostname)
    if error:
        return {}, [], error
    checks, error = api._current_check_inventory(root, slug, head_sha, hostname, pr_number=pr_number)
    if error:
        return {}, [], error
    final_policy, error = api._required_check_policy(root, slug, base_branch, base_sha, hostname)
    if error or final_policy.get("digest") != policy.get("digest"):
        return {}, [], error or "required-check policy changed during evidence collection"
    return policy, checks, None


def _check_timestamp(item: dict[str, Any]) -> str:
    for key in ("completedAt", "completed_at", "startedAt", "started_at", "createdAt", "created_at"):
        candidate = item.get(key)
        if isinstance(candidate, str) and candidate:
            return candidate
    return ""


def _check_lifecycle(item: dict[str, Any]) -> str:
    if item.get("__typename") == "CheckRun":
        return api._check_run_lifecycle(item)
    for key in ("state", "conclusion", "status"):
        candidate = item.get(key)
        if isinstance(candidate, str) and candidate:
            return candidate.lower()
    return ""


def _check_run_lifecycle(item: dict[str, Any]) -> str:
    status = item.get("status")
    if not isinstance(status, str) or not status:
        return ""
    normalized_status = status.lower()
    if normalized_status != "completed":
        return normalized_status
    conclusion = item.get("conclusion")
    return conclusion.lower() if isinstance(conclusion, str) and conclusion else normalized_status


def _check_run_identity(
    item: dict[str, Any], index: int, name: str, workflow: str, app: str, *, attempt_order: bool,
) -> tuple[str, ...]:
    if attempt_order:
        run_id = item.get("workflowRunId")
        if isinstance(run_id, str) and run_id and app:
            return ("check", name, run_id, app)
    elif workflow or app:
        return ("check", name, workflow, app)
    return ("check-unidentified", name, str(index))


def _check_app_identity(item: dict[str, Any]) -> str:
    app = item.get("app")
    if isinstance(app, dict):
        for key in ("id", "slug", "name"):
            value = app.get(key)
            if value not in (None, ""):
                return str(value)
    if app not in (None, ""):
        return str(app)
    return ""


def _check_identity(item: dict[str, Any], index: int, *, attempt_order: bool) -> tuple[str, ...]:
    # Keep status App identity and workflow run identity for authenticated attempts.
    typename = str(item.get("__typename") or "")
    context = str(item.get("context") or "")
    name = str(item.get("name") or context or item.get("workflowName") or "unnamed check")
    if typename == "StatusContext" or context:
        app = api._check_app_identity(item) if attempt_order else ""
        eligible_pr = str(item.get("required_for_pr") or "") if app else ""
        return ("status", context or name, app, eligible_pr)
    workflow = str(item.get("workflowName") or "")
    app = api._check_app_identity(item)
    if typename == "CheckRun":
        return api._check_run_identity(item, index, name, workflow, app, attempt_order=attempt_order)
    return (typename, name, workflow, app) if typename else ("legacy", name)


def _group_observed_checks(
    checks: list[dict[str, Any]], *, attempt_order: bool,
) -> dict[tuple[str, ...], list[tuple[int, dict[str, Any]]]]:
    grouped: dict[tuple[str, ...], list[tuple[int, dict[str, Any]]]] = {}
    for index, item in enumerate(checks):
        identity = api._check_identity(item, index, attempt_order=attempt_order)
        if attempt_order and item.get('__typename') == 'CheckRun':
            # An optional run cannot replace a required attempt, or vice versa.
            identity += ('required' if item.get('isRequired') is True else 'optional',)
        grouped.setdefault(identity, []).append((index, item))
    return grouped


def _attempt_timestamp(item: dict[str, Any], *, attempt_order: bool) -> str:
    if attempt_order and item.get("__typename") == "CheckRun":
        started = item.get("startedAt")
        if isinstance(started, str) and started:
            return started
    return api._check_timestamp(item)


def _observed_check_rank(
    index: int, item: dict[str, Any], *, attempt_order: bool, later_success: bool,
) -> tuple[bool, bool, str, int]:
    timestamp = api._attempt_timestamp(item, attempt_order=attempt_order)
    lifecycle = api._check_lifecycle(item)
    # Until there is evidence of a later success, a stale completion
    # must not hide an unresolved attempt with no timestamp.
    failed = not timestamp and lifecycle in api.FAILED_CHECKS and not later_success
    pending = not timestamp and lifecycle not in api.SUCCESS_CHECKS | api.FAILED_CHECKS
    return failed, pending, timestamp, index


def _latest_observed_check(
    entries: list[tuple[int, dict[str, Any]]], *, attempt_order: bool,
) -> dict[str, Any]:
    latest_rank = None
    latest = entries[-1][1]
    later_success = False
    for index, item in reversed(entries):
        rank = api._observed_check_rank(index, item, attempt_order=attempt_order, later_success=later_success)
        if latest_rank is None or rank > latest_rank:
            latest_rank, latest = rank, item
        later_success = later_success or (
            api._check_lifecycle(item) in api.SUCCESS_CHECKS and bool(api._check_timestamp(item))
        )
    return latest


def _observed_check_outcomes(current_checks: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    failures: list[str] = []
    pending: list[str] = []
    for item in current_checks:
        name = str(item.get("name") or item.get("context") or item.get("workflowName") or "unnamed check")
        state = api._check_lifecycle(item)
        if state in api.FAILED_CHECKS:
            failures.append(name)
        elif state not in api.SUCCESS_CHECKS:
            pending.append(name)
    return failures, pending


def _observed_checks_result(current_checks: list[dict[str, Any]], head_sha: str) -> dict[str, Any]:
    unknown = [str(item.get('name') or item.get('context') or 'unnamed check')
               for item in current_checks
               if api._check_lifecycle(item) not in api.SUCCESS_CHECKS | api.PENDING_CHECKS | api.FAILED_CHECKS]
    failures, pending = api._observed_check_outcomes(current_checks)
    if failures:
        return api.lane("fail", f"required checks failed: {', '.join(failures)}", head_sha=head_sha, failures=failures, pending=pending, unknown_checks=unknown)
    if pending:
        return api.lane("blocked", f"required checks are not complete: {', '.join(pending)}", head_sha=head_sha, failures=[], pending=pending, unknown_checks=unknown)
    return api.lane("pass", f"{len(current_checks)} current check contexts passed for current PR head", head_sha=head_sha, checks=current_checks)


def observed_checks_lane(pr: dict[str, Any], head_sha: str, *, attempt_order: bool = False) -> dict[str, Any]:
    checks = pr.get("statusCheckRollup")
    if not isinstance(checks, list) or not checks:
        return api.lane("blocked", "hosted PR reported no required check rollup for the current head", head_sha=head_sha, checks=[])
    if any(not isinstance(item, dict) for item in checks):
        return api.lane("blocked", "hosted PR reported malformed check evidence", head_sha=head_sha, checks=[])
    grouped = api._group_observed_checks(checks, attempt_order=attempt_order)
    current = [api._latest_observed_check(entries, attempt_order=attempt_order) for entries in grouped.values()]
    return api._observed_checks_result(current, head_sha)
