"""Apply per-operation grants to managed Git worktrees and their receipts."""

import functools
import re
import subprocess
import sys
import tomllib
import hashlib
from datetime import date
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
    native: Callable
    physical: Callable

    def binding(self, worktree, data, grant, *, create_readiness=False, **access):
        root = Path(worktree)
        if not root.is_relative_to(Path(data['home']) / '.codex/worktrees'):
            return None
        self.path(root, root, data=data, create_readiness=create_readiness, **access)
        marker = self.read(root / '.git').decode()
        gitdir = Path((marker.strip() if create_readiness else marker.splitlines()[0])[8:])
        repository = gitdir.parent.parent.parent
        selected = exact_project(grant, repository)
        if selected:
            return selected['repository']
        if self.native(repository, repository.resolve(), data):
            return self.desktop_binding(repository, root, data, hosted=access.get('hosted_readiness', False))
        return None

    def _github_origin(self, repository, root, *, hosted):
        _require_git_checkout(repository, root, self.read)
        config = self.physical(repository / '.git/config')
        original = self.read(config)
        url = _origin_line(root, 'config', '--file', str(config), '--no-includes', '--get-all', 'remote.origin.url')
        match = re.fullmatch(r'(?:https://github\.com/|git@github\.com:)([\w.-]+)/([\w.-]+?)(?:\.git)?', url, re.ASCII)
        if not match or match[1] in {'.', '..'} or not _checkout_matches(repository.name, match.groups(), hosted):
            raise ValueError('Readiness requires a matching GitHub repository')
        if (url != _origin_line(root, 'remote', 'get-url', '--all', 'origin')
                or url != _origin_line(root, 'remote', 'get-url', '--push', '--all', 'origin')
                or original != self.read(config)):
            raise ValueError('Readiness origin changed or disagrees with the source')
        return '/'.join(match.groups())

    def desktop_binding(self, repository, root, data, *, hosted=False):
        home = Path(data['home'])
        if (data['mode'] != 'machine' or root.name != repository.name or repository != repository.resolve()
                or not self.native(repository, repository.resolve(), data)):
            raise ValueError('Readiness requires a trusted Desktop checkout')
        self.require_desktop_worktree_source(repository, root, home)
        return self._github_origin(repository, root, hosted=hosted)

    def require_desktop_worktree_source(self, repository, worktree, home):
        """Require explicit Desktop trust for the physical source of a linked checkout."""
        config = home / '.codex/config.toml'
        original = self.read(config)
        projects = tomllib.loads(original.decode()).get('projects', {})
        if not isinstance(projects, dict) or not trusted_desktop_checkout(repository, repository, home, self.physical):
            raise ValueError('Managed worktree source is not a Desktop checkout')
        if not desktop_source_trusted(repository, projects, home, self.physical):
            raise ValueError('Managed worktree lacks Desktop trust')
        if not self.events.desktop_project_record_allows(worktree, worktree, projects):
            raise ValueError('Managed worktree lacks Desktop trust')
        if self.read(config) != original:
            raise ValueError('Runtime project changed during admission')

    def desktop_test_wrapper(self, admit, cwd, data):
        """Bind the reviewed Desktop test runner to an admitted Dots checkout."""
        home, root = Path(data['home']), Path(cwd)
        if data['mode'] != 'machine' or root.name != 'dots':
            return False
        if root.parent.parent == home / '.codex/worktrees':
            admit(root, data=data, desktop_event=True)
            source = Path(self.read(root / '.git', 4096).decode().strip()[8:]).parent.parent.parent
        else:
            source = root
        if source not in (home / 'dev/dots', home / 'Dev/dots'):
            return False
        self.require_desktop_worktree_source(source, root, home)
        raw = self.read(root / 'scripts/test-app-codex.sh', 16384)
        return hashlib.sha256(raw).hexdigest() == 'c0613b0bb6ad743018cbbb276dfd5e11f18bdc8507947c85f5d8acfc9bac4a3e'

    def admit_source(self, worktree, data, readiness, desktop_event, repository, *, hosted=False):
        if readiness:
            self.desktop_binding(repository, worktree, data, hosted=hosted)
            return
        if (not desktop_event or data['mode'] != 'machine' or repository != repository.resolve()
                or repository.name != worktree.name):
            raise ValueError('Managed worktree source is not a trusted project')
        self.require_desktop_worktree_source(repository, worktree, Path(data['home']))

    def snapshot(self, repository, data, **access):
        root = Path(repository).absolute()
        if not root.is_relative_to(Path(data['home']) / '.codex/worktrees'):
            return None
        verify = functools.partial(self.path, root, root, data=data, **access)
        verify()
        result = self.events.snapshot_repository_identity(root, self.read, self.identity)
        if any(access.values()):
            gitdir = Path(result[1].decode().splitlines()[0][8:])
            result += (hashlib.sha256(self.read(gitdir.parent.parent / 'config')).digest(),)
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


def _checkout_matches(name, origin, hosted):
    if name == origin[1]:
        return True
    return hosted and (name, origin) in (
        ('rockithub', ('brAInwav-io', 'RockitHub')),
        ('rsearch', ('jscraik', 'rSearch')),
    )


def hosted_project(project):
    if not isinstance(project, dict):
        raise ValueError('Hosted readiness requires one checkout')
    return project


def readiness_entries(value, key):
    if not isinstance(value, list):
        return [value]
    if not value or key not in {'create_readiness_project', 'body_repair_project'}:
        raise ValueError('Only create readiness and body repair accept a nonempty list')
    paths = [entry.get('path') for entry in value if type(entry) is dict]
    if len(paths) != len(value) or not all(type(path) is str for path in paths) or len(set(paths)) != len(paths):
        raise ValueError('Readiness grants require distinct checkout paths')
    return value


def exact_project(grant, repository):
    entries = grant if isinstance(grant, list) else [grant]
    matches = [row for row in entries if row.get('path') == str(repository)]
    if len(matches) > 1:
        raise ValueError('Ambiguous readiness grant')
    return matches[0] if matches else {}


def require_managed_source(repository, is_root, data, grant, policy, trusted_roots, helper_roots, native_only, matches, desktop):
    home = Path(data['home'])
    trusted = [root for root in helper_roots(policy, data)
               if root != home and not root.is_relative_to(home / '.codex')]
    resolved = repository.resolve()
    selected_grant = exact_project(grant(), repository)
    exact_grant = (is_root and repository == resolved and str(repository) == selected_grant.get('path')
                   and matches(repository, resolved, (root for root in trusted_roots(policy) if root != home)))
    if not exact_grant and (native_only(repository, resolved, data) or not matches(repository, resolved, trusted)):
        if not is_root or not native_only(repository, resolved, data):
            raise ValueError('Managed worktree source is not a trusted project')
        desktop(repository)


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
            return (physical(workspace).samefile(physical(registered_workspace))
                    and physical(path).samefile(physical(root)))
    return False


def runtime_event_directory(value, data, hook_cwd, desktop_cwd, physical, native_only_path, hook_event_directory,
                            events, read_regular, directory_stat, checkout):
    home = Path(data['home'])
    requested = Path(value).absolute()
    path = physical(requested)
    native_only = native_only_path(requested, path, data)
    explicit = native_only and hook_cwd and str(path) == hook_event_directory(data)
    workspace = native_only and hook_cwd and not explicit and stop_workspace(path, data)
    if native_only and not (desktop_cwd or explicit or workspace):
        raise ValueError('Native-only project is not a helper event directory')
    require_workspace_event_path(path, data)
    admitted = events.verify_runtime_project(
        path, home, native_only, read_regular, physical, directory_stat, desktop_cwd, explicit or workspace, checkout)
    return require_stop_event_directory(admitted, data, physical) if workspace else admitted


def _origin_line(root, *args):
    result = subprocess.run(['/usr/bin/git', '-C', str(root), *args], timeout=10,
                            capture_output=True, check=False, text=True)
    lines = result.stdout.splitlines()
    if result.returncode or len(lines) != 1:
        raise ValueError('Readiness requires one origin')
    return lines[0]


def _require_git_checkout(repository, root, read_regular):
    overrides = {'GH_HOST', 'GH_REPO', 'GIT_DIR', 'GIT_COMMON_DIR', 'GIT_WORK_TREE',
                 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES',
                 'GIT_NAMESPACE', 'GIT_CONFIG', 'GIT_CONFIG_COUNT', 'GIT_CONFIG_PARAMETERS'}
    if overrides.intersection(os.environ):
        raise ValueError('Readiness requires the checkout without Git overrides')
    marker = read_regular(root / '.git', 4096).decode().splitlines()
    gitdir = _origin_line(root, 'rev-parse', '--absolute-git-dir')
    if (marker != ['gitdir: ' + gitdir] or Path(gitdir).parent.parent != repository / '.git'
            or _origin_line(root, 'rev-parse', '--show-toplevel') != str(root)
            or _origin_line(root, 'rev-parse', '--path-format=absolute', '--git-common-dir') != str(repository / '.git')):
        raise ValueError('Git selected a different checkout')


def desktop_source_trusted(repository, projects, home, physical):
    """Only the two literal workspace spellings can share a checkout grant."""
    suffix = repository.relative_to(home).parts[1:]
    matches = []
    for parent in ('dev', 'Dev'):
        source = home.joinpath(parent, *suffix)
        for name, entry in projects.items():
            if Path(name) == source and trusted_desktop_checkout(repository, source, home, physical):
                matches.append(isinstance(entry, dict) and entry.get('trust_level') == 'trusted')
    return bool(matches) and all(matches)


def stop_workspace(path, data):
    root = Path(data['home']) / 'Documents/Codex'
    parts = path.relative_to(root).parts if path.is_relative_to(root) else ()
    if (data['mode'] != 'machine' or sys.platform != 'darwin' or len(parts) != 2
            or '..' in parts or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', parts[0])):
        return False
    try:
        date.fromisoformat(parts[0])
    except ValueError:
        return False
    return True


def require_stop_event_directory(path, data, physical):
    require_workspace_event_path(path, data)
    directories = (path.parent.parent, path.parent, path)
    watched = {directory: trusted_project_event_stat(directory, physical) for directory in directories}
    if any(trusted_project_event_stat(directory, physical) != info for directory, info in watched.items()):
        raise ValueError('Desktop Stop directory changed during admission')
    return path
