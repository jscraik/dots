"""Read authenticated CircleCI provenance; local JSON is never CI approval."""
from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable
from datetime import datetime
from functools import partial
from typing import Any, NoReturn
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

import yaml

REPOSITORY = "jscraik/dots"
BRANCH = "codex/repair-verifier"
PROJECT = "3366c45b-9fce-4091-98aa-8ae1420875b0"
PROJECT_SLUG = "circleci/2WfSfKbrLPr6JCTusYVk5t/7M9DBpxarbrvd2GeqK8fdy"
RULESET = 28764318
WORKFLOW = "repair-verification"
JOB = "verify-review-repairs"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str,
                         headers: Any, newurl: str) -> NoReturn:
        raise ValueError("artifact redirects are not accepted")


def protected_report(**arguments: Any) -> dict[str, str]:
    """Convert malformed or unavailable provider data to a closed evidence gap."""
    try:
        return _protected_report(**arguments)
    except (AttributeError, IndexError, KeyError, TypeError, UnicodeError, yaml.YAMLError) as exc:
        raise ValueError("invalid protected CI provider evidence") from exc


def _protected_report(*, repository: str, number: int, head: str,
                      inventory_digest: str, command: Callable[[list[str]], str]) -> dict[str, str]:
    """Verify provider identities, protected source, executed commands and output."""
    if repository != REPOSITORY:
        raise ValueError("protected repair verifier is not configured for this repository")

    read = partial(_read_provider, command)
    revision = _protected_revision(read)
    selected = _successful_job(read, revision)
    run_id, _, job_id, job_number = selected
    _verify_execution(read, revision, run_id, job_id)
    artifacts = _artifact_inventory(read, job_number)
    url = _verified_artifact(artifacts, repository, number, head, inventory_digest, revision)
    _require_current_verifier(read, revision, selected)
    return {"job_id": job_id, "run_id": run_id, "verifier_revision": revision, "artifact_url": url}


def _read_provider(command: Callable[[list[str]], str], *args: str) -> Any:
    raw = command(list(args))
    if len(raw.encode("utf-8")) > 2_097_152:
        raise ValueError("oversized protected CI evidence")
    return json.loads(raw)


def _artifact_inventory(read: Callable[..., Any], job_number: int) -> list[dict[str, Any]]:
    artifacts = read("circleci", "api", f"api/v2/project/{PROJECT_SLUG}/{job_number}/artifacts")
    if artifacts.get("next_page_token"):
        raise ValueError("repair artifact inventory is incomplete")
    return artifacts["items"]


def _require_current_verifier(read, revision: str, selected: tuple[str, str, str, int]) -> None:
    if _protected_revision(read) != revision:
        raise ValueError("protected verifier changed while reading CI evidence")
    if _successful_job(read, revision) != selected:
        raise ValueError("protected verifier run changed while reading its artifact")


def _protected_revision(read: Callable[..., Any]) -> str:
    """Read the signed-commit, no-bypass branch policy and current ref."""
    rules = read("gh", "api", f"repos/{REPOSITORY}/rulesets/{RULESET}", "--hostname", "github.com")
    _require_branch_protection(rules)
    ref = read("gh", "api", f"repos/{REPOSITORY}/git/ref/heads/{BRANCH}", "--hostname", "github.com")
    revision = ref.get("object", {}).get("sha", "")
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("protected verifier revision is unavailable")
    return revision


def _require_branch_protection(rules: dict[str, Any]) -> None:
    if rules.get("enforcement") != "active" or rules.get("bypass_actors") != []:
        raise ValueError("verifier source protections are not active without bypasses")
    if rules.get("conditions", {}).get("ref_name") != {"include": [f"refs/heads/{BRANCH}"], "exclude": []}:
        raise ValueError("verifier ruleset targets changed")
    kinds = {rule["type"]: rule for rule in rules.get("rules", [])}
    if not {"pull_request", "deletion", "non_fast_forward", "required_signatures"} <= kinds.keys():
        raise ValueError("verifier source protection is incomplete")
    _require_fresh_review(kinds["pull_request"].get("parameters", {}))


def _require_fresh_review(parameters: dict[str, Any]) -> None:
    count = parameters.get("required_approving_review_count")
    if type(count) is not int or count < 1:
        raise ValueError("verifier source requires independent approval")
    if not any(parameters.get(key) is True for key in (
        "dismiss_stale_reviews_on_push", "require_last_push_approval"
    )):
        raise ValueError("verifier source requires approval freshness after every push")


def _unique_success(items: dict[str, Any], name: str) -> dict[str, Any]:
    matches = [item for item in items["items"] if item.get("name") == name]
    if items.get("next_page_token") or len(matches) != 1 or matches[0].get("status") != "success":
        raise ValueError(f"protected CircleCI {name} is missing, ambiguous or unsuccessful")
    return matches[0]


def _latest_successful_workflow(inventory: dict[str, Any]) -> dict[str, Any]:
    """Require the latest attempt to pass; never fall back to an older success."""
    if inventory.get("next_page_token"):
        raise ValueError("protected CircleCI workflow inventory is incomplete")
    attempts = {}
    for workflow in inventory["items"]:
        if workflow.get("name") != WORKFLOW:
            continue
        created = datetime.fromisoformat(workflow["created_at"])
        if created.utcoffset() is None or created in attempts:
            raise ValueError("protected CircleCI workflow attempt time is ambiguous")
        attempts[created] = workflow
    if not attempts or attempts[max(attempts)].get("status") != "success":
        raise ValueError("latest protected CircleCI workflow has not succeeded")
    return attempts[max(attempts)]


def _provider_uuid(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", value):
        raise ValueError("invalid CircleCI identifier")
    return value


def _protected_pipeline(read: Callable[..., Any], revision: str) -> str:
    branch = quote(BRANCH, safe="")
    runs = read("circleci", "api", f"api/v2/project/{PROJECT_SLUG}/pipeline?branch={branch}")
    pipeline = runs["items"][0]
    run_id = _provider_uuid(pipeline.get("id"))
    run = read("circleci", "run", "get", run_id, "--json")
    if (pipeline.get("project_slug") != PROJECT_SLUG or run.get("id") != run_id
        or run.get("branch") != BRANCH or run.get("tag")
        or run.get("repository_url") != f"https://github.com/{REPOSITORY}"
        or run.get("commit", {}).get("url") != f"https://github.com/{REPOSITORY}/commit/{revision}"):
        raise ValueError("CI run is not bound to the protected verifier revision")
    return run_id


def _protected_workflow(read: Callable[..., Any], run_id: str) -> str:
    workflow = _latest_successful_workflow(read("circleci", "api", f"api/v2/pipeline/{run_id}/workflow"))
    workflow_id = _provider_uuid(workflow.get("id"))
    if workflow.get("pipeline_id") != run_id or workflow.get("project_slug") != PROJECT_SLUG:
        raise ValueError("workflow provenance mismatch")
    return workflow_id


def _successful_job(read: Callable[..., Any], revision: str) -> tuple[str, str, str, int]:
    run_id = _protected_pipeline(read, revision)
    workflow_id = _protected_workflow(read, run_id)
    job = _unique_success(read("circleci", "api", f"api/v2/workflow/{workflow_id}/job"), JOB)
    job_id = _provider_uuid(job.get("id"))
    number = job.get("job_number")
    if type(number) is not int or number <= 0 or job.get("project_slug") != PROJECT_SLUG:
        raise ValueError("job identity is unavailable")
    details = read("circleci", "api", f"api/v2/project/{PROJECT_SLUG}/job/{number}")
    _require_job_provenance(details, run_id, workflow_id, number)
    return run_id, workflow_id, job_id, number


def _require_job_provenance(details: dict[str, Any], run_id: str, workflow_id: str, number: int) -> None:
    if (details.get("project", {}).get("id") != PROJECT
        or details.get("pipeline", {}).get("id") != run_id
        or details.get("latest_workflow", {}).get("id") != workflow_id
        or details.get("name") != JOB or details.get("number") != number
        or details.get("status") != "success" or details.get("parallelism") != 1
        or [context.get("name") for context in details.get("contexts", [])] != ["dots-repair-verifier"]):
        raise ValueError("job provenance mismatch")


def _protected_commands(read: Callable[..., Any], revision: str, run_id: str) -> list[str]:
    content = read("gh", "api", f"repos/{REPOSITORY}/contents/.circleci/config.yml?ref={revision}",
                   "--hostname", "github.com")
    if content.get("type") != "file" or content.get("encoding") != "base64":
        raise ValueError("protected configuration is not a base64 GitHub file")
    source = base64.b64decode("".join(content["content"].splitlines()), validate=True).decode()
    provider = read("circleci", "api", f"api/v2/pipeline/{run_id}/config")
    if provider.get("source") != source or provider.get("setup-config"):
        raise ValueError("provider configuration differs from the protected source")
    configuration = yaml.safe_load(source)
    return [step["run"]["command"].strip() for step in configuration["jobs"][JOB]["steps"]
            if isinstance(step, dict) and "run" in step]


def _verify_execution(read: Callable[..., Any], revision: str, run_id: str, job_id: str) -> None:
    expected = _protected_commands(read, revision, run_id)
    output = read(
        "circleci", "job", "output", "list", job_id, "--execution", "0", "--json", "--jq",
        '{id,name,execution,steps:[.steps[]|{type,outcome,command}]}',
    )
    if output.get("id") != job_id or output.get("name") != JOB or output.get("execution") != 0:
        raise ValueError("execution provenance mismatch")
    _require_executed_steps(output["steps"], expected)


def _require_executed_steps(steps: list[dict[str, Any]], expected: list[str]) -> None:
    actual = [step["command"].removeprefix("#!/bin/bash -eo pipefail\n").strip()
              for step in steps if step.get("type") == "run"]
    if not expected or actual != expected:
        raise ValueError("executed commands differ from protected verifier configuration")
    allowed_steps = {"run", "spinup_environment", "print_env", "checkout", "artifacts"}
    if any(step.get("type") not in allowed_steps or step.get("outcome") != "succeeded" for step in steps):
        raise ValueError("unverified job step")


def _artifact_location(artifacts: list[dict[str, Any]], number: int) -> str:
    matches = [item for item in artifacts if item.get("path") == f"repair-evidence/pr-{number}.json"]
    if len(matches) != 1:
        raise ValueError("current PR repair artifact is missing or ambiguous")
    url = matches[0]["url"]
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not (parsed.hostname or "").endswith(".circle-artifacts.com")
        or parsed.username or parsed.password or parsed.port not in {None, 443}):
        raise ValueError("artifact is outside the provider's HTTPS origin")
    return url


def _read_repair_artifact(url: str) -> Any:
    with build_opener(NoRedirect()).open(url, timeout=15) as response:
        raw = response.read(1048577)
    if len(raw) > 1048576:
        raise ValueError("oversized repair artifact")
    return json.loads(raw)


def _verified_artifact(artifacts: list[dict[str, Any]], repository: str, number: int, head: str,
                       inventory_digest: str, revision: str) -> str:
    url = _artifact_location(artifacts, number)
    report = _read_repair_artifact(url)
    expected_report = {"schema_version": "pr-protected-repair/v1", "repository": repository,
                       "pr_number": number, "head_sha": head, "inventory_digest": inventory_digest,
                       "verifier_revision": revision, "status": "pass"}
    if any(type(report.get(key)) is not type(value) or report[key] != value for key, value in expected_report.items()):
        raise ValueError("CI evidence does not match the current PR and source inventory")
    return url
