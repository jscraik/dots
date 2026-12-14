"""Prepare and preserve the exact PR body and template that the update uses."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any


Blocked = type[RuntimeError]
OutputPath = Callable[[Path], Path]
ApplySnapshot = Callable[[argparse.Namespace], dict[str, object]]
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
BODY_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def _open_parent_directory(path: Path) -> int:
    """Keep path components pinned while walking to the file's parent."""
    directory = os.open(path.anchor, DIRECTORY_FLAGS)
    try:
        for component in path.parts[1:-1]:
            child = os.open(component, DIRECTORY_FLAGS, dir_fd=directory)
            os.close(directory)
            directory = child
    except BaseException:
        os.close(directory)
        raise
    return directory


def _open_body(path: Path) -> int:
    directory = _open_parent_directory(path)
    try:
        return os.open(path.name, BODY_FLAGS, dir_fd=directory)
    finally:
        os.close(directory)


def _read_regular_body(source: Path, blocked: Blocked) -> bytes:
    # Nonblocking open prevents a FIFO from waiting before the type check.
    with os.fdopen(_open_body(source), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise blocked("--body-file must name a regular non-symlink file")
        content = stream.read()
    content.decode("utf-8")
    return content


def _read_body(
    scope: Any, root: Path, source: Path, blocked: Blocked,
) -> bytes:
    try:
        scope.require_policy_repository_path(root, source)
        content = _read_regular_body(source, blocked)
        scope.require_policy_repository_path(root, source)
    except (OSError, UnicodeError, ValueError) as exc:
        raise blocked("PR body file must be readable UTF-8 and not a symlink") from exc
    return content


def _write_private_copy(path: Path, content: bytes, output: OutputPath) -> None:
    output(path).write_bytes(content)
    output(path).chmod(0o600)


def _read_template(scope: Any, root: Path, template: Path, blocked: Blocked) -> bytes:
    try:
        raw = scope.policy_repository_read(root, template)
        raw.decode("utf-8")
    except (OSError, UnicodeError, ValueError) as exc:
        raise blocked("PR template must be readable UTF-8 in the selected repository") from exc
    return raw


PORTABLE_TEMPLATE = "codex/instructions/PULL_REQUEST_TEMPLATE.md"


def template_name(repo: str) -> str:
    if repo.casefold() == "jscraik/dots":
        return PORTABLE_TEMPLATE
    return ".github/PULL_REQUEST_TEMPLATE.md"


def _copy_template(
    root: Path, destination: Path, scope: Any, output: OutputPath, blocked: Blocked, repo: str,
) -> Path:
    name = template_name(repo)
    template = root / name
    if name == PORTABLE_TEMPLATE or template.exists():
        raw = _read_template(scope, root, template, blocked)
        _write_private_copy(destination, raw, output)
    return destination


def _scoped_snapshot_arguments(
    args: argparse.Namespace, root: Path, scope: Any, identity: object, blocked: Blocked,
) -> argparse.Namespace:
    copied = argparse.Namespace(**vars(args))
    copied._repository_scope = scope
    copied._repository_identity = identity
    copied._scoped_repository = scope.body_repair_repository(root)
    if copied._scoped_repository is not None and copied.repo != copied._scoped_repository:
        raise blocked("The repair repository differs from the sealed grant")
    return copied


def _snapshot_for_update(
    args: argparse.Namespace, directory: Path, root: Path, scope: Any,
    identity: object, content: bytes, output: OutputPath, blocked: Blocked,
) -> argparse.Namespace:
    body = directory / "body.md"
    _write_private_copy(body, content, output)
    copied = _scoped_snapshot_arguments(args, root, scope, identity, blocked)
    copied.body_file = body
    copied._template_snapshot = _copy_template(root, directory / "template.md", scope, output, blocked, copied.repo)
    return copied


def with_validated_inputs(
    args: argparse.Namespace, source: Path, scope: Any, output: OutputPath,
    apply: ApplySnapshot, blocked: Blocked,
) -> dict[str, object]:
    """Upload the same private bytes that were validated for this repository."""
    root = args.repo_root.expanduser().absolute()
    identity = scope.policy_repository_identity(root)
    content = _read_body(scope, root, source, blocked)
    with tempfile.TemporaryDirectory(prefix="pr-body-validated-") as directory:
        snapshot = _snapshot_for_update(args, Path(directory), root, scope, identity, content, output, blocked)
        scope.require_policy_repository_identity(root, identity)
        return apply(snapshot)


def ensure_tracked_template_matches(
    root: Path, head: str, template: Path, run_command: Callable,
    resource: Callable[[Path], Path], blocked: Blocked, repo: str,
) -> None:
    """Keep the managed route's template bound to the exact candidate tree."""
    name = template_name(repo)
    if name == PORTABLE_TEMPLATE:
        require_no_local_template(root, head, run_command, blocked)
    tracked = run_command(
        ["git", "--no-replace-objects", "show", f"{head}:{name}"], root,
    )
    content = resource(template).read_text(encoding="utf-8")
    if tracked.returncode or tracked.stdout != content:
        raise blocked("The PR template differs from the exact candidate tree")


def _require_nonempty_body(body: Path, read_text: Callable[[Path], str], blocked: Blocked) -> None:
    try:
        text = read_text(body)
    except (OSError, UnicodeError) as exc:
        raise blocked("PR body file is not readable UTF-8") from exc
    if not text.strip():
        raise blocked("PR body must not be empty")


def template_sections_for_update(
    template: Path, body: Path, repair: bool,
    read_text: Callable[[Path], str], validate_existing: Callable[[Path, Path], list[str]],
    blocked: Blocked,
) -> list[str]:
    if template.exists():
        return validate_existing(template, body)
    if not repair:
        raise blocked("PR template absence is supported only for explicit metadata repair")
    _require_nonempty_body(body, read_text, blocked)
    return []


def _decode_default_tree(stdout: str, repo: str) -> str:
    payload = json.loads(stdout)
    repository = payload["data"]["repository"]
    tree = repository["defaultBranchRef"]["target"]["tree"]["oid"]
    if payload.get("errors") or repository["nameWithOwner"] != repo or not isinstance(tree, str):
        raise ValueError("default branch identity mismatch")
    if not _is_object_id(tree):
        raise ValueError("invalid default branch tree")
    return tree


def _is_object_id(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", value) is not None


def repository_default_tree_oid(
    root: Path, repo: str, host: str, run_command: Callable, blocked: Blocked,
) -> str:
    owner, name = repo.split("/")
    query = ("query($owner:String!,$name:String!){repository(owner:$owner,name:$name)"
             "{nameWithOwner defaultBranchRef{target{... on Commit{tree{oid}}}}}}")
    command = ["gh", "api", "graphql", "--hostname", host, "-f", f"query={query}",
               "-f", f"owner={owner}", "-f", f"name={name}"]
    result = run_command(command, root)
    if result.returncode != 0:
        raise blocked("the hosted default branch could not be verified")
    try:
        return _decode_default_tree(result.stdout, repo)
    except (ValueError, KeyError, TypeError) as exc:
        raise blocked("the hosted default branch could not be verified") from exc


def require_no_template_paths(paths: list[str], blocked: Blocked) -> None:
    for name in paths:
        if name == PORTABLE_TEMPLATE:
            continue  # Shared policy is outside GitHub's template locations.
        if any(part == "pull_request_template" or part.startswith("pull_request_template.")
               for part in name.lower().split("/")):
            raise blocked("PR template exists in the selected Git tree; restore or select it")


def require_no_local_template(root: Path, head_sha: object, run_command: Callable, blocked: Blocked) -> None:
    if not _is_object_id(head_sha):
        raise blocked("the verified PR head is unavailable for local template inventory")
    inventory = run_command(
        ["git", "--no-replace-objects", "ls-tree", "--full-tree", "-r", "--name-only", "-z", head_sha], root,
    )
    if inventory.returncode != 0 or not inventory.stdout.endswith("\x00"):
        raise blocked("PR template absence could not be verified in the selected Git tree")
    require_no_template_paths(inventory.stdout.split("\x00"), blocked)


def _read_hosted_tree_paths(stdout: str, tree_oid: str) -> list[str]:
    payload = json.loads(stdout)
    if payload["sha"] != tree_oid or payload["truncated"] is not False:
        raise ValueError("wrong or incomplete hosted tree")
    entries = payload["tree"]
    if not isinstance(entries, list):
        raise ValueError("hosted tree inventory is missing")
    paths = [entry["path"] for entry in entries]
    if any(not isinstance(path, str) or not path or "\x00" in path for path in paths):
        raise ValueError("invalid hosted tree path")
    return paths


def require_no_hosted_template(
    root: Path, repo: str, host: str, tree_oid: str, run_command: Callable, blocked: Blocked,
) -> None:
    result = run_command(
        ["gh", "api", "--hostname", host, f"repos/{repo}/git/trees/{tree_oid}?recursive=1"], root,
    )
    if result.returncode != 0:
        raise blocked("the hosted default-branch tree could not be verified")
    try:
        paths = _read_hosted_tree_paths(result.stdout, tree_oid)
    except (ValueError, KeyError, TypeError) as exc:
        raise blocked("the hosted default-branch tree could not be verified") from exc
    require_no_template_paths(paths, blocked)
