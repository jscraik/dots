"""Replay validated offline finding records and produce the reconciliation report."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pr_finding_history import (
        History,
        Observation,
        Recheck,
        Response,
        ReviewRun,
        Subject,
    )

CLOSED = {"verified_fixed", "refuted"}


def _identity(packet: History, observation: Observation) -> str:
    """Bind normalized invariants and case-sensitive anchors to one repository PR."""
    normalized = [
        observation.anchor.strip(),
        " ".join(observation.invariant.split()).casefold(),
    ]
    value = json.dumps(
        [packet.repository.root, packet.pr_number.root, *normalized],
        separators=(",", ":"),
    )
    return "finding_" + hashlib.sha256(value.encode()).hexdigest()


def _occurrence(status: str, run: ReviewRun) -> dict[str, Any]:
    """Start an occurrence with independent observation, response and recheck history."""
    return {
        "status": status,
        "observed_heads": [run.head_sha.root],
        "response": None,
        "verification": None,
        "observations": [],
        "responses": [],
        "rechecks": [],
    }


def _observe(packet: History, run: ReviewRun, rows: dict, aliases: dict) -> set[str]:
    """Record findings by invariant and preserve their observation order."""
    observed: set[str] = set()
    for observation in run.findings:
        key, subject = _identity(packet, observation), observation.subject.root
        if subject in aliases and aliases[subject] != key:
            raise ValueError(
                "a finding subject was reused for a different invariant or anchor"
            )
        aliases[subject] = key
        if key not in rows:
            rows[key] = _first_row(key, observation, run)
        _record_observation(rows[key], observation, run)
        observed.add(key)
    return observed


def _first_row(key: str, observation: Observation, run: ReviewRun) -> dict:
    return {
        "finding_id": key,
        "subjects": [],
        "anchor": observation.anchor,
        "invariant": observation.invariant,
        "occurrence_history": [_occurrence("open", run)],
    }


def _active_observation(row: dict, subject: str, run: ReviewRun) -> dict:
    current = row["occurrence_history"][-1]
    if current["status"] in CLOSED:
        current = _occurrence("reopened", run)
        row["occurrence_history"].append(current)
    if subject not in row["subjects"]:
        row["subjects"].append(subject)
    if run.head_sha.root not in current["observed_heads"]:
        current["observed_heads"].append(run.head_sha.root)
    if current["status"] == "unverified":
        current["status"] = "open"
    return current


def _record_observation(row: dict, observation: Observation, run: ReviewRun) -> None:
    current = _active_observation(row, observation.subject.root, run)
    source = observation.model_dump(mode="json")
    current["observations"].append(
        dict(
            source,
            run_id=run.run_id.root,
            head_sha=run.head_sha.root,
            reviewer=run.reviewer.root,
        )
    )
    for field in ("path", "line", "lens", "consequence", "confidence", "severity"):
        row[field] = source[field]
    row["blocking"] = row.get("blocking", False) or observation.blocking


def _subject_row(subject: Subject, rows: dict, aliases: dict) -> dict:
    """Resolve a response subject only after its finding has been observed."""
    if subject.root not in aliases:
        raise ValueError("response or recheck has no preceding finding")
    return rows[aliases[subject.root]]


def _record_response(
    packet: History, run: ReviewRun, row: dict, response: Response
) -> None:
    current = row["occurrence_history"][-1]
    if current["status"] in CLOSED:
        current["status"] = "unverified"
        current["verification"] = None
    current["response"] = {
        **response.model_dump(mode="json"),
        "head_sha": run.head_sha.root,
        "actor": packet.author.root,
        "run_id": run.run_id.root,
    }
    current["responses"].append(current["response"])


def _eligible_recheck(
    packet: History, run: ReviewRun, row: dict, check: Recheck
) -> bool:
    return (
        run.outcome == "completed"
        and check.checked_head == run.head_sha
        and check.reviewer != packet.author
        and run.reviewer != packet.author
        and run.base_sha == packet.base_sha
        and run.policy_revision == packet.policy_revision
        and row["path"] in {path.root for path in run.reviewed_scope}
    )


def _response_matches(current: dict, check: Recheck, run: ReviewRun) -> bool:
    response = current["response"]
    expected = {"verified_fixed": "fix", "refuted": "refute"}[check.result]
    return (
        response is not None
        and response["action"] == expected
        and response["head_sha"] == run.head_sha.root
    )


def _record_recheck(
    packet: History, run: ReviewRun, row: dict, check: Recheck, seen: bool
) -> None:
    current = row["occurrence_history"][-1]
    current["verification"] = {
        **check.model_dump(mode="json"),
        "run_id": run.run_id.root,
    }
    current["rechecks"].append(current["verification"])
    valid = _eligible_recheck(packet, run, row, check)
    if check.result in CLOSED:
        valid = valid and not seen and _response_matches(current, check, run)
    current["status"] = check.result if valid else "unverified"
    if seen:
        current["status"] = "open"


def _recheck(
    packet: History, run: ReviewRun, rows: dict, aliases: dict, observed: set[str]
) -> None:
    checked: set[str] = set()
    for response in run.responses:
        _record_response(
            packet, run, _subject_row(response.subject, rows, aliases), response
        )
    for check in run.rechecks:
        row = _subject_row(check.subject, rows, aliases)
        key = row["finding_id"]
        if key in checked:
            raise ValueError("multiple rechecks of one finding in the same run")
        checked.add(key)
        _record_recheck(packet, run, row, check, key in observed)


def _project_finding(row: dict, head: str) -> dict:
    current = row["occurrence_history"][-1]
    disposition = current["status"]
    if disposition in CLOSED and current["verification"]["checked_head"] != head:
        disposition = "unverified"
    return {
        **row,
        "occurrences": len(row["occurrence_history"]),
        "status": disposition,
        "response": current["response"],
        "verification": current["verification"],
    }


def _is_current(packet: History, latest: ReviewRun) -> bool:
    return (
        latest.outcome == "completed"
        and latest.head_sha == packet.head_sha
        and latest.base_sha == packet.base_sha
        and latest.policy_revision == packet.policy_revision
        and {path.root for path in latest.reviewed_scope}
        == {path.root for path in packet.reviewed_scope}
        and latest.reviewer != packet.author
    )


def _reconciliation_status(packet: History, findings: list[dict]) -> str:
    verified = _is_current(packet, packet.runs[-1])
    blocking = {row["status"] for row in findings if row["blocking"]}
    if blocking & {"open", "reopened", "still_present"}:
        return "blocked"
    if not verified or "unverified" in blocking:
        return "unverified"
    return "no_blocking_findings"


def _run_summary(run: ReviewRun) -> dict:
    return run.model_dump(mode="json", exclude={"findings", "responses", "rechecks"})


def _report_identity(packet: History) -> dict:
    return {
        "repository": packet.repository.root,
        "pr_number": packet.pr_number.root,
        "base_sha": packet.base_sha.root,
        "head_sha": packet.head_sha.root,
        "policy_revision": packet.policy_revision.root,
    }


def _report(packet: History, findings: list[dict]) -> dict[str, Any]:
    return {
        "service": "pr-finding-history",
        "schema_version": "review-finding-reconciliation/v1",
        "evidence_mode": "supplied_offline",
        "readiness_claimed": False,
        **_report_identity(packet),
        "review_outcome": packet.runs[-1].outcome,
        "reviewed_scope": [path.root for path in packet.reviewed_scope],
        "runs": [_run_summary(run) for run in packet.runs],
        "reconciliation_status": _reconciliation_status(packet, findings),
        "findings": findings,
    }


def replay_history(packet: History) -> dict[str, Any]:
    rows: dict[str, dict] = {}
    aliases: dict[str, str] = {}
    for run in packet.runs:
        observed = _observe(packet, run, rows, aliases)
        _recheck(packet, run, rows, aliases, observed)
    findings = [_project_finding(row, packet.head_sha.root) for row in rows.values()]
    return _report(packet, findings)
