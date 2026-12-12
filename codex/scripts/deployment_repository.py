"""Apply per-operation grants to managed Git worktrees and their receipts."""

import functools
import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple


class Repository(NamedTuple):
    path: Callable
    read: Callable
    events: object
    identity: Callable
    check: Callable
    publish: Callable

    def binding(self, worktree, data, grant, *, create_readiness=False, **access):
        root = Path(worktree)
        if not grant or not root.is_relative_to(Path(data['home']) / '.codex/worktrees'):
            return None
        self.path(root, root, data=data, create_readiness=create_readiness, **access)
        marker = self.read(root / '.git').decode()
        gitdir = Path((marker.strip() if create_readiness else marker.splitlines()[0])[8:])
        return grant['repository'] if str(gitdir.parent.parent.parent) == grant['path'] else None

    def snapshot(self, repository, data, **access):
        root = Path(repository).absolute()
        if not root.is_relative_to(Path(data['home']) / '.codex/worktrees'):
            return None
        verify = functools.partial(self.path, root, root, data=data, **access)
        verify()
        result = self.events.snapshot_repository_identity(root, self.read, self.identity)
        verify()
        return result

    def receipt(self, repository, fallback, data, *, create_readiness=False, hosted_readiness=False):
        root = Path(repository).absolute()
        if not root.is_relative_to(Path(data['home']) / '.codex/worktrees'):
            return fallback
        verify = functools.partial(self.path, root, data=data, create_readiness=create_readiness,
                                   hosted_readiness=hosted_readiness)
        verify(root)
        receipt = self.events.ignored_receipt_destination(root)
        verify(receipt, output=True)
        return receipt

    def recheck(self, root, path, data, expected_identity, access):
        self.path(root, path, output=True, data=data, **access)
        if expected_identity is not None:
            self.check(root, expected_identity, **access)

    def write(self, repository, value, raw, data, expected_identity, *, create_readiness=False, hosted_readiness=False):
        access = dict(create_readiness=create_readiness, hosted_readiness=hosted_readiness)
        path = self.path(repository, value, output=True, data=data, **access)
        root = Path(repository).absolute()
        if not root.is_relative_to(Path(data['home']) / '.codex/worktrees'):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            return
        recheck = functools.partial(self.recheck, root, path, data, expected_identity, access)
        self.publish(path, raw, recheck)


def require_managed_source(repository, is_root, data, grant, policy, trusted_roots, helper_roots, native_only, matches):
    home = Path(data['home'])
    trusted = [root for root in helper_roots(policy, data)
               if root != home and not root.is_relative_to(home / '.codex')]
    resolved = repository.resolve()
    selected_grant = grant()
    exact_grant = (is_root and repository == resolved and str(repository) == selected_grant.get('path')
                   and matches(repository, resolved, (root for root in trusted_roots(policy) if root != home)))
    if not exact_grant and (native_only(repository, resolved, data) or not matches(repository, resolved, trusted)):
        raise ValueError('Managed worktree source is not a trusted project')


def require_workspace_event_path(path, data):
    home = Path(data['home'])
    protected = (home / '.codex', home / '.config', home / '.ssh', home / '.aws',
                 home / 'Library', Path(data['state_dir']), Path(data['session_evidence_root']))
    if any(path.is_relative_to(root.resolve()) for root in protected):
        raise ValueError('Private runtime storage is not a project directory')


def trusted_project_event_stat(path, physical):
    info = physical(path).stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError('Unsafe runtime project directory')
    return info


def trusted_desktop_checkout(path, root, home, physical):
    """Match an explicit checkout record across the historical Dev spelling."""
    dev, legacy_dev = home / 'dev', home / 'Dev'
    for workspace, registered_workspace in ((dev, legacy_dev), (legacy_dev, dev)):
        if path == workspace or not path.is_relative_to(workspace):
            continue
        if path == root:
            return True
        if root == registered_workspace / path.relative_to(workspace) and root.exists():
            return physical(workspace).samefile(physical(registered_workspace))
    return False


def runtime_event_directory(value, data, hook_cwd, desktop_cwd, physical, native_only_path, hook_event_directory,
                            events, read_regular, directory_stat, checkout):
    home = Path(data['home'])
    requested = Path(value).absolute()
    path = physical(requested)
    native_only = native_only_path(requested, path, data)
    exact_grant = native_only and hook_cwd and str(path) == hook_event_directory(data)
    if native_only and not (desktop_cwd or exact_grant):
        raise ValueError('Native-only project is not a helper event directory')
    require_workspace_event_path(path, data)
    return events.verify_runtime_project(
        path, home, native_only, read_regular, physical, directory_stat, desktop_cwd, exact_grant, checkout)
