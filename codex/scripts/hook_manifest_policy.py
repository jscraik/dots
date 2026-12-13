"""Validate core hook definitions and the bounded Braid overlay."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shlex
import stat
from pathlib import Path


BRAID_STORE_PREFIX = 'braid-'


_BASH = '^Bash$'
_EDITS = '^(apply_patch|Edit|Write)$'
_COMPACT = '^(manual|auto)$'

# Group boundaries are part of the dispatch contract, even when handlers recur.
_GUARDS = {
    'PreToolUse': ((_BASH, (('pre-tool-use-dispatch.sh', 130),)), (_EDITS, (('pre-tool-use-guard.sh', 10),))),
    'PostToolUse': tuple((matcher, (('post-tool-use-review.sh', 10),)) for matcher in (_BASH, _EDITS)),
    'PermissionRequest': tuple((matcher, (('permission-request-guard.sh', 10),)) for matcher in (_BASH, _EDITS)),
    'SessionStart': (('^(startup|resume|clear)$', (('session-start.sh', 10),)),),
    'PreCompact': ((_COMPACT, (('pre-compact-guard.sh', 5),)),),
    'PostCompact': ((_COMPACT, (('post-compact-recorder.sh', 5),)),),
    'SubagentStart': ((None, (('subagent-start.sh', 10),)),),
    'SubagentStop': ((None, (('subagent-stop.sh', 10),)),),
    'UserPromptSubmit': ((None, (('user-prompt-submit.sh', 10), ('lifeos-codex.sh', 10))),),
    'Stop': ((None, (('stop-guard.sh', 10),)),),
}


def _guard_group(matcher: str | None, handlers: tuple[tuple[str, int], ...]) -> dict:
    group = {'hooks': [
        {'type': 'command', 'command': f'/bin/bash -p ~/.codex/hooks/{script}', 'timeout': timeout}
        for script, timeout in handlers
    ]}
    if matcher is not None:
        group['matcher'] = matcher
    return group


def guard_manifest() -> dict:
    """Keep executable registrations and dispatch grouping explicit."""
    return {'hooks': {
        event: [_guard_group(matcher, handlers) for matcher, handlers in groups]
        for event, groups in _GUARDS.items()
    }}


def unique_keys(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'duplicate JSON key: {key}')
        result[key] = value
    return result


def _command_tokens(command: str) -> list[str]:
    try:
        return shlex.split(command)
    except ValueError:
        return []


def command_launcher(command: str) -> str | None:
    """Return the first literal shell token."""
    tokens = _command_tokens(command)
    return tokens[0] if tokens else None


def _braid_binding(command: str, store: Path) -> tuple[Path, str] | None:
    tokens = _command_tokens(command)
    if len(tokens) < 3 or tokens[1:3] != ['hook', 'codex']:
        return None
    launcher = Path(tokens[0])
    try:
        relative = launcher.relative_to(store)
    except ValueError:
        return None
    if len(relative.parts) != 2 or relative.name != 'braid' or not relative.parts[0].startswith(BRAID_STORE_PREFIX):
        return None
    digest = relative.parts[0].removeprefix(BRAID_STORE_PREFIX)
    if len(digest) == 64 and all(char in '0123456789abcdef' for char in digest):
        return launcher, digest
    return None


def braid_launcher(payload: dict, home: Path) -> tuple[Path, str] | None:
    """Find the single content address the generated hooks share."""
    store = home / '.codex/hooks'
    launchers = {
        binding
        for groups in payload['hooks'].values()
        for group in groups
        for hook in group['hooks']
        if (binding := _braid_binding(hook.get('command', ''), store)) is not None
    }
    if len(launchers) > 1:
        raise ValueError('Braid hook definitions must use one content address')
    return next(iter(launchers)) if launchers else None


def _sealed_braid(info: os.stat_result, ceiling: int) -> bool:
    return (
        stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
        and not info.st_mode & 0o222 and bool(info.st_mode & stat.S_IXUSR)
        and info.st_size <= ceiling
    )


def _braid_generation(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_uid, info.st_size, info.st_mtime_ns)


def _read_sealed_braid(fd: int, ceiling: int) -> bytes:
    before = os.fstat(fd)
    if not _sealed_braid(before, ceiling):
        raise ValueError('Managed Braid must be an owned, sealed, unshared executable')
    with os.fdopen(fd, 'rb', closefd=False) as stream:
        raw = stream.read(ceiling + 1)
    after = os.fstat(fd)
    if len(raw) > ceiling or _braid_generation(before) != _braid_generation(after):
        raise ValueError('Managed Braid changed while it was validated')
    return raw


def validate_braid_copy(source: Path, digest: str, ceiling: int) -> None:
    """Verify the stored name binds to stable, sealed executable bytes."""
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        raw = _read_sealed_braid(fd, ceiling)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError('Managed Braid bytes do not match the hook command')
    finally:
        os.close(fd)


def _expected_braid_groups(launcher: Path) -> dict:
    command = shlex.quote(str(launcher)) + ' hook codex'
    capture = {'type': 'command', 'command': command + ' --capture'}
    inject = {'type': 'command', 'command': command + ' --inject', 'additionalContextLimit': 2500}
    asynchronous = {**capture, 'async': True}
    return {
        'Interrupt': {'hooks': [capture]},
        'SessionEnd': {'matcher': 'other', 'hooks': [capture]},
        'SessionStart': {'matcher': 'startup|resume|clear|compact', 'hooks': [inject, capture]},
        **{event: {'hooks': [asynchronous]} for event in (
            'PermissionRequest', 'PostCompact', 'PostToolUse', 'PreCompact', 'PreToolUse')},
        **{event: {'hooks': [inject, capture]} for event in ('SubagentStart', 'UserPromptSubmit')},
        **{event: {'hooks': [capture]} for event in ('Stop', 'SubagentStop')},
    }


def _retain_guard_groups(groups: list[dict], launcher: str, event: str,
                         expected: dict, found: set[str]) -> list[dict]:
    retained = []
    for group in groups:
        if not any(command_launcher(hook.get('command', '')) == launcher for hook in group['hooks']):
            retained.append(group)
            continue
        if event in found or json.dumps(group, sort_keys=True) != json.dumps(expected.get(event), sort_keys=True):
            raise ValueError(f'unexpected Braid hook definition for {event}')
        found.add(event)
    return retained


def remove_braid_groups(payload: dict, launcher: Path) -> tuple[dict, set[str]]:
    result = copy.deepcopy(payload)
    expected = _expected_braid_groups(launcher)
    found: set[str] = set()
    for event, groups in list(result['hooks'].items()):
        remaining = _retain_guard_groups(groups, str(launcher), event, expected, found)
        if remaining:
            result['hooks'][event] = remaining
        else:
            del result['hooks'][event]
    if found and found != set(expected):
        raise ValueError('Braid hook event coverage is incomplete')
    return result, found


def _validate_hook_group(group: object) -> None:
    if not isinstance(group, dict) or not isinstance(group.get('hooks'), list) or not group['hooks']:
        raise ValueError('hook groups must contain commands')
    for hook in group['hooks']:
        if not isinstance(hook, dict) or hook.get('type') != 'command':
            raise ValueError('hook must be a nonempty command')
        command = hook.get('command')
        if not isinstance(command, str) or not command.strip():
            raise ValueError('hook must be a nonempty command')


def validate_hook_structure(payload: object) -> None:
    if not isinstance(payload, dict) or not isinstance(payload.get('hooks'), dict):
        raise TypeError('canonical hooks must contain a hooks object')
    if not payload['hooks']:
        raise ValueError('canonical hooks must not be empty')
    for groups in payload['hooks'].values():
        if not isinstance(groups, list) or not groups:
            raise ValueError('hook events must contain nonempty groups')
        for group in groups:
            _validate_hook_group(group)
