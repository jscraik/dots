"""PR readiness endorsements."""

from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()

_SKIP = object()


def repair_endorsement_lane(root: Path, pr: dict[str, Any], head: str, reviews: list[dict], inline: list[dict], comments: list[dict], *, require_protected_run: bool=True, requirement: dict[str, Any] | None=None) -> dict[str, Any]:
    """Use authenticated independent evidence without synthesizing a review."""
    return RepairEndorsementLaneContext(root, pr, head, reviews, inline, comments, require_protected_run, requirement).evaluate()


class RepairEndorsementLaneContext:
    def __init__(self, root, pr, head, reviews, inline, comments, require_protected_run, requirement):
        self.root = root
        self.pr = pr
        self.head = head
        self.reviews = reviews
        self.inline = inline
        self.comments = comments
        self.require_protected_run = require_protected_run
        self.requirement = requirement

    def evaluate(self):
        if api._scope.readiness_repository():
            return api.lane(
                "blocked", "the worker profile cannot verify protected repair endorsements", head_sha=self.head
            )
        try:
            if (decision := self.verify_repair()) is not _NEXT:
                return decision
        except (ValueError, ImportError, api.CommandFailure, RecursionError, OSError, KeyError, TypeError) as exc:
            return api.lane("blocked", f"repair evidence could not be verified: {exc}", head_sha=self.head)

    def resolve_review_tree(self, review_sha: str) -> str:
        commit_sha = api.git(self.root, "rev-parse", f"{review_sha}^{{commit}}")
        if commit_sha != review_sha:
            raise ValueError("formal review SHA does not resolve to itself as a commit")
        return api.git(self.root, "rev-parse", f"{review_sha}^{{tree}}")

    def qualifies_for_repair(self, review: dict[str, Any]) -> bool:
        return (
            api._review_login(review) in api.REQUIRED_BOT_REVIEWERS
            and api._review_login(review) != self.pr_author.casefold().removesuffix("[bot]")
            and (review.get("state") in {"COMMENTED", "APPROVED"})
            and (api.SHA_RE.fullmatch(api._review_sha(review) or "") is not None)
            and bool(api._review_body(review).strip())
            and (not api._review_body(review).startswith(self.MARKER))
            and (
                not api._bot_review_has_blocked_response(api._review_body(review), login=api._review_login(review))
            )
        )

    def endorsement_git(self, *args: str) -> str:
        try:
            result = api.run_command(["git", *args], self.root)
        except api.CommandFailure as exc:
            if exc.__cause__ is not None:
                raise
            raise ValueError(f"Git evidence lookup failed: {args[0]}") from exc
        return result.stdout.strip()

    def protected_ci_command(self, args: list[str]) -> str:
        env = {**api.os.environ, "CIRCLE_HOST": "https://circleci.com"} if args[0] == "circleci" else None
        return api.run_command(args, self.root, timeout=30, env=env).stdout

    def verify_repair(self):
        if (decision := self.prepare_repair()) is not _NEXT:
            return decision
        if (decision := self.recheck_evidence()) is not _NEXT:
            return decision
        return _NEXT

    def filter_collection(self):
        self.kept = []
        for self.entry in self.entries:
            self.filter_entry()
        self.filtered.append(self.kept)

    def filter_entry(self):
        body = api._review_body(self.entry)
        if body.startswith(self.MARKER):
            if api._review_login(self.entry) not in api.REQUIRED_BOT_REVIEWERS or api._review_login(
                self.entry
            ).casefold() == self.pr_author.casefold().removesuffix("[bot]"):
                return _SKIP
            self.parse_endorsement(body)
        elif body.strip() and (
            not api._bot_response_is_only_unavailability(body, login=api._review_login(self.entry))
        ):
            if not self.documentation_only or not api._standalone_coderabbit_quota(
                self.entry, self.pr, self.head, self.requirement["documentary_paths"]
            ):
                self.kept.append(self.entry)

    def load_verifier(self):
        try:
            from pr_repair_endorsement import MARKER, parse_endorsement, verify_endorsements

            self.MARKER = MARKER
            self.parse_endorsement = parse_endorsement
            self.verify_endorsements = verify_endorsements
        except ModuleNotFoundError as exc:
            if exc.name != "pr_repair_endorsement":
                raise
            from codex.scripts.pr_repair_endorsement import MARKER, parse_endorsement, verify_endorsements

            self.MARKER = MARKER
            self.parse_endorsement = parse_endorsement
            self.verify_endorsements = verify_endorsements

    def verify_author(self):
        if self.pr.get("reviewDecision") == "CHANGES_REQUESTED":
            return api.lane("fail", "active changes-requested decision remains", head_sha=self.head)
        pr_author_record = self.pr.get("author")
        if not isinstance(pr_author_record, dict) or not isinstance(pr_author_record.get("login"), str):
            raise TypeError("authenticated PR author is unavailable")
        self.pr_author = pr_author_record["login"]
        latest_states = {api._review_login(review): review.get("state") for review in self.reviews}
        if "CHANGES_REQUESTED" in latest_states.values():
            return api.lane("fail", "an independent review still requests changes", head_sha=self.head)
        return _NEXT

    def verify_repository(self):
        self.slug, self.error = api.repository_slug(self.root)
        if self.error or not self.slug:
            raise ValueError(self.error or "repository identity unavailable")
        self.host, self.error = api.review_repository_host(self.pr, self.slug)
        if self.error or not self.host:
            raise ValueError(self.error or "repository host unavailable")
        base = self.pr.get("baseRefOid")
        if not isinstance(base, str) or not api.SHA_RE.fullmatch(base):
            raise ValueError("complete committed diff requires the hosted base SHA")

    def classify_change(self):
        if self.requirement is None:
            self.requirement = api.review_requirement(self.root, self.pr, self.head)
        self.required_count = self.requirement["required_bot_review_count"]
        self.documentation_only = self.requirement.get("documentation_only") is True
        if type(self.required_count) is not int or self.required_count not in {1, 2}:
            raise ValueError("invalid committed-diff review quorum")

    def group_evidence(self):
        self.collections = [self.reviews, self.inline, self.comments]
        self.filtered = []
        for self.entries in self.collections:
            self.filter_collection()

    def resolve_sources(self):
        self.sources = api.clearance_sources(*self.filtered, resolve_review_tree=self.resolve_review_tree, qualify_review=self.qualifies_for_repair)
        sources_by_url = {source['url']: source for source in self.sources}
        self.completed_sources = [{**sources_by_url[review['html_url']], 'state': review.get('state'), 'body': api._review_body(review)} for review in self.reviews if self.qualifies_for_repair(review) and isinstance(review.get('html_url'), str) and (review['html_url'] in sources_by_url)]
        if self.documentation_only:
            self.completed_sources = [source for source in self.completed_sources if source['author'] == 'chatgpt-codex-connector']

    def check_quorum(self):
        completed = {source["author"] for source in self.completed_sources}
        if len(completed) < self.required_count:
            return api.lane(
                "fail",
                "completed independent review coverage is missing",
                head_sha=self.head,
                completed_reviewers=sorted(completed),
                **self.requirement,
            )
        return _NEXT

    def verify_proof(self):
        self.accepted, gaps = self.verify_endorsements(entries=[entry for collection in self.collections for entry in collection], sources=self.sources, repository=self.slug, pr_author=self.pr_author, number=self.pr['number'], head=self.head, reviewers=set(api.REQUIRED_BOT_REVIEWERS), git=self.endorsement_git, review_sources=self.completed_sources, required_review_count=self.required_count)
        if not self.accepted:
            return api.lane('fail', 'finding-specific repair evidence is incomplete', head_sha=self.head, proof_gaps=gaps, **self.requirement)
        return _NEXT

    def bind_inventory(self):
        self.inventory_digest = hashlib.sha256(json.dumps(api.clearance_sources(*self.collections), sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        self.ci_evidence = None
        if self.require_protected_run:
            from pr_repair_ci import protected_report
            self.protected_report = protected_report
            self.ci_evidence = self.protected_report(repository=self.slug, number=self.pr['number'], head=self.head, inventory_digest=self.inventory_digest, command=self.protected_ci_command)

    # The provider calls can outlive the hosted evidence they started with.
    def recheck_evidence(self):
        latest, self.error = api.collect_clearance_sources(self.root, self.pr['number'], self.slug, self.host)
        if self.error or latest != api.clearance_sources(*self.collections):
            raise ValueError(self.error or 'review inventory changed during verification')
        final_pr, self.error = api.gh_pr(self.root, for_export=True, number=self.pr['number'])
        if self.error or not final_pr or any((final_pr.get(key) != self.pr.get(key) for key in ('number', 'url', 'author', 'headRefOid', 'baseRefOid', 'state', 'reviewDecision'))):
            raise ValueError(self.error or 'PR identity or review decision changed during verification')
        final_checks = api.checks_lane(final_pr, self.head, root=self.root)
        if final_checks['status'] != 'pass':
            raise ValueError(f"required checks changed during verification: {final_checks['evidence']}")
        threads, self.error = api.review_threads(self.root, self.pr['number'], self.head)
        if self.error or threads.get('truncated') or threads.get('unresolved_threads'):
            raise ValueError(self.error or 'review threads changed during verification')
        return api.lane('pass', 'independent endorsement and current-tree repair evidence verified', head_sha=self.head, review_mode='verified_repair', endorsements=self.accepted, inventory_digest=self.inventory_digest, protected_ci=self.ci_evidence, unresolved_threads=0, **self.requirement)

    def prepare_repair(self):
        self.load_verifier()
        if (decision := self.verify_author()) is not _NEXT:
            return decision
        self.verify_repository()
        self.classify_change()
        self.group_evidence()
        self.resolve_sources()
        if (decision := self.check_quorum()) is not _NEXT:
            return decision
        if (decision := self.verify_proof()) is not _NEXT:
            return decision
        self.bind_inventory()
        return _NEXT


def _review_document_blob(root: Path, object_id: str) -> bytes:
    command = ["git", "--no-replace-objects", "cat-file"]
    size = api.run_command([*command, "-s", object_id], root).stdout.strip()
    if not re.fullmatch(r"[0-9]{1,6}", size) or int(size) > 262_144:
        raise ValueError("Documentation proof blob is too large")
    result = api.subprocess.run([*command, "blob", object_id], cwd=root, capture_output=True,
                            timeout=api.DEFAULT_TIMEOUT, check=True)
    if len(result.stdout) != int(size):
        raise ValueError("Documentation proof blob size changed")
    return result.stdout


def review_requirement(root: Path, pr: dict[str, Any], head: str) -> dict[str, Any]:
    return ReviewRequirementContext(root, pr, head).evaluate()


class ReviewRequirementContext:
    def __init__(self, root, pr, head):
        self.root = root
        self.pr = pr
        self.head = head

    def evaluate(self):
        if (decision := self.load_classifier()) is not _NEXT:
            return decision
        return self.classify_target()

    def read_pair(self, path: str) -> tuple[bytes, bytes] | None:
        try:
            before, after = self.blob_pairs[path]
            return (api._review_document_blob(self.root, before), api._review_document_blob(self.root, after))
        except (api.CommandFailure, OSError, api.subprocess.SubprocessError, ValueError, KeyError):
            return None

    def guide_exists(self, target: str) -> bool:
        path, anchor = target.split("#", 1)
        try:
            entry = api.git(self.root, "--no-replace-objects", "ls-tree", self.head, "--", path)
            match = re.fullmatch("100644 blob ([0-9a-f]{40})\\t" + re.escape(path), entry)
            if not match:
                return False
            source = api._review_document_blob(self.root, match[1]).decode("utf-8")
            return self.has_guide_heading(source, anchor)
        except (api.CommandFailure, OSError, api.subprocess.SubprocessError, ValueError):
            return False

    def load_classifier(self):
        try:
            from pr_review_risk import committed_review_requirement, has_guide_heading
            self.committed_review_requirement = committed_review_requirement
            self.has_guide_heading = has_guide_heading
        except ModuleNotFoundError as exc:
            if exc.name != 'pr_review_risk':
                raise
            from codex.scripts.pr_review_risk import committed_review_requirement, has_guide_heading
            self.committed_review_requirement = committed_review_requirement
            self.has_guide_heading = has_guide_heading
        self.base = self.pr.get('baseRefOid')
        if not isinstance(self.base, str) or not api.SHA_RE.fullmatch(self.base):
            return self.committed_review_requirement([])
        return _NEXT

    def classify_target(self):
        self.blob_pairs: dict[str, tuple[str, str]] = {}
        records = api.changed_file_records(self.root, self.base, self.head, blob_pairs=self.blob_pairs)
        # A class-level cache would retain every review and its document blobs.
        read_pair = lru_cache(maxsize=None)(self.read_pair)
        if not re.fullmatch("https://github\\.com/jscraik/dots/pull/[1-9][0-9]*", str(self.pr.get("url") or "")):
            return self.committed_review_requirement(records, read_ignore_pair=read_pair)
        return self.committed_review_requirement(
            records, read_document_pair=read_pair, guide_exists=self.guide_exists, read_ignore_pair=read_pair
        )


def _documentation_requirement(root: Path, pr: dict[str, Any], head: str) -> dict[str, Any]:
    try:
        requirement = api.review_requirement(root, pr, head)
        return requirement if requirement.get("documentation_only") is True else {}
    except (ValueError, api.CommandFailure):
        return {}


def _documentation_only(root: Path, pr: dict[str, Any], head: str) -> bool:
    return bool(api._documentation_requirement(root, pr, head))
