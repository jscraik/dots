"""Verify source-bound independent endorsements, never author dispositions.

Transport authentication belongs to the caller: entries must come from the
complete live GitHub review/comment inventory, not a caller-supplied file.
The endorsed tree permits commit-only changes without fresh endorsement.
"""
from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from typing import Annotated, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError

MARKER = "pr-repair-endorsement/v1\n"
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
ObjectId = Annotated[str, Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]
Nonempty = Annotated[str, Field(min_length=1, max_length=8192)]


class StrictRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Source(StrictRecord):
    url: Nonempty
    sha256: Digest


class Proof(StrictRecord):
    source_url: Nonempty
    kind: Literal["regression", "inspection"]
    path: Nonempty
    blob_sha: ObjectId
    rationale: Nonempty


class Endorsement(StrictRecord):
    schema_version: Literal["pr-repair-endorsement/v1"]
    repository: Nonempty
    pr_number: Annotated[int, Field(gt=0)]
    reviewed_commit: ObjectId
    tree_sha: ObjectId
    coverage: Literal["complete current tree and all listed findings"]
    sources: Annotated[list[Source], Field(min_length=1, max_length=1000)]
    proofs: Annotated[list[Proof], Field(min_length=1, max_length=1000)]


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def parse_endorsement(body: str) -> Endorsement:
    if not body.startswith(MARKER) or len(body.encode()) > 131072:
        raise ValueError("missing endorsement marker or oversized endorsement")
    record = Endorsement.model_validate(json.loads(body[len(MARKER):], object_pairs_hook=_unique))
    urls = [source.url for source in record.sources]
    if len(set(urls)) != len(urls):
        raise ValueError("duplicate endorsed source")
    if {proof.source_url for proof in record.proofs} != set(urls):
        raise ValueError("each source requires its own proof")
    for proof in record.proofs:
        if not proof.rationale.strip() or any(part in {"", ".", ".."} for part in proof.path.split("/")):
            raise ValueError("invalid proof rationale or repository-relative path")
        if "\\" in proof.path or any(ord(char) < 32 for char in proof.path):
            raise ValueError("invalid proof path")
    return record


def completed_review(source: dict) -> bool:
    """Recognize completed review evidence, not an approval or clearance."""
    body = source.get("body")
    return (
        source.get("state") in ("APPROVED", "COMMENTED")
        and isinstance(body, str) and bool(body.strip())
        and not re.search(
            r"\b(?:quota\s+(?:exceeded|exhausted|limits?)|usage\s+limits?|rate[- ]limit(?:ed|s)?|"
            r"review\s+(?:failed|error)|unable\s+to\s+review|review\s+unavailable)\b",
            body, re.IGNORECASE,
        )
    )


class ReviewTarget(NamedTuple):
    repository: str
    number: int
    head: str
    reviewers: set[str]
    required_count: int
    git: Callable[..., str]


def _reviewer_login(login: str) -> str:
    return login.casefold().removesuffix("[bot]")


def _independent_reviewers(author: str, reviewers: set[str], required_count: int) -> set[str]:
    if not isinstance(author, str) or not author.strip():
        raise ValueError("authenticated PR author is required")
    independent = {_reviewer_login(login) for login in reviewers} - {_reviewer_login(author)}
    if type(required_count) is not int or required_count < 0:
        raise ValueError("invalid required review count")
    return independent


def _require_endorsed_tree(target: ReviewTarget, record: Endorsement) -> None:
    if record.repository != target.repository or record.pr_number != target.number:
        raise ValueError("endorsement repository or PR mismatch")
    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", target.head):
        raise ValueError("invalid current head")
    git = target.git
    if git("rev-parse", f"{target.head}^{{tree}}") != record.tree_sha:
        raise ValueError("current tree is outside existing endorsement coverage")
    if git("cat-file", "-t", record.reviewed_commit) != "commit":
        raise ValueError("reviewed commit is not a commit object")
    if git("rev-parse", f"{record.reviewed_commit}^{{tree}}") != record.tree_sha:
        raise ValueError("reviewed commit does not match endorsed tree")


def _counted_reviewer(source: dict, target: ReviewTarget) -> str | None:
    author = source.get("author")
    if (source.get("kind") != "review" or not completed_review(source)
            or not isinstance(author, str) or _reviewer_login(author) not in target.reviewers):
        return None
    reviewed = source.get("validated_sha")
    if not isinstance(reviewed, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", reviewed):
        raise ValueError("completed review lacks a validated commit")
    git = target.git
    if (git("cat-file", "-t", reviewed) != "commit"
        or git("rev-parse", f"{reviewed}^{{tree}}") != source.get("tree_sha")
        or git("merge-base", reviewed, target.head) != reviewed):
        raise ValueError("completed review is outside current ancestry or its recorded tree")
    return _reviewer_login(author)


def _require_completed_reviews(target: ReviewTarget, review_sources: list[dict]) -> set[str]:
    matched = {name for source in review_sources if (name := _counted_reviewer(source, target)) is not None}
    if len(matched) < target.required_count:
        raise ValueError("completed independent review coverage is incomplete")
    return matched


def _require_tracked_proofs(record: Endorsement, target: ReviewTarget) -> None:
    git, head = target.git, target.head
    for proof in record.proofs:
        if git("rev-parse", f"{head}:{proof.path}") != proof.blob_sha:
            raise ValueError(f"proof artifact changed: {proof.path}")
        if git("cat-file", "-t", proof.blob_sha) != "blob":
            raise ValueError(f"proof artifact is not a blob: {proof.path}")
        metadata = git("ls-tree", head, "--", proof.path).split(maxsplit=3)
        if len(metadata) != 4 or metadata[0] not in {"100644", "100755"} or metadata[2] != proof.blob_sha:
            raise ValueError(f"proof artifact is not a regular tracked file: {proof.path}")


def _endorsement_summary(record: Endorsement, target: ReviewTarget, author: str, url: str,
                         sources: dict[str, str], matched: set[str]) -> dict:
    return {
        "author": author, "url": url, "reviewed_commit": record.reviewed_commit,
        "tree_sha": record.tree_sha, "head_sha": target.head, "sources": sorted(sources),
        "proof_count": len(record.proofs), "completed_reviewers": sorted(matched),
    }


def _verify_review_entry(entry: dict, expected: dict[str, str], target: ReviewTarget,
                         review_sources: list[dict], gaps: list[dict]) -> dict | None:
    body = entry.get("body") or ""
    if not isinstance(body, str) or not body.startswith(MARKER):
        return None
    url = entry.get("html_url", "")
    author = _reviewer_login((entry.get("user") or {}).get("login", ""))
    if author not in target.reviewers:
        gaps.append({"source": url, "reason": "endorsement is not from an independent reviewer"})
        return None
    try:
        return _verify_record(parse_endorsement(body), expected, target, review_sources, author, url, gaps)
    except (ValueError, ValidationError, subprocess.CalledProcessError) as exc:
        gaps.append({"source": url, "reason": str(exc).splitlines()[0]})
        return None


def _verify_record(record: Endorsement, expected: dict[str, str], target: ReviewTarget,
                   review_sources: list[dict], author: str, url: str, gaps: list[dict]) -> dict | None:
    _require_endorsed_tree(target, record)
    matched = _require_completed_reviews(target, review_sources)
    actual = {source.url: source.sha256 for source in record.sources}
    for source in sorted(set(expected) | set(actual)):
        if expected.get(source) != actual.get(source):
            gaps.append({"source": source, "reason": "missing, changed or extra endorsed finding"})
    if actual != expected:
        return None
    _require_tracked_proofs(record, target)
    return _endorsement_summary(record, target, author, url, actual, matched)


def verify_endorsements(*, entries: list[dict], sources: list[dict], repository: str, pr_author: str,
                        number: int, head: str, reviewers: set[str], git: Callable[..., str],
                        review_sources: list[dict] | None = None,
                        required_review_count: int = 0) -> tuple[list[dict], list[dict]]:
    """Verify independent repair evidence using the caller's bounded Git reader."""
    expected = {source["url"]: source["sha256"] for source in sources}
    independent = _independent_reviewers(pr_author, reviewers, required_review_count)
    target = ReviewTarget(repository, number, head, independent, required_review_count, git)
    reviews = review_sources or []
    gaps: list[dict] = []
    accepted = [result for entry in entries
                if (result := _verify_review_entry(entry, expected, target, reviews, gaps)) is not None]
    if not accepted and not gaps:
        gaps = [{"source": source, "reason": "no independently endorsed repair evidence"} for source in sorted(expected)]
    return accepted, gaps
