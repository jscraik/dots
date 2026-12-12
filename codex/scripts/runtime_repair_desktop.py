"""Runtime configuration repair desktop."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re

# Each invocation uses its own checked runtime and policy bindings.
api = None


def _has_legacy_pinned_cua(config: dict[str, object]) -> bool:
    """Recognize only the full historical launcher, never a partial match."""
    servers = config.get('mcp_servers')
    server = servers.get('cua_repl') if isinstance(servers, dict) else None
    if not isinstance(server, dict):
        return False
    try:
        serialized = json.dumps(server, sort_keys=True, separators=(',', ':'))
    except (TypeError, ValueError):
        return False
    return hashlib.sha256(serialized.encode('utf-8')).hexdigest() == api.LEGACY_PINNED_CUA_SHA256

def _has_retired_notify(config: dict[str, object]) -> bool:
    """Identify the already-retired client notifier without claiming MCP ownership."""
    notify = config.get('notify')
    return isinstance(notify, list) and any(isinstance(part, str) and 'SkyComputerUseClient' in part for part in notify)

def _remove_retired_notify(text: str) -> tuple[str, bool, str | None]:
    """Remove a root assignment only after parsed proof preserves every other field."""
    config, error = api._loads_toml(text)
    if config is None:
        return (text, False, f'notify cleanup cannot parse config: {error}')
    if not _has_retired_notify(config):
        return (text, False, None)
    candidate = _without_root_assignment(text, config, 'notify')
    if candidate is not None:
        return (candidate, True, None)
    return (text, False, 'cannot safely remove retired root notify assignment')


def _without_root_assignment(text: str, config: dict[str, object], key: str) -> str | None:
    expected = dict(config)
    del expected[key]
    lines = text.splitlines(keepends=True)
    assignment = re.compile(rf"""^[ \t]*(?:{key}|"{key}"|'{key}')[ \t]*=""")
    for start, line in enumerate(lines):
        if not assignment.match(line):
            continue
        for end in range(start + 1, len(lines) + 1):
            candidate = ''.join(lines[:start] + lines[end:])
            parsed, _ = api._loads_toml(candidate)
            if _same_toml_values(parsed, expected):
                return candidate
    return None

def _same_toml_values(left: object, right: object) -> bool:
    """Compare parsed state without Python's bool/int or int/float coercion."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all((_same_toml_values(value, right[key]) for key, value in left.items()))
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all((_same_toml_values(a, b) for a, b in zip(left, right)))
    if isinstance(left, float) and math.isnan(left) and math.isnan(right):
        return True
    return left == right

def _without_desktop_owned_plugins(config: dict[str, object]) -> dict[str, object]:
    """Compare repository settings without Desktop's Computer Use consent."""
    result = copy.deepcopy(config)
    plugins = result.get('plugins')
    if isinstance(plugins, dict):
        for plugin_id in api.DESKTOP_OWNED_PLUGIN_IDS:
            plugins.pop(plugin_id, None)
        if not plugins:
            result.pop('plugins')
    return result

def _with_desktop_presentation(canonical_text: str, runtime: dict[str, object]) -> tuple[str | None, str | None]:
    """Preserve validated preferences, including absence meaning model default."""
    for key in api.DESKTOP_PRESENTATION_VALUES:
        if key in runtime:
            canonical_text, _, error = api._ensure_managed_assignment(canonical_text, key, runtime[key])
            if error:
                return (None, error)
            continue
        parsed, _ = api._loads_toml(canonical_text)
        assert parsed is not None
        if key in parsed:
            canonical_text = _without_root_assignment(canonical_text, parsed, key)
            if canonical_text is None:
                return (None, f'cannot preserve default for {key} without changing policy')
    return (canonical_text, None)


def _owned_plugins(config: dict[str, object]) -> dict[str, object]:
    runtime_plugins = config.get('plugins')
    if not isinstance(runtime_plugins, dict):
        return {}
    return {plugin_id: runtime_plugins[plugin_id] for plugin_id in api.DESKTOP_OWNED_PLUGIN_IDS if plugin_id in runtime_plugins}


def _policy_values(config: dict[str, object]) -> dict[str, object]:
    result = _without_desktop_owned_plugins(config)
    for key in api.DESKTOP_PRESENTATION_VALUES:
        result.pop(key, None)
    return result


def _runtime_matches_canonical_policy(runtime_text: str, canonical_text: str) -> bool:
    runtime, _ = api._loads_toml(runtime_text)
    canonical, _ = api._loads_toml(canonical_text)
    if (runtime is None or canonical is None or api._DESKTOP_COMPATIBILITY.invalid_presentation(runtime)
            or api._DESKTOP_COMPATIBILITY.invalid_presentation(canonical)
            or api.computer_use_plugin_preservation_errors(runtime)):
        return False
    if _owned_plugins(canonical) or not _same_toml_values(_policy_values(runtime), _policy_values(canonical)):
        return False
    if _owned_plugins(runtime):
        _, preservation_error = _canonical_with_desktop_plugins(canonical_text, runtime_text)
        return preservation_error is None
    return True


def _canonical_with_desktop_plugins(canonical_text: str, runtime_text: str) -> tuple[str | None, str | None]:
    """Preserve Desktop consent and presentation on a canonical policy snapshot."""
    runtime, runtime_error = api._loads_toml(runtime_text)
    canonical, canonical_error = api._loads_toml(canonical_text)
    if runtime is None or canonical is None:
        return (None, runtime_error or canonical_error or 'invalid TOML')
    if isinstance(runtime.get('hooks'), dict) and 'state' in runtime['hooks']:
        return (None, 'native hook consent requires an explicit installation-bound preservation review')
    if api._DESKTOP_COMPATIBILITY.invalid_presentation(runtime) or api._DESKTOP_COMPATIBILITY.invalid_presentation(canonical):
        return (None, 'invalid Desktop presentation preference')
    plugin_errors = api.computer_use_plugin_preservation_errors(runtime)
    if plugin_errors:
        return (None, '; '.join(plugin_errors))
    return _preserve_preferences(canonical_text, runtime_text, runtime)


def _preserve_preferences(canonical_text, runtime_text, runtime) -> tuple[str | None, str | None]:
    canonical_text, preference_error = _with_desktop_presentation(canonical_text, runtime)
    if canonical_text is None:
        return (None, preference_error)
    canonical, _ = api._loads_toml(canonical_text)
    assert canonical is not None
    canonical_plugins = canonical.get('plugins', {})
    if not isinstance(canonical_plugins, dict):
        return (None, 'canonical plugins must be a TOML table')
    owned = _owned_plugins(runtime)
    if any(plugin_id in canonical_plugins for plugin_id in api.DESKTOP_OWNED_PLUGIN_IDS):
        return (None, 'canonical config must not declare Desktop-owned Computer Use plugins')
    if not owned:
        return (canonical_text, None)
    return _overlay_plugins(canonical_text, canonical, runtime_text, owned)


def _owned_header(line: str, owned: dict[str, object]) -> bool | None:
    if not line.lstrip(' \t').startswith('['):
        return None
    header, _ = api._loads_toml(line)
    if header is None:
        return None
    return bool(_owned_plugins(header).keys() & owned.keys())


def _plugin_sections(runtime_text: str, owned: dict[str, object]) -> list[str]:
    sections: list[str] = []
    lines = runtime_text.splitlines(keepends=True)
    start: int | None = None
    for index, line in enumerate(lines):
        owned_header = _owned_header(line, owned)
        if owned_header is None or (start is None and not owned_header):
            continue
        if api._loads_toml(''.join(lines[:index]))[0] is not None:
            if start is not None:
                sections.append(''.join(lines[start:index]))
            start = index if owned_header else None
    if start is not None:
        sections.append(''.join(lines[start:]))
    return sections


def _overlay_plugins(canonical_text, canonical, runtime_text, owned) -> tuple[str | None, str | None]:
    sections = _plugin_sections(runtime_text, owned)
    if not sections:
        return (None, 'cannot locate Desktop-owned Computer Use plugin tables')
    candidate = canonical_text.rstrip('\n') + '\n\n' + ''.join(sections)
    parsed, parse_error = api._loads_toml(candidate)
    expected = copy.deepcopy(canonical)
    expected_plugins = expected.setdefault('plugins', {})
    assert isinstance(expected_plugins, dict)
    expected_plugins.update(owned)
    if parsed is None or not _same_toml_values(parsed, expected):
        return (None, f"Desktop-owned plugin preservation failed: {parse_error or 'parsed values changed'}")
    return (candidate, None)
