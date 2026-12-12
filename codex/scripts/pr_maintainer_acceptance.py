"""Verify a maintainer-attested independent review from live GitHub comments.

The caller authenticates and paginates the inventory. The maintainer must
personally attest reviewer independence; task names alone do not prove it.
This route supplies review evidence only, never CI, thread or merge authority.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime


def _fixture_scope():
    import importlib.util
    from pathlib import Path

    directory = Path(__file__).resolve().parent
    if directory.name == "hook-governance":
        directory = directory.parent
    spec = importlib.util.spec_from_file_location(
        "dots_helper_scope", directory / "helper_fixture_scope.py"
    )
    scope = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scope)
    return scope


def _fixture_args(arguments):
    return _fixture_scope().admit_file(__file__, arguments)


def _fixture_resource(value):
    return _fixture_scope().resource(value)


def _fixture_text(text):
    from pathlib import Path

    directory = Path(__file__).resolve().parent
    if directory.name == "hook-governance":
        directory = directory.parent
    policy = directory.parent
    return (
        text.replace("@POLICY_SOURCE@", str(policy))
        .replace("@REPO@", str(policy.parent))
        .replace("@HOME@", str(Path.home()))
    )


def _fixture_open(*args, **kwargs):
    return _fixture_scope().fixture_open(*args, **kwargs)


REPORT = "pr-independent-report/v1\n"
ACCEPT = "pr-maintainer-acceptance/v1\n"


def body_digest(entry: dict) -> str:
    return hashlib.sha256(entry["body"].encode("utf-8")).hexdigest()


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _record(entry: dict, marker: str, fields: set[str]) -> dict:
    body = entry.get("body")
    if (
        not isinstance(body, str)
        or not body.startswith(marker)
        or len(body.encode()) > 131072
    ):
        raise ValueError("missing marker or oversized record")
    record = json.loads(body[len(marker) :], object_pairs_hook=_unique)
    if not isinstance(record, dict) or set(record) != fields:
        raise ValueError("record fields do not match the contract")
    return record


def _time(entry: dict, field: str) -> datetime:
    value = entry.get(field)
    if not isinstance(value, str):
        raise ValueError("source timestamp missing")  # noqa: TRY004 - MIG-HELPER-1: preserve the domain-invalid-evidence API; instructions/migration-scope.md#helper-boundary-decisions
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("source timestamp is not timezone-bound")
    return stamp


def _owner(entry: dict) -> bool:
    user = entry.get("user")
    return (
        isinstance(user, dict)
        and user.get("login") == "jscraik"
        and (user.get("type") == "User")
    )


def _acceptance_entries(entries: list[dict]) -> list[dict]:
    return [
        entry
        for entry in entries
        if isinstance(entry.get("body"), str)
        and entry["body"].startswith(ACCEPT)
        and _owner(entry)
    ]


def _matches_identity(record: dict, identity: dict) -> bool:
    return all(
        record[key] == value and type(record[key]) is type(value)
        for key, value in identity.items()
    )


def _acceptance_fields(identity: dict) -> set[str]:
    return {
        "schema_version",
        *identity,
        "report_url",
        "report_sha256",
        "outage_url",
        "outage_sha256",
        "independence_verified",
        "accepted",
    }


def _select_acceptance(records: list[dict], identity: dict) -> tuple[dict, dict]:
    fields = _acceptance_fields(identity)
    parsed = [(entry, _record(entry, ACCEPT, fields)) for entry in records]
    matches = [
        (entry, record)
        for entry, record in parsed
        if _matches_identity(record, identity)
    ]
    if len(matches) != 1:
        raise ValueError("exactly one current-head acceptance is required")
    entry, acceptance = matches[0]
    _check_attestation(entry, acceptance, identity)
    return entry, acceptance


def _check_attestation(entry: dict, acceptance: dict, identity: dict) -> None:
    if not _owner(entry):
        raise ValueError("acceptance is not from the authenticated human owner")
    if not _matches_identity(acceptance, identity):
        raise ValueError("acceptance candidate identity mismatch")
    if (
        acceptance["schema_version"] != ACCEPT.rstrip()
        or acceptance["accepted"] is not True
        or acceptance["independence_verified"] is not True
    ):
        raise ValueError(
            "explicit acceptance and reviewer-independence attestation required"
        )


def _source_inventory(entries: list[dict], number: int) -> dict:
    prefix = f"https://github.com/jscraik/configs/pull/{number}#issuecomment-"
    by_url = {}
    for source in entries:
        url = source.get("html_url")
        if not isinstance(url, str) or not re.fullmatch(
            re.escape(prefix) + "[1-9][0-9]*", url
        ):
            raise ValueError("source URL is outside this GitHub PR")
        if url in by_url:
            raise ValueError("duplicate source URL")
        by_url[url] = source
    return by_url


def _accepted_sources(by_url: dict, outages: list[dict], acceptance: dict) -> tuple:
    report = by_url.get(acceptance["report_url"])
    outage = next(
        (item for item in outages if item.get("html_url") == acceptance["outage_url"]),
        None,
    )
    original = by_url.get(acceptance["outage_url"])
    if not _sources_agree(report, outage, original):
        raise ValueError("review report or authenticated provider outage missing")
    for source, key in ((report, "report_sha256"), (original, "outage_sha256")):
        if body_digest(source) != acceptance[key]:
            raise ValueError("accepted source digest changed")
    return report, original


def _sources_agree(
    report: dict | None, outage: dict | None, original: dict | None
) -> bool:
    return (
        report is not None
        and outage is not None
        and original is not None
        and original.get("user") == outage.get("user")
        and body_digest(original) == body_digest(outage)
    )


def _report_fields(identity: dict) -> set[str]:
    return {
        "schema_version",
        *identity,
        "writer_task",
        "reviewer_task",
        "covered_paths",
        "review_summary",
        "unresolved_findings",
        "conclusion",
        "reviewer_kind",
    }


def _read_report(report: dict, identity: dict, paths: list[str]) -> dict:
    review = _record(report, REPORT, _report_fields(identity))
    if not _matches_identity(review, identity):
        raise ValueError("report candidate identity mismatch")
    _check_report_status(review)
    _check_task_provenance(review)
    _check_coverage(review, paths)
    return review


def _check_report_status(review: dict) -> None:
    if (
        review["schema_version"] != REPORT.rstrip()
        or review["reviewer_kind"] != "separate_read_only_agent"
        or review["conclusion"] != "no_remaining_findings"
        or review["unresolved_findings"] != []
    ):
        raise ValueError(
            "independent completed review with no remaining findings required"
        )


def _check_task_provenance(review: dict) -> None:
    for key in ("writer_task", "reviewer_task"):
        name = review[key]
        if not isinstance(name, str) or not name.strip() or len(name) > 1024:
            raise ValueError("task provenance missing")
    if (
        not isinstance(review["review_summary"], str)
        or not review["review_summary"].strip()
    ):
        raise ValueError("completed review summary missing")
    if review["writer_task"].strip() == review["reviewer_task"].strip():
        raise ValueError("coding task cannot supply its own independent review")


def _check_coverage(review: dict, paths: list[str]) -> None:
    coverage = review["covered_paths"]
    if (
        not isinstance(coverage, list)
        or any(not isinstance(path, str) for path in coverage)
        or not paths
        or sorted(coverage) != sorted(paths)
        or len(set(coverage)) != len(coverage)
    ):
        raise ValueError("report does not cover the complete committed diff")


def _check_chronology(outage: dict, report: dict, entry: dict, head_time: str) -> None:
    committed = datetime.fromisoformat(head_time)
    chronology = [
        (_time(source, "created_at"), _time(source, "updated_at"))
        for source in (outage, report, entry)
    ]
    if not _ordered_chronology(committed, chronology):
        raise ValueError("outage, review and acceptance do not follow this candidate")


def _ordered_chronology(committed: datetime, chronology: list[tuple]) -> bool:
    outage_created, outage_updated = chronology[0]
    review_created, review_updated = chronology[1]
    acceptance_created, _ = chronology[2]
    return (
        committed.tzinfo is not None
        and all(updated >= created for created, updated in chronology)
        and committed
        <= outage_created
        <= outage_updated
        < review_created
        <= review_updated
        < acceptance_created
    )


def _acceptance_evidence(identity, entry, report, outage, review):
    return {
        "review_mode": "maintainer_accepted_independent_report",
        "head_sha": identity["head_sha"],
        "base_sha": identity["base_sha"],
        "report_url": report["html_url"],
        "report_sha256": body_digest(report),
        "acceptance_url": entry["html_url"],
        "acceptance_sha256": body_digest(entry),
        "outage_url": outage["html_url"],
        "outage_sha256": body_digest(outage),
        "reviewer_task": review["reviewer_task"],
        "independence_basis": "personal maintainer attestation",
    }


def _verify_current(entries, outages, identity, paths, head_time) -> dict | None:
    records = _acceptance_entries(entries)
    if not records:
        return None
    entry, acceptance = _select_acceptance(records, identity)
    by_url = _source_inventory(entries, identity["pr_number"])
    if entry.get("html_url") not in by_url:
        raise ValueError("acceptance source missing")
    report, outage = _accepted_sources(by_url, outages, acceptance)
    review = _read_report(report, identity, paths)
    _check_chronology(outage, report, entry, head_time)
    return _acceptance_evidence(identity, entry, report, outage, review)


def _candidate_identity(number: int, head: str, base: str) -> dict:
    return {
        "repository": "jscraik/configs",
        "pr_number": number,
        "head_sha": head,
        "base_sha": base,
    }


def verify_acceptance(
    *,
    entries: list[dict],
    outages: list[dict],
    number: int,
    head: str,
    base: str,
    paths: list[str],
    head_time: str,
) -> dict | None:
    """Verify the Configs owner's attestation against the exact candidate and sources."""
    identity = _candidate_identity(number, head, base)
    return _verify_current(entries, outages, identity, paths, head_time)
