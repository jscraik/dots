"""PR readiness inventory."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]


CIRCLECI_STATUS_APP_ID = 302869


CIRCLECI_STATUS_BOT_ID = 127350680


CIRCLECI_STATUS_BOT_NODE = "BOT_kgDOB5c3mA"


def _circleci_status_node(status: dict[str, Any], hostname: str) -> str | None:
    """Recognize the GitHub.com App's commit-status publisher."""
    creator = status.get("creator")
    node = status.get("node_id")
    if (hostname == "github.com" and isinstance(node, str) and 0 < len(node) <= 256
            and isinstance(creator, dict)
            and creator.get("type") == "Bot"
            and type(creator.get("id")) is int
            and creator["id"] == CIRCLECI_STATUS_BOT_ID
            and creator.get("node_id") == CIRCLECI_STATUS_BOT_NODE
            and creator.get("login") == "circleci-app[bot]"
            and creator.get("html_url") == "https://github.com/apps/circleci-app"):
        return node
    return None


_CIRCLECI_STATUS_QUERY = (
    "query($ids:[ID!]!,$pr:Int!){nodes(ids:$ids){__typename ... on StatusContext{"
    "id context state createdAt isRequired(pullRequestNumber:$pr) "
    "creator{login ... on Bot{id databaseId}} commit{oid repository{nameWithOwner}}}}}"
)


_CIRCLECI_STATUS_MALFORMED = "current-head CircleCI status identity inventory malformed or unstable"


def _check_graphql_command(hostname: str, pr_number: int, statuses: list[dict], query: str) -> list[str]:
    command = ["gh", "api", "graphql", "--hostname", hostname, "-f", "query=" + query,
               "-F", f"pr={pr_number}"]
    for status in statuses:
        command.extend(["-f", "ids[]=" + status["node_id"]])
    return command


def _circleci_node_matches(node: dict, status: dict, host_identity: tuple[str, str]) -> bool:
    slug, head = host_identity
    creator, commit, required = node["creator"], node["commit"], node["isRequired"]
    return (
        node["__typename"] == "StatusContext" and node["context"] == status["context"]
        and node["state"].lower() == status["state"].lower()
        and node["createdAt"] == status["createdAt"] and type(required) is bool
        and commit["oid"] == head and commit["repository"]["nameWithOwner"].casefold() == slug.casefold()
        and creator["login"] == "circleci-app" and creator["id"] == CIRCLECI_STATUS_BOT_NODE
        and type(creator["databaseId"]) is int and creator["databaseId"] == CIRCLECI_STATUS_BOT_ID
    )


def _apply_circleci_nodes(payload: Any, selected: list[dict], host_identity: tuple[str, str],
                          pr_number: int) -> str | None:
    if "errors" in payload:
        return _CIRCLECI_STATUS_MALFORMED
    nodes = payload["data"]["nodes"]
    if not isinstance(nodes, list) or len(nodes) != len(selected):
        return _CIRCLECI_STATUS_MALFORMED
    remaining = {status["node_id"]: status for status in selected}
    for node in nodes:
        status = remaining.pop(node["id"])
        if not api._circleci_node_matches(node, status, host_identity):
            return _CIRCLECI_STATUS_MALFORMED
        api._set_circleci_requirement(status, node["isRequired"], pr_number)
    return None


def _set_circleci_requirement(status: dict, required: bool, pr_number: int) -> None:
    status.update(app={"id": CIRCLECI_STATUS_APP_ID, "slug": "circleci-app"},
                  isRequired=required, required_for_pr=pr_number if required else None)


def _circleci_status_page(root: Path, hostname: str, selected: list[dict],
                          host_identity: tuple[str, str], pr_number: int) -> str | None:
    command = api._check_graphql_command(hostname, pr_number, selected, _CIRCLECI_STATUS_QUERY)
    result = api.run_command(command, root, check=False)
    if result.returncode:
        return "current-head CircleCI status identity inventory unavailable"
    try:
        return api._apply_circleci_nodes(json.loads(result.stdout), selected, host_identity, pr_number)
    except (AttributeError, KeyError, TypeError, ValueError):
        return _CIRCLECI_STATUS_MALFORMED


def _enrich_circleci_statuses(root: Path, slug: str, head_sha: str, hostname: str,
                             statuses: list[dict[str, Any]], *, pr_number: int) -> str | None:
    """Bind exact REST status records to the authenticated App and PR."""
    if not statuses:
        return None
    nodes = {status["node_id"] for status in statuses}
    if len(nodes) != len(statuses) or type(pr_number) is not int or pr_number <= 0:
        return _CIRCLECI_STATUS_MALFORMED
    for start in range(0, len(statuses), 100):
        selected = statuses[start:start + 100]
        if error := api._circleci_status_page(root, hostname, selected, (slug, head_sha), pr_number):
            return error
    return None


def _raw_check_evidence(root: Path, slug: str, head: str, hostname: str):
    base = f"repos/{slug}/commits/{head}"
    checks = api._provider_inventory(root, base + "/check-runs?filter=all&per_page=100", hostname, paginate=True)
    if checks.returncode:
        return None, "current-head check-run inventory unavailable"
    statuses = api._provider_inventory(root, base + "/statuses?per_page=100", hostname, paginate=True)
    if statuses.returncode:
        return None, "current-head status-context inventory unavailable"
    return (checks.stdout, statuses.stdout), None


def _check_run_pages(pages: object) -> list[dict]:
    if not isinstance(pages, list) or not pages or any(
        not isinstance(page, dict)
        or not isinstance(page.get("check_runs"), list)
        or any(not isinstance(check, dict) for check in page["check_runs"])
        for page in pages
    ):
        raise ValueError("check-run pages are malformed")
    return pages


def _check_run_has_identity(check: dict, app: dict, head: str) -> bool:
    return (
        type(check.get("id")) is int and check["id"] > 0
        and isinstance(check.get("node_id"), str) and 0 < len(check["node_id"]) <= 256
        and isinstance(check.get("name"), str) and bool(check["name"])
        and check.get("head_sha") == head and isinstance(check.get("status"), str)
        and (check.get("conclusion") is None or isinstance(check["conclusion"], str))
        and type(app.get("id")) is int and app["id"] > 0
        and (app.get("slug") is None or isinstance(app["slug"], str))
    )


def _check_run_record(check: dict, head: str) -> dict:
    app = check.get("app")
    if not isinstance(app, dict) or not api._check_run_has_identity(check, app, head):
        raise ValueError("check-run identity or lifecycle is malformed")
    return {
        "__typename": "CheckRun", "id": check["id"], "node_id": check["node_id"],
        "name": check["name"], "head_sha": head, "status": check["status"],
        "conclusion": check.get("conclusion"), "startedAt": check.get("started_at"),
        "completedAt": check.get("completed_at"), "app": {"id": app["id"], "slug": app.get("slug")},
    }


def _coderabbit_check_base(associations: object, slug: str, head: str, number: int) -> str | None:
    if not isinstance(associations, list) or len(associations) != 1:
        return None
    row = associations[0]
    if not isinstance(row, dict) or type(row.get("number")) is not int or row["number"] != number:
        return None
    if row.get("url") != f"https://api.github.com/repos/{slug}/pulls/{number}":
        return None
    if not isinstance(row.get("head"), dict) or row["head"].get("sha") != head:
        return None
    base = row.get("base")
    sha = base.get("sha") if isinstance(base, dict) else None
    return sha if isinstance(sha, str) and api.SHA_RE.fullmatch(sha) else None


def _add_coderabbit_join(record: dict, check: dict, slug: str, head: str, number: int) -> None:
    attempt, suite, output = check.get("external_id"), check.get("check_suite"), check.get("output")
    base = api._coderabbit_check_base(check.get("pull_requests"), slug, head, number)
    if not (base and isinstance(attempt, str) and api.CODERABBIT_CHECK_ATTEMPT.fullmatch(attempt)
            and isinstance(suite, dict) and type(suite.get("id")) is int and suite["id"] > 0
            and isinstance(output, dict)):
        return
    record.update(coderabbitAttempt=attempt, coderabbitReportedSuite=suite["id"],
                  coderabbitTitle=output.get("title"), coderabbitPullRequest=number, coderabbitBase=base)


def _status_context_record(status: dict, head: str) -> dict:
    if (
        type(status.get("id")) is not int or status["id"] <= 0
        or not isinstance(status.get("context"), str) or not status["context"]
        or ("sha" in status and status["sha"] != head)
        or not isinstance(status.get("state"), str)
        or not isinstance(status.get("created_at"), str) or not status["created_at"]
    ):
        raise ValueError("status-context identity or lifecycle is malformed")
    return {
        "__typename": "StatusContext", "id": status["id"], "context": status["context"],
        "head_sha": head, "state": status["state"], "createdAt": status["created_at"],
    }


def _cubic_rewrite_base(check, slug, head, number):
    """Record an optional non-review only when the provider reports exactly this event."""
    summary = ("This push rewrote the branch history, so cubic did not start an automatic review. "
               "Trigger a manual review to review the rewritten content.")
    output = check.get("output")
    if (check.get("status") == "completed" and check.get("conclusion") == "neutral"
            and check.get("details_url") == f"https://www.cubic.dev/pr/{slug}/pull/{number}"
            and isinstance(output, dict) and "text" in output and output["text"] is None
            and output.get("title") == "Automatic AI review not started after branch rewrite"
            and output.get("summary") == summary and type(output.get("annotations_count")) is int
            and output["annotations_count"] == 0):
        return api._coderabbit_check_base(check.get("pull_requests"), slug, head, number)
    return None


def _review_notice_base(check, slug, head, number, title, prefix, url):
    output = check.get("output")
    if (isinstance(output, dict) and output.get("title") == title
            and isinstance(output.get("summary"), str) and output["summary"].startswith(prefix)
            and "text" in output and output["text"] is None
            and type(output.get("annotations_count")) is int and output["annotations_count"] == 0
            and check.get("details_url") == f"{url}/{slug}/pull/{number}"):
        return api._coderabbit_check_base(check.get("pull_requests"), slug, head, number)
    return None


def _add_review_notices(record, check, slug, head, number):
    if record["app"] == {"id": 1082092, "slug": "cubic-dev-ai"}:
        record["cubicRewriteBase"] = _cubic_rewrite_base(check, slug, head, number)
        record["cubicQuotaBase"] = _review_notice_base(
            check, slug, head, number, "AI review line limit reached",
            "You've reached your plan's monthly review limit. cubic has reviewed ", "https://www.cubic.dev/pr")
    if record["app"] == api.CODERABBIT_CHECK_APP and record["name"] == "CodeRabbit":
        api._add_coderabbit_join(record, check, slug, head, number)
        record["coderabbitPausedBase"] = _review_notice_base(
            check, slug, head, number, "Review paused", "Result: Skipped - Review paused\nRun ID: ",
            "https://app.coderabbit.ai/change-stack")


def _collect_check_runs(pages: list[dict], slug: str, head: str, host: str, number: int) -> list[dict]:
    records = []
    for check in (check for page in pages for check in page["check_runs"]):
        record = api._check_run_record(check, head)
        if host == "github.com":
            _add_review_notices(record, check, slug, head, number)
        if record["name"] == "governance/osv":
            record["external_id"] = check.get("external_id")
        records.append(record)
    return records


def _append_commit_statuses(records: list[dict], pages: list[list[dict]],
                            head: str, host: str) -> list[dict]:
    circleci = []
    for status in (status for page in pages for status in page):
        record = api._status_context_record(status, head)
        records.append(record)
        node = api._circleci_status_node(status, host)
        if node is not None:
            record["node_id"] = node
            circleci.append(record)
    return circleci


def _parse_current_check_inventory(root: Path, slug: str, head: str, hostname: str,
                                   pr_number: int, raw: tuple[str, str]):
    checks, statuses = map(json.loads, raw)
    check_pages = api._check_run_pages(checks)
    status_pages = api._record_pages(statuses, "status-context pages are malformed")
    records = api._collect_check_runs(check_pages, slug, head, hostname, pr_number)
    circleci = api._append_commit_statuses(records, status_pages, head, hostname)
    error = api._enrich_circleci_statuses(root, slug, head, hostname, circleci, pr_number=pr_number)
    if error:
        return [], error
    return api._enrich_check_workflows(root, slug, head, hostname, records, pr_number=pr_number)


def _current_check_inventory(root: Path, slug: str, head_sha: Any, hostname: str,
                             *, pr_number: int) -> tuple[list[dict[str, Any]], str | None]:
    """Read exact-head statuses and check runs with provider App identities."""
    if not isinstance(head_sha, str) or not api.SHA_RE.fullmatch(head_sha):
        return [], "required-check evidence requires an exact PR head"
    raw, error = api._raw_check_evidence(root, slug, head_sha, hostname)
    if raw is None:
        return [], error
    try:
        return api._parse_current_check_inventory(root, slug, head_sha, hostname, pr_number, raw)
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        return [], f"current-head check inventory malformed: {exc}"
