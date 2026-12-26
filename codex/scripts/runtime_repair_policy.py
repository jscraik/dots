"""Runtime configuration repair policy."""
from __future__ import annotations

import json
import os
import re
from fnmatch import fnmatchcase
from pathlib import Path

# Each invocation uses its own checked runtime and policy bindings.
api = None


class CanonicalSourceUnavailable(RuntimeError):
    """The tracked source cannot safely provide protected runtime expectations."""

def discover_installed_unified_computer_use_contract() -> list[str]:
    """Validate the installed app-owned CUA launcher without importing it."""
    errors: list[str] = []
    manifest_path = api.UNIFIED_COMPUTER_USE_PLUGIN_ROOT / '.mcp.json'
    _check_cua_manifest(manifest_path, errors)
    _check_cua_launcher(api.UNIFIED_COMPUTER_USE_PLUGIN_ROOT / 'scripts' / 'launch.mjs', errors)
    for executable in (api.UNIFIED_COMPUTER_USE_NODE_PATH, api.UNIFIED_COMPUTER_USE_NODE_REPL_PATH):
        if not executable.is_file() or not os.access(executable, os.X_OK):
            errors.append(f'unified Computer Use executable is unavailable: {executable}')
    return errors


def _check_cua_manifest(manifest_path: Path, errors: list[str]) -> None:
    try:
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        server = manifest['mcpServers']['cua_repl']
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        errors.append(f'unified Computer Use manifest is unavailable or invalid: {exc}')
        server = None
    expected_server = {'command': 'node', 'args': ['scripts/launch.mjs'], 'enabled': False, 'enabled_tools': ['js', 'js_reset'], 'omit_tools_from': ['code_mode', 'deferred'], 'startup_timeout_sec': 120}
    if not isinstance(server, dict):
        errors.append('unified Computer Use manifest cua_repl must be a table')
    else:
        for key, expected in expected_server.items():
            if server.get(key) != expected:
                errors.append(f'unified Computer Use manifest cua_repl.{key} must be {expected!r}')


def _check_cua_launcher(launch_path: Path, errors: list[str]) -> None:
    try:
        launch_text = launch_path.read_text(encoding='utf-8')
    except OSError as exc:
        errors.append(f'unified Computer Use launcher is unavailable: {exc}')
        launch_text = ''
    for required_fragment in ('CUA_REPL_NODE_REPL_PATH', 'NODE_REPL_TRUSTED_SERVICES', 'browser: "@oai/browser-desktop/service"', 'sky: "@oai/sky/service"'):
        if required_fragment not in launch_text:
            errors.append(f'unified Computer Use launcher must contain {required_fragment!r}')

def _read_canonical_config() -> dict[str, object]:
    try:
        config, parse_error = api._loads_toml(api.CONFIG_PATH.read_text(encoding='utf-8'))
    except (OSError, UnicodeError) as exc:
        raise CanonicalSourceUnavailable(f'{api.CONFIG_PATH}: {exc}') from exc
    if parse_error is not None or not isinstance(config, dict):
        raise CanonicalSourceUnavailable(f"{api.CONFIG_PATH}: {parse_error or 'invalid TOML'}")
    return config


def _canonical_control_settings() -> dict[str, object]:
    config = _read_canonical_config()
    settings = _control_values(config)
    _validate_controls(settings)
    _validate_control_strings(settings)
    _add_profile_settings(config, settings)
    return settings


def _control_values(config: dict[str, object]) -> dict[str, object]:
    settings = {key: config.get(key) for key in (*api.MANAGED_ROOT_STRINGS, *api.MANAGED_ROOT_STRING_LISTS)}
    for table, keys in (('features', ('network_proxy',)), ('agents', ('max_depth', 'interrupt_message')),
                        ('desktop', ('git-pr-watch-auto-merge', *api.MANAGED_DESKTOP_STRINGS))):
        values = config.get(table)
        for key in keys:
            settings[f'{table}.{key}'] = values.get(key) if isinstance(values, dict) else None
    return settings


def _validate_controls(settings: dict[str, object]) -> None:
    if not isinstance(settings['model'], str):
        raise CanonicalSourceUnavailable(f'{api.CONFIG_PATH}: canonical model is missing')
    if settings['features.network_proxy'] is not True:
        raise CanonicalSourceUnavailable(f'{api.CONFIG_PATH}: features.network_proxy must be true')
    if type(settings['agents.max_depth']) is not int:
        raise CanonicalSourceUnavailable(f'{api.CONFIG_PATH}: agents.max_depth is missing')
    if settings['agents.interrupt_message'] is not True:
        raise CanonicalSourceUnavailable(f'{api.CONFIG_PATH}: agents.interrupt_message must be true')
    if type(settings['desktop.git-pr-watch-auto-merge']) is not bool:
        raise CanonicalSourceUnavailable(f'{api.CONFIG_PATH}: desktop.git-pr-watch-auto-merge must be a boolean')


def _validate_control_strings(settings: dict[str, object]) -> None:
    for key in (*api.MANAGED_ROOT_STRINGS, *(f'desktop.{key}' for key in api.MANAGED_DESKTOP_STRINGS)):
        value = settings[key]
        if not isinstance(value, str) or not value.strip():
            raise CanonicalSourceUnavailable(f'{api.CONFIG_PATH}: {key} must be a non-empty string')
    for key in api.MANAGED_ROOT_STRING_LISTS:
        value = settings[key]
        if not isinstance(value, list) or not value or any(not isinstance(name, str) or not name.strip() or name in {'.', '..'} or ('/' in name) or ('\\' in name) for name in value):
            raise CanonicalSourceUnavailable(f'{api.CONFIG_PATH}: {key} must be a list of non-empty filenames')


def _add_profile_settings(config: dict[str, object], settings: dict[str, object]) -> None:
    for key, value in _permission_descriptions(config).items():
        if not isinstance(value, str) or not value.strip():
            raise CanonicalSourceUnavailable(f'{api.CONFIG_PATH}: {key} must be a non-empty string')
        settings[key] = value
    _add_network_roots(config.get('permissions'), settings)


def _add_network_roots(permissions: object, settings: dict[str, object]) -> None:
    for name in api.NETWORKED_PERMISSION_PROFILES:
        profile = permissions.get(name) if isinstance(permissions, dict) else None
        description = profile.get('description') if isinstance(profile, dict) else None
        if not isinstance(description, str) or not description.strip():
            raise CanonicalSourceUnavailable(f'{api.CONFIG_PATH}: permissions.{name}.description must be a non-empty string')
        settings[f'permissions.{name}.description'] = description
        roots = profile.get('workspace_roots') if isinstance(profile, dict) else None
        if not isinstance(roots, dict) or not roots or any((not isinstance(path, str) or not path or access is not True for path, access in roots.items())):
            raise CanonicalSourceUnavailable(f'{api.CONFIG_PATH}: permissions.{name}.workspace_roots is invalid')
        settings[f'permissions.{name}.workspace_roots'] = roots

def _permission_descriptions(config: dict[str, object]) -> dict[str, object]:
    """Select display labels only, never permission grants or profile defaults."""
    permissions = config.get('permissions')
    if not isinstance(permissions, dict):
        return {}
    return {f'permissions.{name}.description': profile['description'] for name in api.NETWORKED_PERMISSION_PROFILES if isinstance((profile := permissions.get(name)), dict) and 'description' in profile}

def _valid_profile_roots(roots: object, required: object) -> bool:
    if not isinstance(roots, dict) or not roots or not isinstance(required, dict):
        return False
    if any(not isinstance(path, str) or not path or type(access) is not bool for path, access in roots.items()):
        return False
    return all(roots.get(path) is access for path, access in required.items())


def _valid_profile_network(network: object) -> bool:
    if not isinstance(network, dict) or network.get('enabled') is not True or network.get('allow_local_binding') is not True:
        return False
    domains = network.get('domains')
    return (isinstance(domains, dict) and domains.get('*') != 'allow'
            and all(domains.get(host) == 'allow' for host in ('localhost', '127.0.0.1')))


def _incomplete_label_profiles(config: dict[str, object], expected: dict[str, object]) -> list[str]:
    """Reject incomplete grant structures; label maintenance cannot rebuild them."""
    permissions = config.get('permissions')
    failures: list[str] = []
    for name in api.NETWORKED_PERMISSION_PROFILES:
        if f'permissions.{name}.description' not in expected:
            continue
        profile = permissions.get(name) if isinstance(permissions, dict) else None
        base = ':workspace' if name == 'workspace-net' else ':read-only'
        required = expected.get(f'permissions.{name}.workspace_roots', {})
        if (not isinstance(profile, dict) or profile.get('extends') != base
                or not _valid_profile_roots(profile.get('workspace_roots'), required)
                or not _valid_profile_network(profile.get('network'))):
            failures.append(f'permissions.{name}.incomplete_profile')
    return failures

def _canonical_auto_review_policy() -> str | None:
    """Read the protected auto-review policy from the tracked source."""
    config = _read_canonical_config()
    auto_review = config.get('auto_review')
    if 'auto_review' not in config or (isinstance(auto_review, dict) and 'policy' not in auto_review):
        return None
    policy = auto_review.get('policy') if isinstance(auto_review, dict) else None
    if not isinstance(policy, str) or not policy:
        raise CanonicalSourceUnavailable(f'{api.CONFIG_PATH}: auto_review.policy is missing or invalid')
    return policy

def _canonical_signing_agent_socket() -> str | None:
    """Read the protected signing-agent socket contract from tracked source."""
    config = _read_canonical_config()
    shell_policy = config.get('shell_environment_policy')
    env_set = shell_policy.get('set') if isinstance(shell_policy, dict) else None
    if not isinstance(env_set, dict) or 'SSH_AUTH_SOCK' not in env_set:
        return None
    socket_path = env_set.get('SSH_AUTH_SOCK')
    if socket_path != api.CANONICAL_MACOS_ONEPASSWORD_AGENT_SOCKET:
        raise CanonicalSourceUnavailable(f'{api.CONFIG_PATH}: shell_environment_policy.set.SSH_AUTH_SOCK is missing or noncanonical')
    return socket_path

def _canonical_circle_no_telemetry() -> str:
    """Read the protected CircleCI sandbox startup setting from tracked source."""
    config = _read_canonical_config()
    shell_policy = config.get('shell_environment_policy')
    env_set = shell_policy.get('set') if isinstance(shell_policy, dict) else None
    value = env_set.get(api.CIRCLECI_CLI_TELEMETRY_OPTOUT) if isinstance(env_set, dict) else None
    if value != api.CIRCLECI_CLI_TELEMETRY_OPTOUT_VALUE:
        raise CanonicalSourceUnavailable(f'{api.CONFIG_PATH}: shell_environment_policy.set.{api.CIRCLECI_CLI_TELEMETRY_OPTOUT} is missing or noncanonical')
    return value

def _has_protected_shell_env_pattern(pattern: str) -> bool:
    """Block wildcard/case aliases; exact names follow the inheritance policy."""
    protected = (*api.LEGACY_NODE_REPL_ENV_KEYS, *api.DESKTOP_RUNTIME_ENV_NAMES, 'SSH_AUTH_SOCK')
    if pattern in protected:
        return False
    wildcard = pattern.casefold().replace('[', '[[]')
    return any(fnmatchcase(name.casefold(), wildcard) for name in protected)

def detect_drift(text: str, expected_env: dict[str, str] | None=None, *, expected_shell_env: dict[str, str] | None=None, include_missing_env: bool=False, expected_auto_review_policy: str | None=None, expected_signing_agent_socket: str | None=None, expected_circle_no_telemetry: str | None=None, expected_control_settings: dict[str, object] | None=None) -> list[str]:
    config, parse_error = api._loads_toml(text)
    if config is None:
        return [f'toml_parse_error:{parse_error}']
    drift = _retired_setting_drift(config)
    if expected_control_settings is not None:
        drift.extend(_control_drift(config, expected_control_settings))
    drift.extend(_project_drift(config))
    drift.extend(_review_drift(config, expected_auto_review_policy))
    drift.extend(_shell_drift(config, expected_signing_agent_socket, expected_circle_no_telemetry))
    drift.extend(_network_drift(config))
    return drift


def _retired_setting_drift(config: dict[str, object]) -> list[str]:
    drift: list[str] = api._DESKTOP_COMPATIBILITY.invalid_presentation(config)
    features = config.get('features')
    if isinstance(features, dict) and 'context_management' in features:
        drift.append('features.context_management')
    if api._has_legacy_pinned_cua(config):
        drift.append(api.LEGACY_CUA_DRIFT)
    if api._has_retired_notify(config):
        drift.append('notify.SkyComputerUseClient')
    return drift


def _control_drift(config: dict[str, object], expected_settings: dict[str, object]) -> list[str]:
    drift = _incomplete_label_profiles(config, expected_settings)
    actual = {**_permission_descriptions(config), **_control_values(config)}
    for key, expected in expected_settings.items():
        if key in api.DESKTOP_PRESENTATION_VALUES or key.endswith('.workspace_roots'):
            continue
        if not api._same_toml_values(actual.get(key), expected):
            drift.append(key)
    return drift


def _project_drift(config: dict[str, object]) -> list[str]:
    drift: list[str] = []
    projects = config.get('projects')
    if isinstance(projects, dict):
        for project_path in projects:
            if not isinstance(project_path, str):
                continue
            if project_path.startswith(('/private/var/folders/', '/tmp/')) and (not Path(project_path).exists()):
                drift.append(f'projects.ephemeral_missing:{project_path}')
    return drift


def _review_drift(config: dict[str, object], expected_auto_review_policy: str | None) -> list[str]:
    drift: list[str] = []
    if config.get('approvals_reviewer') != api.EXPECTED_APPROVALS_REVIEWER:
        drift.append('approvals_reviewer')
    auto_review = config.get('auto_review')
    if 'auto_review' in config and (not isinstance(auto_review, dict)):
        drift.append('auto_review.invalid_type')
    policy = auto_review.get('policy') if isinstance(auto_review, dict) else None
    if policy != expected_auto_review_policy:
        drift.append('auto_review.policy')
    return drift


def _shell_drift(config: dict[str, object], socket: str | None, telemetry: str | None) -> list[str]:
    drift: list[str] = []
    shell_policy = config.get('shell_environment_policy')
    if not isinstance(shell_policy, dict) or shell_policy.get('inherit') != 'all':
        drift.append('shell_environment_policy.inherit')
    if not isinstance(shell_policy, dict) or shell_policy.get('ignore_default_excludes') is not False:
        drift.append('shell_environment_policy.ignore_default_excludes')
    drift.extend(_include_drift(shell_policy))
    shell_set = shell_policy.get('set') if isinstance(shell_policy, dict) else None
    if isinstance(shell_set, dict) and any(key in shell_set for key in (*api.LEGACY_NODE_REPL_ENV_KEYS, *api.DESKTOP_RUNTIME_ENV_NAMES)):
        drift.append('shell_environment_policy.set.legacy_node_repl')
    drift.extend(_socket_drift(shell_set, socket))
    if telemetry is not None and (not isinstance(shell_set, dict) or shell_set.get(api.CIRCLECI_CLI_TELEMETRY_OPTOUT) != telemetry):
        drift.append(f'shell_environment_policy.set.{api.CIRCLECI_CLI_TELEMETRY_OPTOUT}')
    return drift


def _include_drift(shell_policy: object) -> list[str]:
    drift: list[str] = []
    include_only = shell_policy.get('include_only') if isinstance(shell_policy, dict) else None
    if not isinstance(include_only, list) or any(key not in include_only for key in api.REQUIRED_SHELL_ENV_INCLUDE_ONLY):
        drift.append('shell_environment_policy.include_only.required')
    if isinstance(include_only, list) and any(key in include_only and key not in api.DESKTOP_RUNTIME_ENV_NAMES for key in api.LEGACY_NODE_REPL_ENV_KEYS):
        drift.append('shell_environment_policy.include_only.legacy_node_repl')
    if isinstance(include_only, list) and 'SSH_AUTH_SOCK' in include_only:
        drift.append('shell_environment_policy.include_only.SSH_AUTH_SOCK')
    if isinstance(include_only, list) and any(not isinstance(key, str) or re.match('[A-Za-z_]', key) is None or _has_protected_shell_env_pattern(key) for key in include_only):
        drift.append('shell_environment_policy.include_only.unsafe')
    return drift


def _socket_drift(shell_set: object, expected_socket: str | None) -> list[str]:
    drift: list[str] = []
    if expected_socket is None:
        try:
            expected_socket = _canonical_signing_agent_socket()
        except CanonicalSourceUnavailable as exc:
            drift.append(f'shell_environment_policy.set.SSH_AUTH_SOCK canonical_source_unavailable:{exc}')
    if expected_socket is not None and (not isinstance(shell_set, dict) or shell_set.get('SSH_AUTH_SOCK') != expected_socket) or (expected_socket is None and isinstance(shell_set, dict) and ('SSH_AUTH_SOCK' in shell_set)):
        drift.append('shell_environment_policy.set.SSH_AUTH_SOCK')
    return drift


def _workspace_sockets():
    network = _read_canonical_config()
    for key in ('permissions', 'workspace-net', 'network', 'unix_sockets'):
        if not isinstance(network, dict):
            return None
        network = network.get(key, {})
    return network


def _socket_differences(profile, sockets):
    prefix = f'permissions.{profile}.network.unix_sockets'
    approved = {api.CANONICAL_MACOS_ONEPASSWORD_AGENT_SOCKET: 'allow'}
    if profile == 'workspace-net':
        expected = _workspace_sockets()
        if expected not in ({}, approved):
            return [f'{prefix}.requires_review']
        if expected == approved:
            return [] if sockets == approved else [f'{prefix}.requires_review']
    if sockets is None or sockets == {}:
        return []
    if isinstance(sockets, dict) and set(sockets).issubset(api.ONEPASSWORD_SOCKET_PATHS):
        return [f'{prefix}.1password']
    return [f'{prefix}.requires_review']


def _network_drift(config: dict[str, object]) -> list[str]:
    drift: list[str] = []
    features = config.get('features')
    if isinstance(features, dict) and 'js_repl' in features:
        drift.append('features.js_repl')
    permissions = config.get('permissions')
    for profile_name in api.NETWORKED_PERMISSION_PROFILES:
        profile = permissions.get(profile_name) if isinstance(permissions, dict) else None
        network = profile.get('network') if isinstance(profile, dict) else None
        unix_sockets = network.get('unix_sockets') if isinstance(network, dict) else None
        drift.extend(_socket_differences(profile_name, unix_sockets))
        if isinstance(network, dict) and network.get('dangerously_allow_all_unix_sockets'):
            drift.append(f'permissions.{profile_name}.network.dangerously_allow_all_unix_sockets')
    return drift
