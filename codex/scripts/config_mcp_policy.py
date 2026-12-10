"""Inspect managed MCP transports and protect desktop-owned runtime registration."""

from __future__ import annotations

import json
import os
import re
import shlex
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import Path
from urllib.parse import urlparse

from desktop_compatibility import (
    DESKTOP_OWNED_COMPUTER_USE_PLUGIN_IDS,
    computer_use_plugin_preservation_errors,
)
from migration_scope import local_path_text


Config = dict[str, object]

UNIFIED_COMPUTER_USE_PLUGIN_ROOT = Path(os.environ.get('CODEX_UNIFIED_COMPUTER_USE_PLUGIN_ROOT', '/Applications/ChatGPT.app/Contents/Resources/plugins/openai-bundled/plugins/unified-computer-use')).expanduser()
UNIFIED_COMPUTER_USE_NODE_PATH = Path(os.environ.get('CODEX_UNIFIED_COMPUTER_USE_NODE_PATH', '/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node')).expanduser()
UNIFIED_COMPUTER_USE_NODE_REPL_PATH = Path(os.environ.get('CODEX_UNIFIED_COMPUTER_USE_NODE_REPL_PATH', '/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node_repl')).expanduser()
COMPUTER_USE_LAUNCHER_COMPONENTS = frozenset({'node_repl', 'unified-computer-use', 'computer-use-client-launcher', 'SkyComputerUseService', 'Codex Computer Use.app'})
COMPUTER_USE_LAUNCHER_BOUNDARY_PATTERN = re.compile('(?:^|[/\\\\\'\\"`\\s({<=,:;|&])(?:' + '|'.join(re.escape(component) for component in sorted(COMPUTER_USE_LAUNCHER_COMPONENTS, key=len, reverse=True)) + ')(?=$|[/\\\\\'\\"`\\s)$}>;,<:|&\\]}])')
COMPUTER_USE_LAUNCHER_VALUE_SEPARATOR_PATTERN = re.compile('[/\\\\\'\\"`\\s($<>=,:;|&){}]+')
COMPUTER_USE_EXECUTION_WRAPPERS = frozenset({'bash', 'dash', 'env', 'fish', 'sh', 'zsh'})
LOCAL_MEMORY_CLI_STATE_PATH = local_path_text('@HOME@/.local-memory')
DISALLOWED_EPHEMERAL_MCP_COMMANDS = {'npx', 'uvx', 'bunx', 'pnpm', 'npm', 'yarn', 'bun'}

_REQUIRED_CUA_SERVER = {
    'command': 'node',
    'args': ['scripts/launch.mjs'],
    'enabled': False,
    'enabled_tools': ['js', 'js_reset'],
    'omit_tools_from': ['code_mode', 'deferred'],
    'startup_timeout_sec': 120,
}
_REQUIRED_CUA_FRAGMENTS = (
    'CUA_REPL_NODE_REPL_PATH',
    'NODE_REPL_TRUSTED_SERVICES',
    'browser: "@oai/browser-desktop/service"',
    'sky: "@oai/sky/service"',
)


RETIRED_MEMORY_COMPONENTS = {'local-memory', 'local-memory-mcp', 'localmemory'}


def _memory_command_tokens(value: str) -> list[str]:
    try:
        lexer = shlex.shlex(value, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        return list(lexer)
    except ValueError:
        return [value]


def _retired_memory_component(component: str) -> bool:
    name = component.lower().replace('_', '-').removeprefix('npm:')
    return name.split('@', 1)[0] in RETIRED_MEMORY_COMPONENTS


def _uses_retired_memory(name, server):
    values = [name, server.get('command', '')]
    arguments = server.get('args', [])
    if isinstance(arguments, list):
        values.extend(arguments)
    return any(_retired_memory_component(component)
               for value in values if isinstance(value, str)
               for token in _memory_command_tokens(value)
               for component in Path(token).parts)


def _memory_server_errors(servers):
    if not isinstance(servers, dict):
        return []
    return [
        f'mcp_servers.{name} must not enable the retired Local Memory service'
        for name, server in servers.items()
        if isinstance(server, dict) and server.get('enabled') is not False
        and _uses_retired_memory(name, server)
    ]


def validate_local_memory_cli_policy(config: dict[str, object]) -> list[str]:
    """Reject restored access to the retired Local Memory service."""
    errors = _memory_server_errors(config.get('mcp_servers', {}))
    permissions = config.get('permissions', {})
    profiles = permissions.values() if isinstance(permissions, dict) else ()
    if any(isinstance(profile, dict) and isinstance(profile.get('workspace_roots'), dict)
           and profile['workspace_roots'].get(LOCAL_MEMORY_CLI_STATE_PATH) is True for profile in profiles):
        errors.append('retired Local Memory state must not be a writable root')
    projects = config.get('projects', {})
    if isinstance(projects, dict) and LOCAL_MEMORY_CLI_STATE_PATH in projects:
        errors.append('retired Local Memory state must not be a trusted project')
    return errors


def _launcher_components(value):
    direct = COMPUTER_USE_LAUNCHER_VALUE_SEPARATOR_PATTERN.split(value)
    try:
        shell_tokens = shlex.split(value)
    except ValueError:
        shell_tokens = []
    for token in shell_tokens:
        direct.extend(re.split('[/\\\\]', token))
    return direct


def _launcher_shell_pattern_matches(components):
    extglob_prefixes = ('?(', '*(', '+(', '@(', '!(')
    if any(component.startswith(launcher) and component[len(launcher):].startswith(extglob_prefixes)
           for component in components for launcher in COMPUTER_USE_LAUNCHER_COMPONENTS):
        return True
    glob_components = (component for component in components if any(char in component for char in '*?['))
    return any(fnmatchcase(launcher, component)
               for component in glob_components for launcher in COMPUTER_USE_LAUNCHER_COMPONENTS)


def _contains_computer_use_launcher_component(value: str, *, allow_shell_patterns: bool=False) -> bool:
    """Match launcher names only at executable or path-component boundaries."""
    if COMPUTER_USE_LAUNCHER_BOUNDARY_PATTERN.search(value) is not None:
        return True
    components = _launcher_components(value)
    if any(component in COMPUTER_USE_LAUNCHER_COMPONENTS for component in components):
        return True
    return allow_shell_patterns and _launcher_shell_pattern_matches(components)


def _launcher_arguments(server, command, cwd):
    parts = [command] if isinstance(command, str) else []
    if isinstance(cwd, str):
        parts.append(cwd)
    args = server.get('args')
    if isinstance(args, list):
        parts.extend(str(arg) for arg in args)
    return parts


def _is_computer_use_launcher(server: object) -> bool:
    """Return whether an MCP server starts a known Computer Use runtime."""
    if not isinstance(server, dict):
        return False
    command, cwd = server.get('command'), server.get('cwd')
    parts = _launcher_arguments(server, command, cwd)
    args = server.get('args')
    normalized_args = [str(arg) for arg in args] if isinstance(args, list) else []
    expected_launcher = str(UNIFIED_COMPUTER_USE_PLUGIN_ROOT / 'scripts' / 'launch.mjs')
    if command == str(UNIFIED_COMPUTER_USE_NODE_PATH) and expected_launcher in normalized_args and cwd == str(UNIFIED_COMPUTER_USE_PLUGIN_ROOT):
        return True
    name = Path(command).name if isinstance(command, str) else ''
    return any(_contains_computer_use_launcher_component(part, allow_shell_patterns=index >= (2 if isinstance(cwd, str) else 1) and name in COMPUTER_USE_EXECUTION_WRAPPERS)
               for index, part in enumerate(parts))

def validate_computer_use_mcp_policy(config: dict[str, object]) -> list[str]:
    """Use only the app-managed unified Computer Use plugin."""
    errors: list[str] = []
    mcp_servers = config.get('mcp_servers')
    if isinstance(mcp_servers, dict):
        for server_name, server in mcp_servers.items():
            if not isinstance(server, dict):
                continue
            if server_name in {'computer-use', 'node_repl', 'cua_repl'} or _is_computer_use_launcher(server):
                errors.append(f'mcp_servers.{server_name} must not alias a Computer Use launcher; the desktop app owns runtime registration')
    return errors


def validate_unified_computer_use_runtime_policy(
        config: dict[str, object], discovery_errors: list[str] | tuple[str, ...]=(),
        *, allow_repairable_desktop_plugins: bool=False) -> list[str]:
    """Keep canonical config out of desktop-owned runtime registration."""
    errors = [f'unified Computer Use runtime discovery failed: {error}' for error in discovery_errors] + validate_computer_use_mcp_policy(config)
    plugins = config.get('plugins')
    if allow_repairable_desktop_plugins:
        errors.extend(computer_use_plugin_preservation_errors(config))
    elif isinstance(plugins, dict):
        for plugin_id in DESKTOP_OWNED_COMPUTER_USE_PLUGIN_IDS:
            if plugin_id in plugins:
                errors.append(f'plugins.{plugin_id} must not appear in canonical config; the desktop app owns plugin consent')
    return errors


def is_https_or_local(url: str) -> bool:
    """
    Determine whether a URL uses HTTPS or refers to a local HTTP host.

    Returns:
        `true` if the URL's scheme is `https`, or if the scheme is `http` and the hostname is `127.0.0.1` or `localhost`, `false` otherwise.
    """
    parsed = urlparse(url)
    if parsed.scheme == 'https':
        return True
    return bool(parsed.scheme == 'http' and parsed.hostname in {'127.0.0.1', 'localhost'})


def _cua_manifest_errors(path: Path) -> list[str]:
    errors = []
    try:
        manifest = json.loads(path.read_text(encoding='utf-8'))
        server = manifest['mcpServers']['cua_repl']
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        errors.append(f'unified Computer Use manifest is unavailable or invalid: {exc}')
        server = None
    if not isinstance(server, dict):
        return [*errors, 'unified Computer Use manifest cua_repl must be a table']
    return [*errors, *(
        f'unified Computer Use manifest cua_repl.{key} must be {expected!r}'
        for key, expected in _REQUIRED_CUA_SERVER.items() if server.get(key) != expected
    )]


def _cua_launcher_errors(path: Path) -> list[str]:
    errors = []
    try:
        text = path.read_text(encoding='utf-8')
    except OSError as exc:
        errors.append(f'unified Computer Use launcher is unavailable: {exc}')
        text = ''
    errors.extend(
        f'unified Computer Use launcher must contain {fragment!r}'
        for fragment in _REQUIRED_CUA_FRAGMENTS if fragment not in text
    )
    return errors


def discover_installed_unified_computer_use_contract() -> list[str]:
    """Inspect the bundled descriptor and launcher without running the app."""
    root = UNIFIED_COMPUTER_USE_PLUGIN_ROOT
    errors = _cua_manifest_errors(root / '.mcp.json')
    errors.extend(_cua_launcher_errors(root / 'scripts' / 'launch.mjs'))
    for executable in (UNIFIED_COMPUTER_USE_NODE_PATH, UNIFIED_COMPUTER_USE_NODE_REPL_PATH):
        if not executable.is_file() or not os.access(executable, os.X_OK):
            errors.append(f'unified Computer Use executable is unavailable: {executable}')
    return errors


def _mcp_command_errors(name: str, server: Config) -> list[str]:
    command = server.get('command')
    errors = []
    if not isinstance(command, str) or not command.startswith('/'):
        errors.append(f'mcp server {name!r} command must use an absolute path')
    elif Path(command).name in DISALLOWED_EPHEMERAL_MCP_COMMANDS:
        errors.append(f'mcp server {name!r} uses ephemeral package execution command {Path(command).name!r}; pin an installed binary instead')
    args = server.get('args', [])
    if isinstance(args, list):
        errors.extend(
            f'mcp server {name!r} hides ephemeral package execution command {arg!r} in args; pin an installed binary instead'
            for arg in args if isinstance(arg, str) and Path(arg).name in DISALLOWED_EPHEMERAL_MCP_COMMANDS
        )
    return errors


def _mcp_transport_errors(name: str, server: Config) -> list[str]:
    if 'command' in server:
        return _mcp_command_errors(name, server)
    url = server.get('url')
    if not isinstance(url, str) or not is_https_or_local(url):
        return [f'mcp server {name!r} url must use https or explicit localhost/127.0.0.1 http']
    return []


def _mcp_required_errors(name: str, required: object, counts: Counter[str]) -> list[str]:
    errors = []
    if not isinstance(required, bool):
        errors.append(f'mcp server {name!r} missing boolean required field')
    elif required is True:
        counts['required'] += 1
    if required is not False:
        errors.append(f'mcp_servers.{name}.required must stay false; MCP startup must stay non-blocking')
    return errors


def _validate_active_mcp(name: str, server: Config, counts: Counter[str]) -> list[str]:
    counts['active'] += 1
    if ('command' in server) == ('url' in server):
        return [f'mcp server {name!r} must define exactly one of command or url']
    errors = []
    if 'startup_timeout_sec' not in server:
        errors.append(f'mcp server {name!r} missing startup_timeout_sec')
    errors.extend(_mcp_required_errors(name, server.get('required'), counts))
    errors.extend(_mcp_transport_errors(name, server))
    if 'http_headers' in server:
        errors.append(f'mcp server {name!r} should not use literal http_headers; prefer bearer_token_env_var or env_http_headers')
    return errors


def _mcp_server_errors(name: str, server: object, counts: Counter[str]) -> list[str]:
    if not isinstance(server, dict):
        return [f'mcp server {name!r} must be a table']
    enabled = server.get('enabled', True)
    if not isinstance(enabled, bool):
        return [f'mcp server {name!r} enabled must be boolean when provided']
    if not enabled:
        counts['disabled'] += 1
        return [f'mcp_servers.{name}.enabled must stay true; configured MCP servers remain available']
    return _validate_active_mcp(name, server, counts)


def validate_mcp_servers(data: Config) -> tuple[list[str], list[str]]:
    """Validate transport and summarize active, disabled, and required servers."""
    servers = data.get('mcp_servers', {})
    if not isinstance(servers, dict) or not servers:
        return ['config.toml must define one or more active mcp_servers'], []
    counts: Counter[str] = Counter()
    errors = []
    for name, server in sorted(servers.items()):
        errors.extend(_mcp_server_errors(name, server, counts))
    notes = [f'{label}_mcp_servers={counts[label]}' for label in ('active', 'disabled', 'required')]
    return errors, notes
