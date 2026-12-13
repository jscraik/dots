"""PR readiness scope."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()


def run_command(command: list[str], cwd: Path, *, check: bool = True, timeout: int = api.DEFAULT_TIMEOUT,
                env: dict[str, str] | None = None) -> api.subprocess.CompletedProcess[str]:
    try:
        environment = {"env": env} if env is not None else {}
        result = api.subprocess.run(command, cwd=cwd, text=True, capture_output=True, timeout=timeout, check=False, **environment)
    except (OSError, api.subprocess.TimeoutExpired) as exc:
        if check:
            raise api.CommandFailure(command, str(exc)) from exc
        return api.subprocess.CompletedProcess(command, 1, "", str(exc))
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "command failed").strip().splitlines()[0]
        raise api.CommandFailure(command, detail)
    return result


def git(root: Path, *args: str, check: bool = True) -> str:
    result = api.run_command(["git", *args], root, check=check)
    return result.stdout.strip()


def lane(status: str, evidence: str, **details: Any) -> dict[str, Any]:
    result: dict[str, Any] = {"status": status, "evidence": evidence}
    if details:
        result["details"] = details
    return result


def load_review_waiver(path: Path, pr_number: int, head_sha: str, repository: Path | None=None) -> tuple[dict[str, Any] | None, str | None]:
    """Load and bind an explicit operator waiver to one PR head."""
    return LoadReviewWaiverContext(path, pr_number, head_sha, repository).evaluate()


class LoadReviewWaiverContext:
    def __init__(self, path, pr_number, head_sha, repository):
        self.path = path
        self.pr_number = pr_number
        self.head_sha = head_sha
        self.repository = repository

    def evaluate(self):
        if (decision := self.read_waiver()) is not _NEXT:
            return decision
        if (decision := self.match_target()) is not _NEXT:
            return decision
        return ({**self.payload, "path": str(self.path), "sha256": hashlib.sha256(self.raw).hexdigest()}, None)

    def read_waiver(self):
        try:
            self.raw = api._scope.policy_repository_read(self.repository or Path.cwd(), self.path)
            self.payload = json.loads(self.raw)
        except (OSError, json.JSONDecodeError) as exc:
            return (None, f'review waiver could not be read: {exc}')
        if not isinstance(self.payload, dict):
            return (None, 'review waiver must be a JSON object')
        expected_keys = {'schema_version', 'pr_number', 'head_sha', 'scope', 'authorized_by', 'reason', *api.REVIEW_WAIVER_GOVERNANCE_FIELDS}
        if set(self.payload) != expected_keys:
            return (None, 'review waiver must contain exactly the required fields')
        if self.payload.get('schema_version') != api.REVIEW_WAIVER_SCHEMA:
            return (None, 'review waiver schema_version is not pr-readiness-review-waiver/v1')
        return _NEXT

    def match_target(self):
        if self.payload.get("pr_number") != self.pr_number:
            return (None, "review waiver PR number does not match the hosted PR")
        if self.payload.get("head_sha") != self.head_sha:
            return (None, "review waiver head does not match the current PR head")
        if self.payload.get("scope") != api.REVIEW_WAIVER_SCOPE:
            return (None, "review waiver scope is not the narrow independent-review waiver")
        if not isinstance(self.payload.get("authorized_by"), str) or not self.payload["authorized_by"].strip():
            return (None, "review waiver authorized_by is required")
        if not isinstance(self.payload.get("reason"), str) or not self.payload["reason"].strip():
            return (None, "review waiver reason is required")
        for field in api.REVIEW_WAIVER_GOVERNANCE_FIELDS:
            if not isinstance(self.payload.get(field), str) or not self.payload[field].strip():
                return (None, f"review waiver {field} is required")
        return _NEXT


def validate_review_waiver_record(record: dict[str, Any], pr_number: int, head_sha: str, repository: Path | None = None) -> tuple[dict[str, Any] | None, str | None]:
    """Re-read a receipt-bound waiver so the file cannot be swapped later."""
    path_value = record.get("path")
    digest = record.get("sha256")
    if not isinstance(path_value, str) or not isinstance(digest, str):
        return None, "receipt-bound review waiver is missing path or digest"
    waiver, error = api.load_review_waiver(Path(path_value), pr_number, head_sha, repository)
    if error or waiver is None:
        return None, error or "review waiver could not be loaded"
    if waiver["sha256"] != digest:
        return None, "receipt-bound review waiver digest changed"
    return waiver, None


def blocker(code: str, reason: str) -> dict[str, str]:
    return {"code": code, "reason": reason}


def add_service_identity(payload: dict[str, Any]) -> dict[str, Any]:
    """Add service identity to emitted result/error payloads, not receipts."""
    return {"service": api.SERVICE_NAME, **payload}


def resolve_root(value: Path | None) -> Path:
    root = (value or Path.cwd()).expanduser().resolve()
    result = api.run_command(["git", "rev-parse", "--show-toplevel"], root, check=False)
    if result.returncode != 0:
        raise api.CommandFailure(["git", "rev-parse", "--show-toplevel"], "repository root could not be resolved")
    return Path(result.stdout.strip()).resolve()


def current_worktree(root: Path) -> tuple[str, str, str, str, str]:
    branch = api.git(root, "branch", "--show-current")
    if not branch:
        branch = "(detached)"
    head = api.git(root, "rev-parse", "HEAD")
    base_branch = api.git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", check=False)
    if base_branch.startswith("origin/"):
        base_branch = base_branch.removeprefix("origin/")
    return branch, head, base_branch or "main", api.git(root, "rev-parse", "--git-dir"), api.git(root, "rev-parse", "--git-common-dir")


def origin_repository_slug(root: Path) -> str | None:
    """Resolve the fixed origin locally, independently of gh's upstream choice."""
    origin = api.run_command(['git', 'remote', 'get-url', api.TRUSTED_REMOTE], root, check=False)
    if origin.returncode:
        return None
    match = re.fullmatch(
        r'(?:https?://github\.com(?::443)?/|ssh://git@github\.com(?::22)?/|git@github\.com:)'
        r'([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/?',
        origin.stdout.rstrip('\n'), re.IGNORECASE)
    if match is None:
        return None
    slug = match[1].removesuffix('.git')
    return slug if all(part and part not in {'.', '..'} for part in slug.split('/')) else None


def remote_sha(root: Path, remote: str, ref: str) -> str | None:
    """Read the trusted hosted branch without invoking Git remote machinery."""
    if remote != api.TRUSTED_REMOTE:
        return None
    repository = api.origin_repository_slug(root)
    granted_repository = api._scope.hosted_readiness_repository(root)
    if granted_repository and not api._github_repository_matches(repository, granted_repository):
        return None
    if repository is None:
        return None
    return api.hosted_remote_sha(root, repository, ref)


def parse_scope(path: Path, root: Path) -> tuple[list[str], str]:
    return ParseScopeContext(path, root).evaluate()


class ParseScopeContext:
    def __init__(self, path, root):
        self.path = path
        self.root = root

    def evaluate(self):
        if (decision := self.read_scope()) is not _NEXT:
            return decision
        if (decision := self.decode_entries()) is not _NEXT:
            return decision
        return self.validate_paths()

    def read_scope(self):
        try:
            self.raw = api._scope.policy_repository_read(self.root, self.path).decode("utf-8")
        except OSError as exc:
            return ([], f"scope file could not be read: {exc}")
        self.entries: list[str]
        return _NEXT

    def decode_entries(self):
        if self.path.suffix == '.json':
            try:
                payload = json.loads(self.raw)
            except json.JSONDecodeError as exc:
                return ([], f'scope JSON is invalid: {exc.msg}')
            self.entries = payload if isinstance(payload, list) else []
            if not isinstance(payload, list):
                return ([], 'scope JSON must be an array of repository-relative paths')
        else:
            self.entries = [line.strip() for line in self.raw.splitlines() if line.strip() and (not line.lstrip().startswith('#'))]
        self.normalized: list[str] = []
        return _NEXT

    def validate_paths(self):
        for item in self.entries:
            if not isinstance(item, str) or not item.strip():
                return ([], "scope entries must be non-empty strings")
            candidate = item.strip().replace(api.os.sep, "/")
            path_obj = Path(candidate)
            if path_obj.is_absolute() or candidate == ".." or candidate.startswith("../"):
                return ([], f"scope path must stay repository-relative: {candidate}")
            self.normalized.append(candidate)
        self.normalized = sorted(set(self.normalized))
        digest = hashlib.sha256(("\n".join(self.normalized) + "\n").encode("utf-8")).hexdigest()
        return (self.normalized, digest)


def is_scope_digest(value: str | None) -> bool:
    """Distinguish a successful scope digest from a parse-error message."""
    return value is not None and api.SCOPE_DIGEST_RE.fullmatch(value) is not None


def changed_file_records(root: Path, base_sha: str, head_sha: str, *, blob_pairs: dict[str, tuple[str, str]] | None=None) -> list[dict[str, str]]:
    """Read complete committed paths and modes without Git quoting or renames."""
    return ChangedFileRecordsContext(root, base_sha, head_sha, blob_pairs).evaluate()


class ChangedFileRecordsContext:
    def __init__(self, root, base_sha, head_sha, blob_pairs):
        self.root = root
        self.base_sha = base_sha
        self.head_sha = head_sha
        self.blob_pairs = blob_pairs

    def evaluate(self):
        self.read_diff()
        self.split_records()
        return self.parse_records()

    def read_diff(self):
        self.command = ['git', '--no-replace-objects', 'diff', '--raw', '--no-renames', '--no-abbrev', '--no-ext-diff', '--no-textconv', '--ignore-submodules=none', '-z', f'{self.base_sha}...{self.head_sha}']
        try:
            result = api.subprocess.run(self.command, cwd=self.root, capture_output=True, timeout=api.DEFAULT_TIMEOUT, check=False)
        except (OSError, api.subprocess.TimeoutExpired) as exc:
            raise api.CommandFailure(self.command, str(exc)) from exc
        if result.returncode:
            raise api.CommandFailure(self.command, 'committed-path diff failed')
        try:
            self.output = result.stdout.decode('utf-8')
        except UnicodeDecodeError as exc:
            raise api.CommandFailure(self.command, 'non-UTF-8 paths cannot be represented by the scope contract') from exc
        if self.output and (not self.output.endswith('\x00')):
            raise api.CommandFailure(self.command, 'changed-path response is not NUL terminated')

    def split_records(self):
        self.fields = self.output.split("\x00")[:-1] if self.output else []
        if len(self.fields) % 2:
            raise api.CommandFailure(self.command, "changed-path response has incomplete records")
        self.records = []

    def parse_records(self):
        for index in range(0, len(self.fields), 2):
            metadata, path = self.fields[index:index + 2]
            match = re.fullmatch(':([0-7]{6}) ([0-7]{6}) ([0-9a-f]{40}(?:[0-9a-f]{24})?) ([0-9a-f]{40}(?:[0-9a-f]{24})?) [AMDT]', metadata)
            if not match or not path or path.startswith('/') or any((part in {'', '.', '..'} for part in path.split('/'))):
                raise api.CommandFailure(self.command, 'changed-path response has invalid metadata or path')
            if len(match[3]) != len(match[4]):
                raise api.CommandFailure(self.command, 'changed-path object IDs have inconsistent lengths')
            if path.splitlines() != [path] or path != path.strip():
                raise api.CommandFailure(self.command, 'changed path cannot be represented by the line-based scope contract')
            self.records.append({'path': path, 'old_mode': match[1], 'new_mode': match[2]})
            if self.blob_pairs is not None:
                self.blob_pairs[path] = (match[3], match[4])
        return self.records


def changed_paths(root: Path, base_sha: str, head_sha: str) -> list[str]:
    return sorted({record["path"] for record in api.changed_file_records(root, base_sha, head_sha)})


def worktree_lane(root: Path) -> dict[str, Any]:
    output = api.git(root, "worktree", "list", "--porcelain", check=False)
    entries: list[dict[str, str]] = []
    current = root.resolve()
    path: str | None = None
    for line in output.splitlines() + [""]:
        if line.startswith("worktree "):
            path = line.removeprefix("worktree ")
        elif line == "" and path:
            entries.append({"path": str(Path(path).resolve())})
            path = None
    registered = any(Path(item["path"]).resolve() == current for item in entries)
    if not registered:
        return api.lane("fail", "current checkout is not registered with git worktree", entries=entries)
    return api.lane("pass", "current checkout is registered with git worktree", entries=entries, linked=len(entries) > 1)


def dirty_lane(root: Path) -> dict[str, Any]:
    result = api.run_command(['git', '-c', 'core.fsmonitor=false', 'status', '--porcelain=v1'], root, check=False)
    if result.returncode:
        return api.lane('blocked', 'worktree status inventory is unavailable')
    output = result.stdout
    paths = [line[3:] for line in output.splitlines() if len(line) >= 4]
    if paths:
        return api.lane("fail", f"worktree has {len(paths)} dirty path(s)", paths=paths)
    return api.lane("pass", "worktree is clean", paths=[])


class CommandFailure(RuntimeError):
    def __init__(self, command: list[str], reason: str) -> None:
        self.command = command
        self.reason = reason
        super().__init__(reason)
