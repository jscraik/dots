"""Inspect the canonical config source and its independent runtime projections."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from importlib import import_module
from pathlib import Path

from migration_scope import deployment_module

try:
    import tomllib
except ModuleNotFoundError:
    tomllib = import_module('tomli')


PathMatcher = Callable[[Path, Path], bool]
ConfigValidator = Callable[[dict[str, object]], list[str]]
DISALLOWED_TRACKED_PROJECTION_PATHS = ('.codex/environments',)


class ProjectionPaths:
    def __init__(self, repo: Path, source: Path, runtime: Path) -> None:
        self.repo = repo
        self.source = source
        self.runtime = runtime


def validate_tracked_projection_paths(tracked_paths: list[str]) -> list[str]:
    """Reject tracked repo-local projection paths that should remain generated."""
    errors: list[str] = []
    for tracked_path in tracked_paths:
        normalized = tracked_path.strip('/')
        for disallowed_path in DISALLOWED_TRACKED_PROJECTION_PATHS:
            if normalized == disallowed_path or normalized.startswith(f'{disallowed_path}/'):
                errors.append(f'{disallowed_path}/ must not be tracked; track codex/environments/ as canonical source and leave repo-local .codex/environments/ as generated projection state')
                break
    return sorted(set(errors))

def _captured_source_paths(deployed) -> tuple[list[str], str | None]:
    try:
        deployed.context()
        source = json.loads(deployed.read_regular(deployed.ROOT / 'codex/.public-source.json'))
        paths = [row['path'] for row in source]
        if not paths or len(paths) != len(set(paths)):
            raise ValueError('Source inventory must be nonempty and unique')
        return paths, None
    except (KeyError, OSError, TypeError, ValueError) as error:
        return [], 'unable to inspect captured public-source inventory: ' + str(error)


def _git_tracked_paths(checkout: Path) -> tuple[list[str], str | None]:
    try:
        result = subprocess.run(['git', '-C', str(checkout), 'ls-files'],
                                check=False, capture_output=True, text=True)
    except OSError as error:
        return [], f'unable to inspect git-tracked files: {error}'
    if result.returncode != 0:
        stderr = result.stderr.strip() or result.stdout.strip()
        return [], f'unable to inspect git-tracked files: {stderr}'
    return result.stdout.splitlines(), None


def tracked_repo_paths(checkout: Path) -> tuple[list[str], str | None]:
    """Use Git, or its captured public-source inventory in a sealed package."""
    deployed = deployment_module()
    return _git_tracked_paths(checkout) if deployed is None else _captured_source_paths(deployed)


def _profile_projection_error(name: str, paths: ProjectionPaths, *, installed: bool,
                              paths_match: PathMatcher) -> str | None:
    path = paths.runtime / f'{name}.config.toml'
    expected = (paths.source / path.name).resolve()
    if not path.exists():
        return f'~/.codex/{path.name} must exist'
    if installed:
        if not _independent_exact_copy(path, expected):
            return f'~/.codex/{path.name} must be an independent exact installed copy'
    elif not path.is_symlink():
        return f'~/.codex/{path.name} must be a symlink to {paths.repo / path.name}'
    elif not paths_match(path.resolve(), expected):
        return f'~/.codex/{path.name} must resolve to {paths.source / path.name} (resolved {path.resolve()})'
    return None


def _independent_exact_copy(path: Path, target: Path) -> bool:
    return (
        not path.is_symlink() and path.is_file() and not path.samefile(target)
        and path.read_bytes() == target.read_bytes()
    )


def validate_profile_projection(profiles: set[str], paths: ProjectionPaths, *,
                                installed: bool, paths_match: PathMatcher) -> list[str]:
    errors = []
    for name in sorted(profiles):
        if error := _profile_projection_error(name, paths, installed=installed, paths_match=paths_match):
            errors.append(error)
    return errors


def _shares_canonical_inode(runtime: Path, canonical: Path) -> bool:
    try:
        return canonical.exists() and runtime.samefile(canonical)
    except OSError:
        return False


def _runtime_toml(runtime: Path) -> tuple[dict[str, object] | None, list[str]]:
    try:
        data = tomllib.loads(runtime.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        return None, [f'~/.codex/config.toml mutable runtime copy must be valid TOML: {exc}']
    if not isinstance(data, dict):
        return None, ['~/.codex/config.toml mutable runtime copy must parse as a TOML table']
    return data, []


def validate_home_config_projection(paths: ProjectionPaths, check: ConfigValidator) -> list[str]:
    """Keep Desktop writes on an independent runtime config inode."""
    path, canonical = paths.runtime / 'config.toml', paths.repo / 'config.toml'
    if not path.exists():
        return ['~/.codex/config.toml must exist as a mutable runtime copy']
    if path.is_symlink():
        return [f'~/.codex/config.toml must be a regular mutable runtime copy, not a symlink; source is {canonical}']
    if not path.is_file():
        return ['~/.codex/config.toml must be a regular mutable runtime copy']
    errors = []
    if _shares_canonical_inode(path, canonical):
        errors.append('~/.codex/config.toml must not share the tracked config.toml inode; project it with strategy=copy-runtime')
    parsed, parse_errors = _runtime_toml(path)
    errors.extend(parse_errors)
    return [*errors, *check(parsed)] if not errors and parsed is not None else errors


def validate_runtime_hooks(paths: ProjectionPaths) -> list[str]:
    path, canonical = paths.runtime / 'hooks.json', paths.source / 'hooks/hooks.json'
    if not path.exists():
        return ['~/.codex/hooks.json must exist']
    if path.is_symlink() or not path.is_file():
        return ['~/.codex/hooks.json must be a regular managed copy, not a symlink']
    if not canonical.is_file():
        return ['Canonical hooks/hooks.json is missing']
    if path.samefile(canonical):
        return ['Runtime hooks must not share the canonical source inode']
    if path.read_bytes() != canonical.read_bytes():
        return ['~/.codex/hooks.json must match canonical hooks/hooks.json']
    return []


def _validate_runtime_agent_contents(path: Path) -> list[str]:
    errors = []
    manifest = path / 'manifest.json'
    if manifest.exists() or manifest.is_symlink():
        errors.append('~/.codex/agents/manifest.json is retired; remove the stale manifest projection')
    roles = sorted(path.rglob('*.toml'))
    if roles:
        preview = ', '.join(str(path) for path in roles[:3])
        if len(roles) > 3:
            preview += ', ...'
        errors.append(f'~/.codex/agents must remain free of named-role TOMLs; found {len(roles)} TOML file(s): {preview}')
    return errors


def validate_runtime_agents(runtime: Path) -> list[str]:
    path = runtime / 'agents'
    if path.exists() and path.is_symlink():
        return ['~/.codex/agents must be a real directory (not a symlink) to avoid duplicate role scans']
    if path.exists() and not path.is_dir():
        return ['~/.codex/agents must be a directory']
    return _validate_runtime_agent_contents(path) if path.is_dir() else []


def projection_source_errors(paths: ProjectionPaths) -> list[str]:
    tracked, error = tracked_repo_paths(paths.repo.parent)
    errors = [error] if error is not None else validate_tracked_projection_paths(tracked)
    if (paths.repo / '.codex/config.toml').exists():
        errors.append('repo-local .codex/config.toml is deprecated and must not exist; use the tracked codex/config.toml source and its isolated ~/.codex/config.toml runtime copy')
    return errors
