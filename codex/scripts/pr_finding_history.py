"""Replay supplied finding histories; never authenticate evidence or grant readiness."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import stat
from functools import cache
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    StringConstraints,
    field_validator,
    model_validator,
)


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


Text = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096)
]


class Revision(RootModel[str]):
    root: Annotated[str, StringConstraints(strict=True, pattern="^[0-9a-f]{40}$")]


class Subject(RootModel[str]):
    root: Annotated[
        str, StringConstraints(strict=True, pattern="^finding_[a-z0-9_-]{1,64}$")
    ]


class Actor(RootModel[str]):
    root: Annotated[
        str, StringConstraints(strict=True, pattern="^actor_[a-z0-9_-]{1,64}$")
    ]


class RunId(RootModel[str]):
    root: Annotated[
        str, StringConstraints(strict=True, pattern="^run_[a-z0-9_-]{1,64}$")
    ]


class PullNumber(RootModel[int]):
    root: Annotated[int, Field(strict=True, ge=1)]


class LineNumber(RootModel[int]):
    root: Annotated[int, Field(strict=True, ge=1)]


class Repository(RootModel[str]):
    root: Annotated[
        str, StringConstraints(strict=True, pattern="^[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+$")
    ]


class EvidenceRef(RootModel[str]):
    root: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=2048)]

    @field_validator("root")
    @classmethod
    def public_github_reference(cls, value: str) -> str:
        """Accept bounded HTTPS GitHub references without fetching their content."""
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "github.com"
            or parsed.query
            or re.search("[\\s\\x00-\\x1f\\x7f]", value)
        ):
            raise ValueError("evidence must be a public GitHub reference")
        return value


class SourcePath(RootModel[str]):
    root: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=1024)]

    @field_validator("root")
    @classmethod
    def portable_path(cls, value: str) -> str:
        """Reject absolute, traversing and platform-specific source paths."""
        if (
            value.startswith("/")
            or "\\" in value
            or ":" in value
            or any(part in {"", ".", ".."} for part in value.split("/"))
            or re.search("[\\x00-\\x1f\\x7f]", value)
        ):
            raise ValueError("source path must be portable and relative")
        return value


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Observation(Record):
    subject: Subject
    anchor: Text
    invariant: Text
    path: SourcePath
    line: LineNumber
    lens: Literal["correctness", "security", "architecture", "evidence", "operations"]
    consequence: Text
    confidence: Literal["tentative", "supported", "confirmed"]
    severity: Literal["P0", "P1", "P2", "P3"]
    blocking: bool
    evidence_ref: EvidenceRef


class Response(Record):
    subject: Subject
    action: Literal["fix", "refute", "decline"]
    reason: Text
    evidence_ref: EvidenceRef


class Recheck(Record):
    subject: Subject
    result: Literal["verified_fixed", "refuted", "still_present", "unverified"]
    checked_head: Revision
    reviewer: Actor
    reason: Text
    evidence_ref: EvidenceRef


class ReviewRun(Record):
    run_id: RunId
    observed_at: AwareDatetime
    head_sha: Revision
    base_sha: Revision
    policy_revision: Revision
    reviewed_scope: Annotated[list[SourcePath], Field(min_length=1, max_length=1000)]
    outcome: Literal["completed", "failed", "unavailable", "incomplete"]
    reviewer: Actor
    evidence_ref: EvidenceRef
    findings: Annotated[list[Observation], Field(max_length=1000)]
    responses: Annotated[list[Response], Field(max_length=1000)]
    rechecks: Annotated[list[Recheck], Field(max_length=1000)]


class History(Record):
    schema_version: Literal["review-finding-history/v1"]
    repository: Repository
    pr_number: PullNumber
    base_sha: Revision
    head_sha: Revision
    policy_revision: Revision
    author: Actor
    reviewed_scope: Annotated[list[SourcePath], Field(min_length=1, max_length=1000)]
    runs: Annotated[list[ReviewRun], Field(min_length=1, max_length=1000)]

    @model_validator(mode="after")
    def bound_evidence_and_order(self) -> History:
        """Bind chronological runs and evidence to their repository and PR."""
        seen = set()
        previous = None
        for run in self.runs:
            if run.run_id.root in seen or (
                previous is not None and run.observed_at <= previous
            ):
                raise ValueError(
                    "run identity and chronological order must be unambiguous"
                )
            seen.add(run.run_id.root)
            previous = run.observed_at
            self._check_run_evidence(run)
        return self

    def _check_run_evidence(self, run: ReviewRun) -> None:
        prefix = f"/{self.repository.root}/"
        for item in (run, *run.findings, *run.responses, *run.rechecks):
            path = urlsplit(item.evidence_ref.root).path
            if not path.startswith(prefix):
                raise ValueError("evidence belongs to another repository")
            self._check_evidence_tail(path[len(prefix) :])

    def _check_evidence_tail(self, tail: str) -> None:
        if tail.startswith("pull/"):
            if tail != f"pull/{self.pr_number.root}":
                raise ValueError("evidence belongs to another pull request")
        elif not re.fullmatch(
            "(?:commit/[0-9a-f]{40}|blob/[0-9a-f]{40}/.+|actions/runs/[1-9][0-9]*)",
            tail,
        ):
            raise ValueError("unsupported evidence reference")


@cache
def _load_replay():
    path = Path(__file__).resolve().with_name("pr_finding_replay.py")
    if path.is_symlink():
        raise ValueError("finding replay source must not be a symlink")
    if __name__ == "__main__":
        _fixture_scope().admit_file(str(path))
    spec = importlib.util.spec_from_file_location("pr_finding_replay", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Finding replay module is unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.replay_history


def reconcile_history(raw: object) -> dict[str, Any]:
    """Return supplied-evidence diagnostics without granting live clearance."""
    packet = History.model_validate_json(json.dumps(raw, allow_nan=False))
    replay = _load_replay()
    return replay(packet)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate JSON keys instead of silently replacing supplied evidence."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _read_packet(path: Path) -> object:
    descriptor = _fixture_resource(os).open(
        path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    )
    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("packet must be a regular file")
        data = stream.read(1048577)
    if len(data) > 1048576:
        raise ValueError("packet exceeds 1 MiB")
    return json.loads(data.decode("utf-8"), object_pairs_hook=_unique_fields)


def _invalid_packet() -> dict:
    return {
        "service": "pr-finding-history",
        "status": "invalid",
        "readiness_claimed": False,
        "error": "invalid supplied history packet",
    }


def main() -> int:
    """Read one bounded regular JSON file and emit diagnostics without modifying it."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packet", type=Path)
    args = _fixture_args(parser.parse_args())
    try:
        result = reconcile_history(_read_packet(args.packet))
    except (OSError, ValueError, TypeError, RecursionError):
        print(json.dumps(_invalid_packet()))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
