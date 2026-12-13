"""Verify project event directories and resources in managed Git worktrees."""

import os
import stat
import subprocess
import tomllib
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import NamedTuple


def ignored_receipt_destination(root):
    """Keep generated readiness evidence out of a worktree's tracked files."""
    receipt = root / '.tmp/pr-readiness.v1.json'
    ignored = subprocess.run(['git', '-C', str(root), 'check-ignore', '--quiet',
                              str(receipt)], check=False, capture_output=True)
    if ignored.returncode != 0:
        raise ValueError('Managed receipt destination requires a Git ignore rule or local info/exclude entry')
    receipt.parent.mkdir(mode=0o700, exist_ok=True)
    return receipt


def admit_readiness_resource(root, path, base, output, data, admit, protected_root, physical, native_only):
    """Recheck Git metadata around the resource check to catch a changed worktree."""
    if output and (path.parent != root / '.tmp' or path.suffix != '.json'):
        raise ValueError('Managed readiness receipts require an existing .tmp JSON destination')
    if len(root.relative_to(base).parts) != 2:
        raise ValueError('Readiness requires an exact managed repository root') from None
    admit()
    require_readiness_path(path, root, output, data, protected_root, physical)
    admit()
    if native_only(path, path.resolve(), data):
        raise ValueError('Readiness resource leaves the deployment policy scope: native-only project')
    return path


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


def desktop_project_record_allows(path, root, projects):
    """Give exact registrations precedence over the legacy case fallback."""
    exact = [settings for name, settings in projects.items() if Path(name) == path]
    if not exact:
        return True
    return root == path and all(
        isinstance(settings, dict) and settings.get('trust_level') == 'trusted'
        for settings in exact
    )


def trusted_runtime_roots(projects, path, home, native_only, desktop_cwd, exact_grant, trusted_desktop_checkout):
    for name, settings in projects.items():
        if not isinstance(settings, dict) or settings.get('trust_level') != 'trusted':
            continue
        root = Path(name)
        if not root.is_absolute() or home.is_relative_to(root) or '..' in root.parts:
            continue
        if not native_only:
            if within(path, root):
                yield root
        elif desktop_project_record_allows(path, root, projects):
            if (desktop_cwd and trusted_desktop_checkout(path, root, home)) or (exact_grant and root == path):
                yield path


def verify_runtime_project(path, home, native_only, read_regular, physical, directory_stat, desktop_cwd, exact_grant,
                           trusted_desktop_checkout):
    config_path = home / '.codex/config.toml'
    original = read_regular(config_path)
    projects = tomllib.loads(original.decode()).get('projects', {})
    if not isinstance(projects, dict):
        raise ValueError('Invalid runtime project registry')
    for root in trusted_runtime_roots(projects, path, home, native_only, desktop_cwd, exact_grant, trusted_desktop_checkout):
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


class EventResources(NamedTuple):
    checked: Callable
    path: Callable
    directory: Callable


EVENT_OUTPUT_VARIABLES = {
    'CODEX_HOOK_USAGE_ROOT', 'CODEX_COMPACT_HOOK_LOG', 'CODEX_SUBAGENT_HOOK_LOG',
    'CODEX_HOOK_BYPASS_LOG', 'CODEX_RUNTIME_CARD_PATH',
}


def require_matching_tool_directories(first, second):
    if not first.samefile(second):
        raise ValueError('Tool working directories disagree')


def require_tool_directories(tool_input, data, resources, desktop_cwd):
    if not isinstance(tool_input, dict):
        return
    directories = []
    for name in ('cwd', 'workdir'):
        if tool_input.get(name):
            directory = resources.checked('event', 'tool_input.' + name, resources.directory,
                                          Path(tool_input[name]).expanduser(), data=data, desktop_cwd=desktop_cwd)
            directories.append(directory)
    if desktop_cwd and len(directories) == 2:
        resources.checked('event', 'tool_input.workdir', require_matching_tool_directories, *directories)


def require_event_inputs(event, data, resources, cwd_scope):
    if not isinstance(event, dict):
        raise TypeError('Hook event must be an object')
    if event.get('cwd'):
        resources.checked('event', 'cwd', resources.directory,
                          Path(event['cwd']).expanduser(), data=data, hook_cwd=True,
                          stop_event=cwd_scope == '--stop-cwd' and event.get('hook_event_name') == 'Stop',
                          desktop_cwd=cwd_scope in {'--prompt-cwd', '--pre-tool-cwd', '--stop-cwd'})
    if event.get('transcript_path'):
        resources.checked('event', 'transcript_path', resources.path, Path(event['transcript_path']).expanduser(), data=data)
    require_tool_directories(event.get('tool_input'), data, resources, cwd_scope == '--pre-tool-cwd')
    card = event.get('runtime_card')
    if isinstance(card, dict) and card.get('path'):
        resources.checked('event', 'runtime_card.path', resources.path,
                          Path(card['path']).expanduser(), data=data)


def event_environment_path(name, value, mode, native_metadata):
    if mode == 'machine' and name in native_metadata:
        return False
    return (name.startswith(('CODEX_', 'DOTS_')) and value.startswith('/')
            and name not in {'CODEX_VALIDATION_PYTHON', 'CODEX_VALIDATION_UV_PYTHON'})


def event_environment_field(name, fields):
    if name in fields:
        return name
    return 'other_CODEX_path' if name.startswith('CODEX_') else 'other_DOTS_path'


def require_environment_paths(environment, data, resources, fields, native_metadata, admitted_outputs):
    for name, value in environment.items():
        if not event_environment_path(name, value, data['mode'], native_metadata):
            continue
        field = event_environment_field(name, fields)
        for item in value.split(os.pathsep):
            resources.checked('environment', field, resources.path, Path(item), data=data,
                              output=name in EVENT_OUTPUT_VARIABLES, _resolved_outputs=admitted_outputs)


def cached_resolution(path, cache):
    if path not in cache:
        cache[path] = path.resolve()
    return cache[path]


def require_output_tree(relative, home, data, resources, resolve_root, admitted_outputs):
    root = resources.checked('outputs', relative, resources.path, home / relative, data=data, output=True,
                             _resolved_outputs=admitted_outputs)
    if root.exists():
        for child in root.rglob('*'):
            resources.checked('outputs', relative, resources.path, child, data=data, output=True,
                              _root_resolver=resolve_root, _resolved_outputs=admitted_outputs)


def require_output_paths(data, resources, admitted_outputs):
    # Traverse only the managed output trees. Auth and session stores stay local.
    home = Path(data['home'])
    resolved_roots = {}
    resolve_root = partial(cached_resolution, cache=resolved_roots)
    for relative in ('.codex/state', '.codex/usage-data', '.codex/.tmp'):
        require_output_tree(relative, home, data, resources, resolve_root, admitted_outputs)
    return home, resolved_roots


def require_readiness_leaf(path, output):
    if path.is_symlink():
        raise ValueError('Readiness resource cannot be a symlink')
    if output and os.path.lexists(path):
        leaf = path.lstat()
        if (not stat.S_ISREG(leaf.st_mode) or leaf.st_nlink != 1
                or leaf.st_uid != os.getuid() or stat.S_IMODE(leaf.st_mode) & 0o022):
            raise ValueError('Readiness receipt destination is unsafe')


def readiness_retained_paths(data, package):
    home = Path(data['home'])
    names = ('sessions', 'archived_sessions', 'auth.json', '.env', 'plugins', 'browser',
             'pets', 'automations', 'state.db', 'sqlite', 'session_index.json')
    return (Path(data['session_evidence_root']), package, Path(data['state_dir']),
            *(home / '.codex' / name for name in names))


def require_readiness_parent(path, root, physical):
    parent = path if path.exists() else path.parent
    physical(parent)
    if not parent.exists() or not within(parent.resolve(), root):
        raise ValueError('Readiness resource parent is unavailable')
    if path.exists() and path.is_file() and path.stat().st_nlink != 1:
        raise ValueError('Readiness resource shares an inode')


def require_readiness_path(path, root, output, data, package, physical):
    require_readiness_leaf(path, output)
    if '..' in path.parts or not within(path, root):
        raise ValueError('Readiness resource leaves its repository')
    if any(within(path.resolve(), item.resolve()) for item in readiness_retained_paths(data, package)):
        raise ValueError('Readiness cannot use retained or installed resources')
    if path != root and path.relative_to(root).parts[0] == '.git':
        raise ValueError('Readiness resources cannot use Git administration')
    require_readiness_parent(path, root, physical)


def snapshot_repository_identity(root, read_regular, directory_identity):
    marker = read_regular(root / '.git')
    gitdir = Path(marker.decode().splitlines()[0][8:])
    paths = dict.fromkeys((root, *root.parents, gitdir, *gitdir.parents))
    return (tuple((str(path), directory_identity(path)) for path in paths),
            marker, read_regular(gitdir / 'commondir'), read_regular(gitdir / 'gitdir'))
