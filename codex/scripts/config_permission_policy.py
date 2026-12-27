"""Validate workstation filesystem grants and network allowlists."""

from __future__ import annotations

import os
import re
import uuid
from fnmatch import fnmatchcase
from pathlib import Path
from urllib.parse import urlparse

from migration_scope import local_path_text

CODEX_USAGE_EVIDENCE_PATH = local_path_text('@HOME@/dev/dots/codex/usage-data')
CODEX_SESSION_EVIDENCE_PATHS = (local_path_text('@HOME@/.local/share/codex-storage/sessions'), CODEX_USAGE_EVIDENCE_PATH, local_path_text('@HOME@/.agents/session-collector'))
COREPACK_CACHE_PATH = local_path_text('@HOME@/.cache/corepack')
REQUIRED_TOOL_CACHE_PATHS = (local_path_text('@HOME@/.npm'), local_path_text('@HOME@/.local/bin'), local_path_text('@HOME@/.local/lib'), local_path_text('@HOME@/.local/share/tessl'), local_path_text('@HOME@/.tessl'), local_path_text('@HOME@/.cache/node'), local_path_text('@HOME@/.cache/uv'), local_path_text('@HOME@/.local/share/mise'), local_path_text('@HOME@/.pnpm-store'), local_path_text('@HOME@/go'), local_path_text('@HOME@/Library/Caches/go-build'), local_path_text('@HOME@/.cargo'), local_path_text('@HOME@/.rustup'), local_path_text('@HOME@/Library/Python'), local_path_text('@HOME@/Library/Caches/pip'), local_path_text('@HOME@/Library/Caches/Homebrew'), local_path_text('@HOME@/.gem'), local_path_text('@HOME@/.bundle'), local_path_text('@HOME@/.codex/tmp'), COREPACK_CACHE_PATH, local_path_text('@HOME@/Library/Caches/mise'), local_path_text('@HOME@/Library/Caches/org.swift.swiftpm'), local_path_text('@HOME@/Library/org.swift.swiftpm'), local_path_text('@HOME@/Library/Developer/Xcode/DerivedData'), local_path_text('@HOME@/Library/Developer/Xcode/SourcePackages'), local_path_text('@HOME@/.swiftpm'))
HOOK_DEPENDENCY_PATHS = tuple(
    Path(path)
    for path in ('/opt/dots-hook-tools', '/usr/bin', '/bin', '/usr/sbin', '/sbin')
)
PLUGIN_RUNTIME_WRITE_PATHS = (local_path_text('@HOME@/.codex/.tmp/bundled-marketplaces'), local_path_text('@HOME@/.codex/plugins/cache'), local_path_text('@HOME@/.cache/codex-runtimes'))
BROWSER_RUNTIME_WRITE_PATHS = (local_path_text('@HOME@/Library/Caches/ms-playwright'), local_path_text('@HOME@/Library/Caches/Chromium'), local_path_text('@HOME@/Library/Application Support/Chromium'), local_path_text('@HOME@/.codex/computer-use'), local_path_text('@HOME@/.codex/plugins/cache/openai-bundled/computer-use'))
BROWSER_RUNTIME_DOWNLOAD_DOMAINS = ('cdn.playwright.dev', 'playwright.azureedge.net', 'playwright.download.prss.microsoft.com')
TESSL_RUNTIME_DOWNLOAD_DOMAINS = ('get.tessl.io', 'install.tessl.io')
TOOLCHAIN_RUNTIME_DOWNLOAD_DOMAINS = ('nodejs.org', 'github.com', 'raw.githubusercontent.com', 'objects.githubusercontent.com', 'release-assets.githubusercontent.com', 'pypi.org', 'files.pythonhosted.org', 'crates.io', 'index.crates.io', 'static.crates.io', 'static.rust-lang.org', 'proxy.golang.org', 'sum.golang.org', 'go.dev', 'rubygems.org', 'formulae.brew.sh', 'ghcr.io', 'pkg-containers.githubusercontent.com')
DISALLOWED_GLOBAL_REPOSITORY_WRITE_PATHS = (local_path_text('@HOME@/dev/dots'), local_path_text('@HOME@/dev/dots/.git'), local_path_text('@HOME@/dev/dots/.codex'), local_path_text('@HOME@/dev/agent-skills'), local_path_text('@HOME@/dev/agent-skills/.git'))
NETWORKED_PERMISSION_PROFILES = ('workspace-net', 'readonly-net')
AUTH_ENV_FIFO_PATH = local_path_text('@HOME@/.codex/.env')
ROOT_PERMISSION_PROFILE_NAME = 'workspace-net'
EDIT_PERMISSION_PROFILE_NAMES = {'workspace-net', 'workspace-no-net'}
READONLY_PERMISSION_PROFILE_NAMES = {'readonly-net'}
KNOWN_PERMISSION_PROFILE_NAMES = EDIT_PERMISSION_PROFILE_NAMES | READONLY_PERMISSION_PROFILE_NAMES


def active_permission_profile(config: dict[str, object]) -> tuple[str | None, dict[str, object] | None]:
    """Return the selected permission profile name and table, when configured."""
    selected = config.get('default_permissions')
    permissions = config.get('permissions')
    if not isinstance(selected, str) or not selected.strip():
        return (None, None)
    if not isinstance(permissions, dict):
        return (selected, None)
    profile = permissions.get(selected)
    if not isinstance(profile, dict):
        return (selected, None)
    return (selected, profile)

def permission_profile_workspace_roots(config: dict[str, object]) -> list[str]:
    """Return enabled workspace roots from the selected permission profile."""
    _, profile = active_permission_profile(config)
    if profile is None:
        return []
    workspace_roots = profile.get('workspace_roots')
    if not isinstance(workspace_roots, dict):
        return []
    return [str(path) for path, enabled in workspace_roots.items() if enabled is True and isinstance(path, str)]

def _root_permission_selection(config, errors):
    if 'sandbox_mode' in config:
        errors.append('root sandbox_mode must be removed when default_permissions is active; use permissions.workspace-net so plugin/tool cache roots and network allowlists stay enforced inside the sandbox')
    if 'sandbox_workspace_write' in config:
        errors.append('root sandbox_workspace_write must be removed; use permissions.<profile>.workspace_roots')
    selected = config.get('default_permissions')
    if selected != ROOT_PERMISSION_PROFILE_NAME:
        errors.append(f'root default_permissions must be "{ROOT_PERMISSION_PROFILE_NAME}"')
    return selected


def _permission_profile_tables(config, selected, errors):
    permissions = config.get('permissions')
    if not isinstance(permissions, dict):
        errors.append('[permissions] table must exist for profile-based sandboxing')
        return None
    missing = sorted(KNOWN_PERMISSION_PROFILE_NAMES - set(permissions.keys()))
    if missing:
        errors.append(f'[permissions] missing required profiles: {missing}')
    selected_name, selected_profile = active_permission_profile(config)
    if selected_name is None or selected_profile is None:
        errors.append(f'default_permissions {selected!r} must resolve to a configured [permissions.<name>] table')
        return None
    return permissions


def validate_root_permission_profile_policy(config: dict[str, object]) -> list[str]:
    """Require root config to use permission profiles for sandboxing."""
    errors: list[str] = []
    selected = _root_permission_selection(config, errors)
    permissions = _permission_profile_tables(config, selected, errors)
    if permissions is None:
        return errors
    for name, profile in sorted(permissions.items()):
        if not isinstance(profile, dict):
            errors.append(f'permissions.{name} must be a table')
        else:
            errors.extend(validate_permission_profile_network(name, profile))
    return errors


def _local_network_errors(profile_name, domains):
    if not isinstance(domains, dict):
        return [f'permissions.{profile_name}.network.domains must exist']
    errors = []
    if domains.get('*') == 'allow':
        errors.append(f'permissions.{profile_name}.network.domains."*" must not allow wildcard network egress')
    for host in ('localhost', '127.0.0.1'):
        if domains.get(host) != 'allow':
            errors.append(f'permissions.{profile_name}.network.domains."{host}" must allow local runtime access')
    return errors


def validate_permission_profile_network(profile_name: str, profile: dict[str, object]) -> list[str]:
    """Validate network policy shape for a named permission profile."""
    network = profile.get('network')
    if not isinstance(network, dict):
        return [f'permissions.{profile_name}.network must exist']
    if profile_name == 'workspace-no-net':
        return [] if network.get('enabled') is False else ['permissions.workspace-no-net.network.enabled must be false']
    errors = []
    if network.get('enabled') is not True:
        errors.append(f'permissions.{profile_name}.network.enabled must be true')
    if network.get('allow_local_binding') is not True:
        errors.append(f'permissions.{profile_name}.network.allow_local_binding must be true for local runtime access')
    errors.extend(_local_network_errors(profile_name, network.get('domains')))
    return errors


def validate_codex_session_evidence_access(config: dict[str, object]) -> list[str]:
    """Require configured access to the session-evidence paths independently of trust."""
    errors: list[str] = []
    selected_name, _ = active_permission_profile(config)
    writable_roots = permission_profile_workspace_roots(config)
    for required_path in CODEX_SESSION_EVIDENCE_PATHS:
        usage_target_present = (required_path == CODEX_USAGE_EVIDENCE_PATH
                                and str(Path(required_path).resolve()) in writable_roots)
        if required_path not in writable_roots and not usage_target_present:
            errors.append(f'permissions.{selected_name}.workspace_roots must include {required_path} for Codex session evidence access')
    return errors


def validate_tool_cache_write_access(config: dict[str, object]) -> list[str]:
    """
    Validate that permission profile workspace roots include tool cache write paths.

    Returns:
        list[str]: Error messages for each missing required writable root; empty if all required paths are present.
    """
    selected_name, _ = active_permission_profile(config)
    writable_roots = permission_profile_workspace_roots(config)
    errors: list[str] = []
    for required_path in REQUIRED_TOOL_CACHE_PATHS:
        if required_path not in writable_roots:
            errors.append(f'permissions.{selected_name}.workspace_roots must include {required_path} for mise/npm/uv/corepack/SwiftPM/Tessl runtime writes')
    return errors

def permission_write_entries(profile: dict[str, object], surface: str) -> list[tuple[object, object]]:
    """Flatten direct and nested filesystem grants for write-policy checks."""
    roots = profile.get(surface)
    if not isinstance(roots, dict):
        return []
    entries = []
    for base, access in roots.items():
        if surface == 'filesystem' and isinstance(base, str) and isinstance(access, dict):
            entries.extend((base if subpath == '.' else str(Path(base) / subpath), mode)
                           for subpath, mode in access.items() if isinstance(subpath, str))
        else:
            entries.append((base, access))
    return entries


def _profile_writable_entries(profile_name, profile):
    for surface in ('workspace_roots', 'filesystem'):
        for value, access in permission_write_entries(profile, surface):
            if access is True if surface == 'workspace_roots' else access == 'write':
                yield f'permissions.{profile_name}.{surface}', surface, value


def _writable_entries(permissions):
    for profile_name, profile in sorted(permissions.items()):
        if isinstance(profile, dict):
            yield from _profile_writable_entries(profile_name, profile)


def _filesystem_root(value: str) -> str:
    path = {':root': '/', ':slash_tmp': '/tmp',
            ':tmpdir': os.environ.get('TMPDIR', '/tmp')}.get(value, value)
    return (path[:-3] or '/') if path.endswith('/**') else path


def _resolve_dependency_root(path_text, value, label):
    absolute_error = f'{label} keys must be absolute for fixed security-hook dependency path checks: {value}'
    if not isinstance(path_text, str):
        return None, absolute_error
    try:
        expanded = Path(path_text).expanduser()
        if not expanded.is_absolute():
            return None, absolute_error
        return expanded.resolve(strict=False), None
    except (OSError, RuntimeError):
        return None, f'{label} cannot resolve fixed security-hook dependency path grant: {value}'


def _dependency_error(label, surface, value, trusted_paths):
    path_text = value
    if surface == 'filesystem' and isinstance(value, str):
        if value == ':workspace_roots':
            return None  # The same profile's roots are checked directly.
        path_text = _filesystem_root(value)
        if any(char in path_text for char in '*?[]{}'):
            return f'{label} needs an exact path for fixed security-hook dependency path checks: {value}'
    root, error = _resolve_dependency_root(path_text, value, label)
    if error or root is None:
        return error
    if any(path == root or path.is_relative_to(root) or root.is_relative_to(path) for path in trusted_paths):
        return f'{label} must not make fixed security-hook dependency path writable: {value}'
    return None


def validate_hook_dependency_isolation(config: dict[str, object]) -> list[str]:
    """Keep every fixed hook dependency directory outside sandbox-writable roots."""
    permissions = config.get('permissions')
    if not isinstance(permissions, dict):
        return []
    trusted = tuple(path.resolve(strict=False) for path in HOOK_DEPENDENCY_PATHS)
    return [error for label, surface, value in _writable_entries(permissions)
            if (error := _dependency_error(label, surface, value, trusted)) is not None]


def _global_repository_error(label, surface, root, protected):
    if not isinstance(root, str):
        return None
    path_text = '/' if root == ':root' else root
    if surface == 'filesystem' and path_text.endswith('/**'):
        path_text = path_text[:-3] or '/'
    if surface == 'filesystem' and any(char in path_text for char in '*?[]{}'):
        return f'{label} must use an exact write path instead of {root}; use task-scoped access'
    try:
        resolved = Path(path_text).expanduser().resolve()
    except (OSError, RuntimeError):
        return f'{label} cannot resolve {root}'
    if any(path == resolved or resolved in path.parents for path in protected):
        return f'{label} must not grant {root} globally; use task-scoped access'
    return None


def validate_config_maintenance_write_access(config: dict[str, object]) -> list[str]:
    """Keep repository writes task-scoped instead of granting them globally."""
    permissions = config.get('permissions')
    if not isinstance(permissions, dict):
        return []
    protected = [Path(path).resolve() for path in DISALLOWED_GLOBAL_REPOSITORY_WRITE_PATHS]
    return [error for label, surface, root in _writable_entries(permissions)
            if (error := _global_repository_error(label, surface, root, protected)) is not None]


def validate_auth_environment_fifo_isolation(config: dict[str, object]) -> list[str]:
    """Keep the auth FIFO inaccessible to ordinary networked workloads."""
    errors: list[str] = []
    permissions = config.get('permissions')
    if not isinstance(permissions, dict):
        return errors
    for profile_name in NETWORKED_PERMISSION_PROFILES:
        profile = permissions.get(profile_name)
        filesystem = profile.get('filesystem') if isinstance(profile, dict) else None
        roots = profile.get('workspace_roots') if isinstance(profile, dict) else None
        if not isinstance(filesystem, dict) or filesystem.get(AUTH_ENV_FIFO_PATH) != 'deny':
            errors.append(f'permissions.{profile_name}.filesystem must deny access to {AUTH_ENV_FIFO_PATH}')
        if isinstance(roots, dict) and AUTH_ENV_FIFO_PATH in roots:
            errors.append(f'permissions.{profile_name}.workspace_roots must not include {AUTH_ENV_FIFO_PATH}')
    return errors

def _runtime_write_errors(permissions):
    errors = []
    for name in sorted(EDIT_PERMISSION_PROFILE_NAMES):
        profile = permissions.get(name)
        if not isinstance(profile, dict):
            continue
        roots = profile.get('workspace_roots')
        if not isinstance(roots, dict):
            errors.append(f'permissions.{name}.workspace_roots must exist')
            continue
        errors.extend(
            f'permissions.{name}.workspace_roots must include {path} for installed plugin, Browser, Playwright, and Computer Use runtime access'
            for path in (*PLUGIN_RUNTIME_WRITE_PATHS, *BROWSER_RUNTIME_WRITE_PATHS) if roots.get(path) is not True
        )
    return errors


def _workspace_net_domains(permissions):
    workspace_net = permissions.get('workspace-net')
    if not isinstance(workspace_net, dict):
        return None
    network = workspace_net.get('network')
    domains = network.get('domains') if isinstance(network, dict) else None
    return domains if isinstance(domains, dict) else None


def _runtime_download_errors(domains):
    required = (
        (BROWSER_RUNTIME_DOWNLOAD_DOMAINS, 'Playwright browser downloads'),
        (TESSL_RUNTIME_DOWNLOAD_DOMAINS, 'Tessl native CLI downloads'),
        (TOOLCHAIN_RUNTIME_DOWNLOAD_DOMAINS, 'language and package-manager downloads'),
    )
    return [f'permissions.workspace-net.network.domains."{domain}" must allow {reason}'
            for hosts, reason in required for domain in hosts if domains.get(domain) != 'allow']


def validate_browser_runtime_policy(config: dict[str, object]) -> list[str]:
    """Keep Browser, Chrome, Playwright, and Computer Use runtime paths aligned."""
    errors: list[str] = []
    notify = config.get('notify')
    if isinstance(notify, list) and any('SkyComputerUseClient' in str(part) for part in notify):
        errors.append('notify must not launch SkyComputerUseClient; route Computer Use through SkyComputerUseService')
    permissions = config.get('permissions')
    if not isinstance(permissions, dict):
        return errors
    errors.extend(_runtime_write_errors(permissions))
    domains = _workspace_net_domains(permissions)
    if domains is not None:
        errors.extend(_runtime_download_errors(domains))
    return errors


def _http_mcp_hostname(server: object) -> str | None:
    if not isinstance(server, dict) or server.get('enabled', True) is not True:
        return None
    url = server.get('url')
    if not isinstance(url, str):
        return None
    parsed = urlparse(url)
    if parsed.scheme not in {'http', 'https'} or not parsed.hostname:
        return None
    hostname = parsed.hostname
    return None if hostname in {'localhost', '127.0.0.1'} else hostname


def enabled_http_mcp_hosts(config: dict[str, object]) -> set[str]:
    """Return public HTTP MCP hostnames that need sandbox network allow rules."""
    servers = config.get('mcp_servers')
    if not isinstance(servers, dict):
        return set()
    return {hostname for server in servers.values() if (hostname := _http_mcp_hostname(server)) is not None}


def validate_mcp_network_access(config: dict[str, object]) -> list[str]:
    """Ensure enabled HTTP MCP servers are reachable from the active network sandbox."""
    permissions = config.get('permissions')
    if not isinstance(permissions, dict):
        return []
    domains = _workspace_net_domains(permissions)
    if domains is None:
        return []
    return [f'permissions.workspace-net.network.domains."{hostname}" must allow the enabled HTTP MCP server inside the sandbox'
            for hostname in sorted(enabled_http_mcp_hosts(config)) if domains.get(hostname) != 'allow']



LEGACY_NODE_REPL_ENV_KEYS = frozenset({'NODE_REPL_NODE_MODULE_DIRS', 'NODE_REPL_NODE_PATH', 'NODE_REPL_TRUSTED_CODE_PATHS', 'NODE_REPL_TRUSTED_BROWSER_CLIENT_SHA256S', 'CODEX_NODE_REPL_TRUSTED_SERVICES', 'NODE_REPL_UNTRUSTED_ENV_ALLOWLIST', 'BROWSER_USE_AVAILABLE_BACKENDS', 'BROWSER_USE_CODEX_APP_BUILD_FLAVOR', 'BROWSER_USE_CODEX_APP_VERSION', 'CODEX_CLI_PATH', 'SKY_CUA_SERVICE_PATH'})
DESKTOP_RUNTIME_ENV_NAMES = ('CUA_REPL_ENABLED_SURFACES', 'NODE_REPL_UNTRUSTED_ENV_ALLOWLIST', 'NODE_REPL_TRUSTED_SERVICES', 'NODE_REPL_JS_BANNER', 'NODE_REPL_TRUSTED_RPC_ENABLED', 'NODE_REPL_NODE_MODULE_DIRS', 'NODE_REPL_TRUSTED_CODE_PATHS', 'BROWSER_USE_TINYSKY_ENABLED')
REQUIRED_SHELL_ENV_INCLUDE_ONLY = ('NODE_EXTRA_CA_CERTS', 'CODEX_HOME', 'CODEX_AUTH_ENVIRONMENT_ID', *DESKTOP_RUNTIME_ENV_NAMES)
RETIRED_MACOS_ONEPASSWORD_SOCKET = local_path_text('@HOME@/Library/Group Containers/2BUA8C4S2C.com.1password/t/s.sock')
ONEPASSWORD_SSH_AGENT_SOCKET = local_path_text('@HOME@/Library/Group Containers/2BUA8C4S2C.com.1password/t/agent.sock')


def _onepassword_socket_errors(profile_name, profile):
    network = profile.get('network') if isinstance(profile, dict) else None
    sockets = network.get('unix_sockets') if isinstance(network, dict) else None
    errors = []
    prefix = f'permissions.{profile_name}.network'
    if isinstance(sockets, dict):
        if RETIRED_MACOS_ONEPASSWORD_SOCKET in sockets:
            errors.append(f'{prefix}.unix_sockets."{RETIRED_MACOS_ONEPASSWORD_SOCKET}" must be absent on macOS; 1Password CLI uses signed XPC through its bounded host route')
        if sockets and (profile_name != ROOT_PERMISSION_PROFILE_NAME or
                        sockets != {ONEPASSWORD_SSH_AGENT_SOCKET: 'allow'}):
            errors.append(f'{prefix}.unix_sockets permits only the workspace 1Password SSH agent')
    if isinstance(network, dict) and network.get('dangerously_allow_all_unix_sockets') is True:
        errors.append(f'{prefix}.dangerously_allow_all_unix_sockets must be false or absent; arbitrary Unix sockets are forbidden')
    return errors


def validate_no_retired_macos_1password_socket(config: dict[str, object]) -> list[str]:
    """Reject unrelated sockets and unrestricted socket access."""
    permissions = config.get('permissions')
    if not isinstance(permissions, dict):
        return []
    return [
        error for name in NETWORKED_PERMISSION_PROFILES
        for error in _onepassword_socket_errors(name, permissions.get(name))
    ]


def _shell_env_pattern_matches(pattern: str, name: str) -> bool:
    """Match Codex's case-insensitive * and ? wildcards, treating brackets literally."""
    return fnmatchcase(name.casefold(), pattern.casefold().replace('[', '[[]'))

def validate_default_signing_socket_absence(config: dict[str, object], *, label: str='') -> list[str]:
    """Reject default-environment access to the 1Password signing socket."""
    shell_env = config.get('shell_environment_policy')
    if not isinstance(shell_env, dict):
        return []
    errors: list[str] = []
    prefix = f'{label} ' if label else ''
    include_only = shell_env.get('include_only')
    if isinstance(include_only, list) and any(isinstance(pattern, str) and _shell_env_pattern_matches(pattern, 'SSH_AUTH_SOCK') for pattern in include_only):
        errors.append(f'{prefix}shell_environment_policy.include_only must not inherit SSH_AUTH_SOCK; signed commits use the bounded host-capable Git route')
    env_values = shell_env.get('set')
    if isinstance(env_values, dict) and 'SSH_AUTH_SOCK' in env_values:
        errors.append(f'{prefix}shell_environment_policy.set must not configure SSH_AUTH_SOCK; the 1Password signing-agent socket must be absent from the default environment; signed commits use the bounded host-capable Git route')
    return errors

def _inheritance_errors(shell_env):
    errors = []
    if shell_env.get('inherit') != 'all':
        errors.append('shell_environment_policy.inherit must be all before allowlist filtering')
    if shell_env.get('ignore_default_excludes') is not False:
        errors.append('shell_environment_policy.ignore_default_excludes must be false')
    return errors


def _include_only_errors(include_values):
    errors = []
    if not include_values or not all(isinstance(name, str) for name in include_values):
        errors.append('shell_environment_policy.include_only must be a nonempty string list')
    elif any(re.match('[A-Za-z_]', name) is None or name == 'SSH_AUTH_SOCK' for name in include_values):
        errors.append('shell_environment_policy.include_only must not allow unrestricted inheritance')
    errors.extend(f'shell_environment_policy.include_only must include {name} for managed runtime propagation'
                  for name in REQUIRED_SHELL_ENV_INCLUDE_ONLY if name not in include_values)
    return errors


def _included_legacy_name(name, include_values):
    return any(
        isinstance(pattern, str) and _shell_env_pattern_matches(pattern, name)
        and not (pattern == name and name in DESKTOP_RUNTIME_ENV_NAMES)
        for pattern in include_values
    )


def _legacy_env_errors(include_values, env_values):
    errors = []
    if env_values.get('COREPACK_HOME') != COREPACK_CACHE_PATH:
        errors.append(f'shell_environment_policy.set.COREPACK_HOME must be {COREPACK_CACHE_PATH}, not a shared temporary directory')
    for name in sorted(LEGACY_NODE_REPL_ENV_KEYS | set(DESKTOP_RUNTIME_ENV_NAMES)):
        if _included_legacy_name(name, include_values):
            errors.append(f'shell_environment_policy.include_only must not retain legacy {name}')
        if name in env_values:
            errors.append(f'shell_environment_policy.set must not retain legacy {name}')
    return errors


def validate_shell_environment_policy(config: dict[str, object]) -> list[str]:
    """Enforce shell env allowlist and cache locations that prevent drift."""
    shell_env = config.get('shell_environment_policy')
    if not isinstance(shell_env, dict):
        return ['shell_environment_policy must be a table']
    errors = validate_default_signing_socket_absence(config)
    errors.extend(_inheritance_errors(shell_env))
    include_only = shell_env.get('include_only')
    include_values = include_only if isinstance(include_only, list) else []
    errors.extend(_include_only_errors(include_values))
    env_set = shell_env.get('set')
    env_values = env_set if isinstance(env_set, dict) else {}
    errors.extend(_legacy_env_errors(include_values, env_values))
    return errors


def _valid_routing_id(value: object) -> bool:
    if not isinstance(value, str):
        return False
    compact = len(value) == 26 and all(char.isdigit() or 'a' <= char <= 'z' for char in value)
    try:
        canonical_uuid = str(uuid.UUID(value)) == value.lower()
    except ValueError:
        canonical_uuid = False
    return compact or canonical_uuid


def validate_auth_environment_routing_id(config: dict[str, object]) -> list[str]:
    """Validate the local runtime routing ID when Desktop has materialized it."""
    policy = config.get('shell_environment_policy')
    env_set = policy.get('set') if isinstance(policy, dict) else None
    routing_id = env_set.get('CODEX_AUTH_ENVIRONMENT_ID') if isinstance(env_set, dict) else None
    if routing_id is None or _valid_routing_id(routing_id):
        return []
    return ['~/.codex/config.toml shell_environment_policy.set.CODEX_AUTH_ENVIRONMENT_ID must be a 26-character or UUID 1Password Environment routing ID when set']
