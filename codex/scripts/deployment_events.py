"""Verify managed Git and Desktop project event directories."""

import os
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple


class WorktreeFilesystem(NamedTuple):
    physical: Callable[[Path], Path]
    read_regular: Callable[[Path, int], bytes]
    identity: Callable[[Path], tuple[int, int, int, int]]


class WorktreeMarker(NamedTuple):
    path: Path
    lines: list[str]
    gitdir: Path

    @property
    def repository(self):
        return self.gitdir.parent.parent.parent


def within(path, root):
    # Component containment keeps textual matching distinct from resolved aliases.
    return path.parts[:len(root.parts)] == root.parts


def require_no_session_storage(path, retained):
    if any(within(candidate, root) for candidate in (path, path.resolve())
           for root in (*retained, *(item.resolve() for item in retained))):
        raise ValueError('Retained session storage is not an event directory')


def managed_worktree(path, base):
    relative = path.relative_to(base)
    if len(relative.parts) < 2:
        raise ValueError('Managed worktree directory is incomplete')
    return base.joinpath(*relative.parts[:2])


def read_lines(read_regular, path):
    return read_regular(path, 4096).decode().splitlines()


def read_marker(worktree, fs):
    path = worktree / '.git'
    lines = read_lines(fs.read_regular, path)
    if len(lines) != 1 or not lines[0].startswith('gitdir: '):
        raise ValueError('Managed worktree marker is invalid')
    gitdir = fs.physical(Path(lines[0][8:]))
    if gitdir.parent.name != 'worktrees' or gitdir.parent.parent.name != '.git':
        raise ValueError('Managed worktree Git metadata is invalid')
    return WorktreeMarker(path, lines, gitdir)


def source_ancestors(repository, home):
    while repository != home and within(repository, home):
        yield repository
        repository = repository.parent


def owned_metadata_directories(base, worktree, marker, home):
    gitdir = marker.gitdir
    return (base, worktree.parent, worktree, *source_ancestors(marker.repository, home),
            gitdir.parent.parent, gitdir.parent, gitdir)


def watch_metadata_directories(watched, owned_dirs, gitdir, identity):
    for directory in owned_dirs:
        current = identity(directory)
        if current[2] != os.getuid() or current[3] & 0o022:
            raise ValueError('Managed worktree metadata directory is unsafe')
        watched.setdefault(directory, current)
    for directory in (gitdir, *gitdir.parents):
        watched.setdefault(directory, identity(directory))


def verify_metadata(marker, read_regular):
    common_path, backlink_path = marker.gitdir / 'commondir', marker.gitdir / 'gitdir'
    common = read_lines(read_regular, common_path)
    backlink = read_lines(read_regular, backlink_path)
    if common != ['../..'] or backlink != [str(marker.path)]:
        raise ValueError('Managed worktree metadata does not agree')
    if (read_lines(read_regular, marker.path) != marker.lines
            or read_lines(read_regular, common_path) != common
            or read_lines(read_regular, backlink_path) != backlink):
        raise ValueError('Managed worktree metadata changed during admission')


def require_directory(path, physical):
    physical(path)
    if not path.is_dir():
        raise ValueError('Managed worktree directory is unavailable')


def verify_worktree(path, base, home, fs, require_source):
    worktree = managed_worktree(path, base)
    require_directory(path, fs.physical)
    watched = {item: fs.identity(item) for item in (path, *path.parents)}
    marker = read_marker(worktree, fs)
    require_source(marker.repository, path == worktree)
    directories = owned_metadata_directories(base, worktree, marker, home)
    watch_metadata_directories(watched, directories, marker.gitdir, fs.identity)
    verify_metadata(marker, fs.read_regular)
    # Recheck the original identities before returning the admitted directory.
    if any(fs.identity(item) != original for item, original in watched.items()):
        raise ValueError('Managed worktree directory changed during admission')


def source_is_trusted(repository, resolved, roots):
    return any(within(repository, root) and within(resolved, root.resolve()) for root in roots)


def trusted_runtime_roots(projects, path, home, native_only):
    for name, settings in projects.items():
        if not isinstance(settings, dict) or settings.get('trust_level') != 'trusted':
            continue
        if native_only and name != str(path):
            continue
        root = Path(name)
        if root.is_absolute() and not home.is_relative_to(root) and '..' not in root.parts and within(path, root):
            yield root


def verify_runtime_project(path, home, native_only, read_regular, physical, directory_stat):
    config_path = home / '.codex/config.toml'
    original = read_regular(config_path)
    projects = tomllib.loads(original.decode()).get('projects', {})
    if not isinstance(projects, dict):
        raise ValueError('Invalid runtime project registry')
    for root in trusted_runtime_roots(projects, path, home, native_only):
        physical(root)
        watched = {item: directory_stat(item) for item in (path, *path.parents) if within(item, root)}
        if read_regular(config_path) != original or any(
                directory_stat(item) != info for item, info in watched.items()):
            raise ValueError('Runtime project changed during admission')
        return path
    raise ValueError('Event directory is not a trusted project')


def retained_session_roots(data, home):
    return (Path(data['session_evidence_root']), home / '.codex/sessions', home / '.codex/archived_sessions')


def admit_managed_event(value, data, fs, require_path, native_only, require_source):
    home, path = Path(data['home']), Path(value).absolute()
    retained = retained_session_roots(data, home)
    require_no_session_storage(path, retained)
    base = home / '.codex/worktrees'
    if not within(path, base):
        return require_path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('Event directory leaves deployment scope')
    if native_only(path, path.resolve()):
        raise ValueError('Native-only project is not a helper event directory')
    verify_worktree(path, base, home, fs, require_source)
    require_no_session_storage(path, retained)
    return path
