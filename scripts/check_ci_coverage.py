"""Compare the full Linux coverage report with the exact main revision."""

import json
import re
import sys
import time
import urllib.request
from fractions import Fraction
from pathlib import Path
from typing import Any
from uuid import UUID


API = "https://circleci.com/api/v2"
PROJECT = "circleci/2WfSfKbrLPr6JCTusYVk5t/7M9DBpxarbrvd2GeqK8fdy"
ARTIFACTS = "https://output.circle-artifacts.com/output/job"
TARGET = Fraction(9, 10)
MAX_MAIN_POLLS = 45
# Last main before the policy change. Job 9f058c0c-59c8-4756-9b84-3509efc00997
# published valid counts but failed the former 90% check.
INITIAL_MAIN = "a4e35137d0e34a84d7b5a9b8aadd90bbba92bcb6"
INITIAL_COUNTS = (19031, 29742)
Counts = tuple[int, int]
Record = dict[str, Any]


def fetch(url: str) -> Record:
    """Read a bounded public CircleCI response without project credentials."""
    limit = 16 * 1024 * 1024
    with urllib.request.urlopen(url, timeout=20) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("CircleCI response exceeded the size limit")
    payload = json.loads(data)
    if not isinstance(payload, dict):
        raise ValueError("Expected a CircleCI JSON object")
    return payload


def counts(report: Record) -> Counts:
    totals = report["totals"]
    covered = totals["covered_lines"]
    total = totals["num_statements"]
    missing = totals["missing_lines"]
    if any(type(value) is not int for value in (covered, total, missing)):
        raise ValueError("Coverage statement counts must be integers")
    if not 0 < covered <= total:
        raise ValueError("Invalid coverage statement counts")
    if missing != total - covered:
        raise ValueError("Inconsistent coverage statement counts")
    return covered, total


def matches_main(pipeline: Record, revision: str) -> bool:
    checkout = pipeline.get("trigger_parameters", {}).get("github_app", {})
    return (
        pipeline["project_slug"] == PROJECT
        and checkout.get("repo_full_name") == "jscraik/dots"
        and checkout.get("branch") == "main"
        and checkout.get("checkout_sha") == revision
    )


def workflow_state(pipeline: UUID) -> tuple[UUID | None, bool]:
    page = fetch(f"{API}/pipeline/{pipeline}/workflow")
    running = False
    for item in page["items"]:
        if item["name"] != "dots-validation" or item["pipeline_id"] != str(pipeline):
            continue
        if item["status"] == "success":
            return UUID(item["id"]), False
        if item["status"] == "running":
            running = True
    return None, running


def verified_workflow(revision: str) -> UUID:
    page = fetch(f"{API}/project/{PROJECT}/pipeline?branch=main")
    pipelines = [UUID(p["id"]) for p in page["items"] if matches_main(p, revision)]
    for attempt in range(MAX_MAIN_POLLS + 1):
        running = False
        for pipeline in pipelines:
            workflow, active = workflow_state(pipeline)
            if workflow is not None:
                return workflow
            running |= active
        if not running or attempt == MAX_MAIN_POLLS:
            break
        print(f"Waiting for main {revision} (poll {attempt + 1})", flush=True)
        time.sleep(60)
    raise ValueError(f"No successful main workflow for {revision}")


def coverage_job(workflow: UUID) -> UUID:
    jobs = fetch(f"{API}/workflow/{workflow}/job")["items"]
    selected = [job for job in jobs if job["name"] in ("validate", "coverage")]
    if {job["name"] for job in selected} != {"validate", "coverage"} or len(
        selected
    ) != 2:
        raise ValueError("Missing or ambiguous main validation jobs")
    for job in selected:
        if job["project_slug"] != PROJECT or job["status"] != "success":
            raise ValueError("Main validation and coverage must both succeed")
    return UUID(next(job["id"] for job in selected if job["name"] == "coverage"))


def baseline(revision: str) -> Counts:
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("Expected a full main commit ID")
    if revision == INITIAL_MAIN:
        return INITIAL_COUNTS
    job = coverage_job(verified_workflow(revision))
    url = f"{ARTIFACTS}/{job}/artifacts/0/coverage/coverage.json"
    print(f"Main coverage artifact: {url}")
    return counts(fetch(url))


def describe(label: str, values: Counts) -> None:
    covered, total = values
    print(f"{label}: {covered}/{total} ({100 * covered / total:.4f}%)")


def check(report: Path, revision: str) -> int:
    current = counts(json.loads(report.read_bytes()))
    describe("Python line coverage", current)
    ratio = Fraction(*current)
    print("90% target:", "reached" if ratio >= TARGET else "not yet reached")
    if revision == "--publish-main":
        return 0
    previous = baseline(revision)
    describe(f"Main {revision}", previous)
    if ratio < Fraction(*previous):
        print("Python line coverage regressed against main", file=sys.stderr)
        return 1
    return 0


def main(arguments: list[str]) -> int:
    try:
        report, revision = arguments
        return check(Path(report), revision)
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as error:
        print(f"Coverage comparison unavailable: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
