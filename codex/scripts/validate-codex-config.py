"""Validate solo-dev Codex config governance and MCP hygiene."""
from __future__ import annotations

from migration_scope import deployment_module, local_path_text, require_policy_path, require_policy_scope

require_policy_scope()
import argparse  # noqa: E402
import os  # noqa: E402
import sys  # noqa: E402
from importlib import import_module  # noqa: E402
from importlib.util import module_from_spec, spec_from_file_location  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

from desktop_compatibility import DESKTOP_OWNED_COMPUTER_USE_PLUGIN_IDS  # noqa: E402

def _load_config_policy(filename: str, label: str):
    path = Path(__file__).resolve().with_name(filename)
    if path.is_symlink():
        raise ValueError(f'{label} source must not be a symlink')
    admitted = require_policy_path(path)
    spec = spec_from_file_location(f'dots_{path.stem}', admitted)
    if spec is None or spec.loader is None:
        raise ValueError(f'{label} source is unavailable')
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_PERMISSION_POLICY = _load_config_policy('config_permission_policy.py', 'Config permission policy')
_MARKETPLACE_POLICY = _load_config_policy('config_marketplace_policy.py', 'Config marketplace policy')
_PROFILE_POLICY = _load_config_policy('config_profile_policy.py', 'Config profile policy')
_PROJECT_POLICY = _load_config_policy('config_project_policy.py', 'Config project policy')
_GOVERNANCE_POLICY = _load_config_policy('config_governance_policy.py', 'Config governance policy')
_MCP_POLICY = _load_config_policy('config_mcp_policy.py', 'Config MCP policy')
_PROJECTION_POLICY = _load_config_policy('config_projection_policy.py', 'Config projection policy')
discover_installed_unified_computer_use_contract = _MCP_POLICY.discover_installed_unified_computer_use_contract
validate_local_memory_cli_policy = _MCP_POLICY.validate_local_memory_cli_policy
validate_mcp_servers = _MCP_POLICY.validate_mcp_servers
validate_unified_computer_use_runtime_policy = _MCP_POLICY.validate_unified_computer_use_runtime_policy
SYSTEM_AGENT_TABLE_KEYS = _GOVERNANCE_POLICY.SYSTEM_AGENT_TABLE_KEYS
feature_enabled = _GOVERNANCE_POLICY.feature_enabled
root_approval_policy_is_allowed = _GOVERNANCE_POLICY.root_approval_policy_is_allowed
validate_agent_registry = _GOVERNANCE_POLICY.validate_agent_registry
validate_feature_table = _GOVERNANCE_POLICY.validate_feature_table
validate_mcp_tool_approval_modes = _GOVERNANCE_POLICY.validate_mcp_tool_approval_modes
validate_multi_agent_v2_schema_policy = _GOVERNANCE_POLICY.validate_multi_agent_v2_schema_policy
validate_root_approvals_reviewer = _GOVERNANCE_POLICY.validate_root_approvals_reviewer
canonical_paths_match = _PROJECT_POLICY.canonical_paths_match
classify_trusted_project_blast_radius = _PROJECT_POLICY.classify_trusted_project_blast_radius
validate_allowed_project_local_config = _PROJECT_POLICY.validate_allowed_project_local_config
validate_no_project_local_configs = _PROJECT_POLICY.validate_no_project_local_configs
EXPECTED_PROFILE_NAMES = _PROFILE_POLICY.EXPECTED_PROFILE_NAMES
BUILTIN_APPROVALS_REVIEWERS = _PROFILE_POLICY.BUILTIN_APPROVALS_REVIEWERS
validate_default_auto_review_policy = _PROFILE_POLICY.validate_default_auto_review_policy
validate_oss_profile_contracts = _PROFILE_POLICY.validate_oss_profile_contracts
validate_oss_profile_isolation = _PROFILE_POLICY.validate_oss_profile_isolation
ValidationResourceError = _MARKETPLACE_POLICY.ValidationResourceError
_discover_allowed_plugin_ids = _MARKETPLACE_POLICY._discover_allowed_plugin_ids
plugin_id_is_allowed = _MARKETPLACE_POLICY.plugin_id_is_allowed
AUTH_ENV_FIFO_PATH = _PERMISSION_POLICY.AUTH_ENV_FIFO_PATH
COREPACK_CACHE_PATH = _PERMISSION_POLICY.COREPACK_CACHE_PATH
DESKTOP_RUNTIME_ENV_NAMES = _PERMISSION_POLICY.DESKTOP_RUNTIME_ENV_NAMES
EDIT_PERMISSION_PROFILE_NAMES = _PERMISSION_POLICY.EDIT_PERMISSION_PROFILE_NAMES
KNOWN_PERMISSION_PROFILE_NAMES = _PERMISSION_POLICY.KNOWN_PERMISSION_PROFILE_NAMES
LEGACY_NODE_REPL_ENV_KEYS = _PERMISSION_POLICY.LEGACY_NODE_REPL_ENV_KEYS
NETWORKED_PERMISSION_PROFILES = _PERMISSION_POLICY.NETWORKED_PERMISSION_PROFILES
ONEPASSWORD_SSH_AGENT_SOCKET = _PERMISSION_POLICY.ONEPASSWORD_SSH_AGENT_SOCKET
READONLY_PERMISSION_PROFILE_NAMES = _PERMISSION_POLICY.READONLY_PERMISSION_PROFILE_NAMES
ROOT_PERMISSION_PROFILE_NAME = _PERMISSION_POLICY.ROOT_PERMISSION_PROFILE_NAME
RETIRED_MACOS_ONEPASSWORD_SOCKET = _PERMISSION_POLICY.RETIRED_MACOS_ONEPASSWORD_SOCKET
active_permission_profile = _PERMISSION_POLICY.active_permission_profile
enabled_http_mcp_hosts = _PERMISSION_POLICY.enabled_http_mcp_hosts
permission_profile_workspace_roots = _PERMISSION_POLICY.permission_profile_workspace_roots
permission_write_entries = _PERMISSION_POLICY.permission_write_entries
validate_auth_environment_fifo_isolation = _PERMISSION_POLICY.validate_auth_environment_fifo_isolation
validate_auth_environment_routing_id = _PERMISSION_POLICY.validate_auth_environment_routing_id
validate_browser_runtime_policy = _PERMISSION_POLICY.validate_browser_runtime_policy
validate_codex_session_evidence_access = _PERMISSION_POLICY.validate_codex_session_evidence_access
validate_config_maintenance_write_access = _PERMISSION_POLICY.validate_config_maintenance_write_access
validate_default_signing_socket_absence = _PERMISSION_POLICY.validate_default_signing_socket_absence
validate_hook_dependency_isolation = _PERMISSION_POLICY.validate_hook_dependency_isolation
validate_mcp_network_access = _PERMISSION_POLICY.validate_mcp_network_access
validate_no_retired_macos_1password_socket = _PERMISSION_POLICY.validate_no_retired_macos_1password_socket
validate_permission_profile_network = _PERMISSION_POLICY.validate_permission_profile_network
validate_root_permission_profile_policy = _PERMISSION_POLICY.validate_root_permission_profile_policy
validate_shell_environment_policy = _PERMISSION_POLICY.validate_shell_environment_policy
validate_tool_cache_write_access = _PERMISSION_POLICY.validate_tool_cache_write_access


try:
    import tomllib
except ModuleNotFoundError:
    tomllib = import_module('tomli')
SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = deployment_module().ROOT / 'codex' if deployment_module() is not None else SCRIPT_DIR.parent
CONFIG_PATH = REPO_ROOT / 'config.toml'
CONFIG_SCHEMA_PATH = REPO_ROOT / 'schemas' / 'config.schema.json'
CODEX_SOURCE_SCHEMA_PATH = Path(os.environ.get('CODEX_SOURCE_SCHEMA_PATH', Path.home() / 'dev' / 'codex' / 'codex-rs' / 'core' / 'config.schema.json')).expanduser()
CANON_ROOT_DEFAULT = Path(local_path_text('@HOME@/dev/dots/codex'))
HOME_PROJECTION_SOURCE_ROOT = Path(os.environ.get('CODEX_CONFIG_SOURCE_ROOT', CANON_ROOT_DEFAULT if CANON_ROOT_DEFAULT.exists() else REPO_ROOT)).expanduser()
CANONICAL_AGENTS_MANIFEST_PATH = HOME_PROJECTION_SOURCE_ROOT / 'agents' / 'manifest.json'
FORBIDDEN_GLOBAL_PROFILE_NAMES = {'custom'}
VALID_REASONING_EFFORTS = {'low', 'medium', 'high', 'xhigh'}
REQUIRED_FEATURES_TRUE = {'unified_exec', 'memories', 'runtime_metrics', 'code_mode', 'code_mode_only'}
REQUIRED_MULTI_AGENT_FEATURES_TRUE = {'multi_agent_v2'}
REQUIRED_MULTI_AGENT_FEATURES_FALSE: set[str] = set()
REQUIRED_HOOK_FEATURE_KEYS_TRUE = {'hooks'}
ROOT_TABLE_NAME = '<root>'
DUPLICATE_SINGLETON_KEYS = {'approval_policy', 'approvals_reviewer', 'model', 'model_provider', 'profile', 'sandbox_mode'}

def configured_agent_role_names(agents: object) -> set[str]:
    """Return configured role-object names, excluding [agents] system settings."""
    if not isinstance(agents, dict):
        return set()
    return {role_name for role_name, role_config in agents.items() if isinstance(role_name, str) and role_name not in SYSTEM_AGENT_TABLE_KEYS and (role_name != 'enabled') and isinstance(role_config, dict)}
CONFIG_TOML_TOP_LEVEL_KEYS = {'model', 'review_model', 'model_provider', 'model_context_window', 'model_auto_compact_token_limit', 'approval_policy', 'approvals_reviewer', 'shell_environment_policy', 'allow_login_shell', 'sandbox_mode', 'sandbox_workspace_write', 'default_permissions', 'permissions', 'notify', 'instructions', 'developer_instructions', 'include_permissions_instructions', 'include_apps_instructions', 'include_environment_context', 'model_instructions_file', 'compact_prompt', 'commit_attribution', 'forced_chatgpt_workspace_id', 'forced_login_method', 'cli_auth_credentials_store', 'mcp_servers', 'mcp_oauth_credentials_store', 'mcp_oauth_callback_port', 'mcp_oauth_callback_url', 'model_providers', 'project_doc_max_bytes', 'project_doc_fallback_filenames', 'tool_output_token_limit', 'background_terminal_max_timeout', 'js_repl_node_path', 'js_repl_node_module_dirs', 'zsh_path', 'profile', 'profiles', 'history', 'sqlite_home', 'log_dir', 'file_opener', 'tui', 'hide_agent_reasoning', 'show_raw_agent_reasoning', 'model_reasoning_effort', 'plan_mode_reasoning_effort', 'model_reasoning_summary', 'model_verbosity', 'model_supports_reasoning_summaries', 'model_catalog_json', 'personality', 'service_tier', 'chatgpt_base_url', 'openai_base_url', 'audio', 'experimental_realtime_ws_base_url', 'experimental_realtime_ws_model', 'realtime', 'experimental_realtime_ws_backend_prompt', 'experimental_realtime_ws_startup_context', 'experimental_realtime_start_instructions', 'projects', 'web_search', 'tools', 'tool_suggest', 'agents', 'memories', 'skills', 'plugins', 'marketplaces', 'feature', 'features', 'suppress_unstable_features_warning', 'ghost_snapshot', 'project_root_markers', 'check_for_update_on_startup', 'disable_paste_burst', 'analytics', 'feedback', 'apps', 'otel', 'windows', 'windows_wsl_setup_acknowledged', 'notice', 'experimental_instructions_file', 'experimental_compact_prompt_file', 'experimental_use_unified_exec_tool', 'experimental_use_freeform_apply_patch', 'oss_provider'}

def validate_top_level_reasoning_effort(config: dict[str, object]) -> list[str]:
    """
    Validate supported values for plan-mode reasoning effort at the config root.

    Parameters:
        config (dict[str, object]): Parsed root config table.

    Returns:
        list[str]: Validation errors for unsupported values.
    """
    errors: list[str] = []
    effort = config.get('plan_mode_reasoning_effort')
    if effort is not None and (not isinstance(effort, str) or effort not in VALID_REASONING_EFFORTS):
        errors.append(f'plan_mode_reasoning_effort must be one of {sorted(VALID_REASONING_EFFORTS)}')
    return errors

def validate_root_model(config: dict[str, object]) -> list[str]:
    """Allow the root model to be omitted, while rejecting blank or non-string values."""
    root_model = config.get('model')
    if root_model is not None and (not isinstance(root_model, str) or not root_model.strip()):
        return ['root model must be a non-empty string when provided']
    return []

def validate_goal_feature(config: dict[str, object]) -> list[str]:
    """Require the root-level goals feature to be enabled."""
    features = config.get('features')
    if not isinstance(features, dict):
        return ['[features] table must exist with goals = true']
    if features.get('goals') is not True:
        return ['features.goals must stay true']
    return []


def _toml_header(line: str, array_counts: dict[str, int]) -> str | None:
    if line.startswith('[[') and ']]' in line:
        name = line[2:line.index(']]')].strip()
        array_counts[name] = array_counts.get(name, 0) + 1
        return f'{name}[{array_counts[name]}]'
    if line.startswith('[') and ']' in line:
        return line[1:line.index(']')].strip()
    return None


def _singleton_assignment(line: str) -> str | None:
    if '=' not in line:
        return None
    name = line.split('=', 1)[0].strip().strip('"')
    return name if name in DUPLICATE_SINGLETON_KEYS else None


def detect_duplicate_singleton_keys(raw_toml: str) -> list[str]:
    """Keep first-occurrence locations for table-local singleton diagnostics."""
    table, array_counts, seen, warnings = ROOT_TABLE_NAME, {}, {}, []
    for number, raw_line in enumerate(raw_toml.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue
        if (header := _toml_header(line, array_counts)) is not None:
            table = header
            continue
        if (key := _singleton_assignment(line)) is not None:
            first = seen.setdefault((table, key), number)
            if first != number:
                warnings.append(f'warning: duplicate_singleton_key table={table!r} key={key!r} lines={first},{number}')
    return warnings

def approvals_reviewer_is_valid(approvals_reviewer: object, valid_agent_roles: set[str]) -> bool:
    return _GOVERNANCE_POLICY.approvals_reviewer_is_valid(
        approvals_reviewer, valid_agent_roles, BUILTIN_APPROVALS_REVIEWERS,
    )

def validate_prompt_customization(config: dict[str, object]) -> list[str]:
    return _PROJECT_POLICY.validate_prompt_customization(config, HOME_PROJECTION_SOURCE_ROOT)

def validate_app_approvals_reviewers(data: dict[str, object]) -> list[str]:
    return _GOVERNANCE_POLICY.validate_app_approvals_reviewers(data, BUILTIN_APPROVALS_REVIEWERS)


def validate_config_schema_feature_flags() -> list[str]:
    return _GOVERNANCE_POLICY.validate_config_schema_feature_flags(CONFIG_SCHEMA_PATH, ValidationResourceError)


def validate_app_tool_approval_schema_parity(notes: list[str] | None=None) -> list[str]:
    return _GOVERNANCE_POLICY.validate_app_tool_approval_schema_parity(
        CONFIG_SCHEMA_PATH, CODEX_SOURCE_SCHEMA_PATH, ValidationResourceError, notes,
    )

def profile_config_path(profile_name: str) -> Path:
    """Return the repository path for a standalone profile config."""
    return REPO_ROOT / f'{profile_name}.config.toml'

def load_profile_configs(errors: list[str]) -> dict[str, dict[str, object]]:
    return _PROFILE_POLICY.load_profile_configs(REPO_ROOT, errors)

def validate_forbidden_global_profiles(*, include_home: bool=True) -> list[str]:
    """Reject workstation-global profile files that Jamie intentionally does not use."""
    errors: list[str] = []
    for name in sorted(FORBIDDEN_GLOBAL_PROFILE_NAMES):
        repo_path = profile_config_path(name)
        home_path = Path.home() / '.codex' / f'{name}.config.toml'
        if repo_path.exists() or repo_path.is_symlink():
            errors.append(f"{repo_path.name} is forbidden; Jamie's global config uses no custom profile")
        if include_home and (home_path.exists() or home_path.is_symlink()):
            errors.append(f"{home_path} is forbidden; Jamie's global config uses no custom profile")
    return errors
def validate_profile_configs(profiles: dict[str, dict[str, object]], root_model: object,
                             valid_agent_roles: set[str], errors: list[str]) -> None:
    _PROFILE_POLICY.validate_profile_configs(
        profiles, root_model, errors, permission_names=KNOWN_PERMISSION_PROFILE_NAMES,
        valid_reviewer=lambda reviewer: approvals_reviewer_is_valid(reviewer, valid_agent_roles),
        validate_features=validate_feature_table,
    )


def validate_profile_mcp_transports(profiles: dict[str, dict[str, object]], errors: list[str]) -> None:
    _PROFILE_POLICY.validate_profile_mcp_transports(
        profiles, errors, validate_ownership=validate_unified_computer_use_runtime_policy,
    )

def _validate_runtime_config_fields(config: dict[str, object]) -> list[str]:
    errors = validate_auth_environment_routing_id(config)
    errors.extend(validate_default_signing_socket_absence(config, label='~/.codex/config.toml'))
    return errors


def _validate_projection(snapshot_only: bool, errors: list[str]) -> None:
    paths = _PROJECTION_POLICY.ProjectionPaths(REPO_ROOT, HOME_PROJECTION_SOURCE_ROOT, Path.home() / '.codex')
    errors.extend(_PROJECTION_POLICY.projection_source_errors(paths))
    if snapshot_only:
        return
    errors.extend(_PROJECTION_POLICY.validate_home_config_projection(paths, _validate_runtime_config_fields))
    errors.extend(_PROJECTION_POLICY.validate_profile_projection(
        EXPECTED_PROFILE_NAMES, paths, installed=deployment_module() is not None,
        paths_match=canonical_paths_match,
    ))
    errors.extend(_PROJECTION_POLICY.validate_runtime_hooks(paths))
    errors.extend(_PROJECTION_POLICY.validate_runtime_agents(paths.runtime))


def _validate_root_approvals(data: dict[str, object], errors: list[str]) -> None:
    if not root_approval_policy_is_allowed(data.get('approval_policy')):
        errors.append('root approval_policy must stay never, on-request, or reject with all required review gates true')
    errors.extend(validate_root_approvals_reviewer(data))
    errors.extend(validate_app_approvals_reviewers(data))
    errors.extend(validate_mcp_tool_approval_modes(data))
    errors.extend(validate_root_permission_profile_policy(data))
    if data.get('web_search') != 'cached':
        errors.append('root web_search must stay cached')


def _validate_root_runtime(data: dict[str, object], runtime_snapshot: bool, errors: list[str]) -> None:
    checks = (
        validate_root_model, validate_top_level_reasoning_effort, validate_goal_feature,
        validate_codex_session_evidence_access, validate_tool_cache_write_access,
        validate_hook_dependency_isolation, validate_config_maintenance_write_access,
        validate_auth_environment_fifo_isolation, validate_browser_runtime_policy,
    )
    for check in checks:
        errors.extend(check(data))
    errors.extend(validate_unified_computer_use_runtime_policy(
        data, allow_repairable_desktop_plugins=runtime_snapshot))
    errors.extend(validate_mcp_network_access(data))
    errors.extend(validate_no_retired_macos_1password_socket(data))
    errors.extend(validate_local_memory_cli_policy(data))


def _validate_project_policy(data: dict[str, object], errors: list[str], notes: list[str]) -> None:
    notes.extend(classify_trusted_project_blast_radius(data))
    errors.extend(validate_prompt_customization(data))
    validate_default_auto_review_policy(data, 'root config', errors)
    errors.extend(validate_config_schema_feature_flags())
    if 'profile' in data:
        errors.append('top-level profile selector is no longer supported; use --profile with ~/.codex/<profile>.config.toml')
    if 'profiles' in data:
        errors.append('legacy [profiles.*] tables are no longer supported; move each profile to <profile>.config.toml')
    errors.extend(validate_shell_environment_policy(data))


def _validate_history_and_telemetry(data: dict[str, Any], errors: list[str]) -> None:
    history = data.get('history', {})
    if history.get('persistence') != 'save-all':
        errors.append('history.persistence should stay save-all unless intentionally changed')
    max_bytes = history.get('max_bytes')
    if not isinstance(max_bytes, int) or max_bytes <= 0:
        errors.append('history.max_bytes must be a positive integer')
    otel = data.get('otel', {})
    if otel.get('log_user_prompt') is not False:
        errors.append('otel.log_user_prompt must stay false')
    endpoint = otel.get('exporter', {}).get('otlp-http', {}).get('endpoint')
    if not isinstance(endpoint, str) or not endpoint.startswith('http://127.0.0.1:'):
        errors.append('otel exporter endpoint should point at a local collector on 127.0.0.1')


def _required_feature_errors(features: dict[str, object]) -> list[str]:
    groups = (
        (REQUIRED_FEATURES_TRUE, True, 'must stay true'),
        (REQUIRED_MULTI_AGENT_FEATURES_TRUE, True, 'must stay true for multi-agent runtime stability'),
        (REQUIRED_MULTI_AGENT_FEATURES_FALSE, False, 'must stay false until its runtime guard is resolved'),
        (REQUIRED_HOOK_FEATURE_KEYS_TRUE, True, 'must stay true for current hooks behavior'),
    )
    errors = []
    for keys, required, message in groups:
        for key in sorted(keys):
            meets_requirement = feature_enabled(features, key) if required else features.get(key) is False
            if not meets_requirement:
                errors.append(f'features.{key} {message}')
    return errors


def _validate_root_features(data: dict[str, object], errors: list[str]) -> dict:
    features = validate_feature_table(data.get('features', {}), label='features', errors=errors)
    errors.extend(_required_feature_errors(features))
    errors.extend(validate_multi_agent_v2_schema_policy(features))
    if features.get('exec_permission_approvals') is not True and features.get('request_permissions') is not True:
        errors.append('features.exec_permission_approvals (or legacy features.request_permissions) must stay true')
    return features


def _validate_profiles_and_agents(data: dict[str, object], snapshot_only: bool,
                                  errors: list[str], notes: list[str]) -> int:
    valid_roles = configured_agent_role_names(data.get('agents', {}))
    errors.extend(validate_app_tool_approval_schema_parity(notes))
    errors.extend(validate_forbidden_global_profiles(include_home=not snapshot_only))
    if not snapshot_only:
        errors.extend(validate_no_project_local_configs())
    profiles = load_profile_configs(errors)
    validate_profile_configs(profiles, data.get('model'), valid_roles, errors)
    validate_profile_mcp_transports(profiles, errors)
    validate_oss_profile_isolation(profiles, errors)
    errors.extend(validate_agent_registry(data))
    notes.append('desktop_named_role_registry=retired')
    return len(profiles)


def _validate_plugin(name: str, plugin: object, allowed: set[str], runtime_snapshot: bool) -> str | None:
    if not isinstance(name, str) or not name.strip():
        return 'plugins keys must be non-empty strings'
    runtime_desktop_plugin = runtime_snapshot and name in DESKTOP_OWNED_COMPUTER_USE_PLUGIN_IDS
    if not runtime_desktop_plugin and not plugin_id_is_allowed(name, allowed):
        return f'plugin {name!r} is not in allowed plugin IDs: {sorted(allowed)}'
    if not isinstance(plugin, dict):
        return f'plugin {name!r} must be a table'
    if not isinstance(plugin.get('enabled'), bool):
        return f'plugin {name!r} missing boolean enabled field'
    return None


def _validate_plugin_tables(plugins: dict, allowed: set[str], runtime_snapshot: bool,
                            errors: list[str]) -> int:
    count = 0
    for name, plugin in sorted(plugins.items()):
        if error := _validate_plugin(name, plugin, allowed, runtime_snapshot):
            errors.append(error)
        else:
            count += 1
    return count


def _validate_plugins(data: dict[str, object], features: dict[str, object], runtime_snapshot: bool,
                      errors: list[str], notes: list[str]) -> None:
    allowed, sources, discovery_errors = _discover_allowed_plugin_ids(data.get('marketplaces'))
    notes.append('plugin_allowlist_sources=' + ', '.join(sources))
    errors.extend(discovery_errors)
    plugins = data.get('plugins')
    if plugins is None:
        notes.append('plugins=0')
    elif not isinstance(plugins, dict):
        errors.append('plugins must be a table when provided')
    else:
        if features.get('plugins') is not True:
            errors.append('features.plugins must stay true when [plugins] entries are configured')
        notes.append('plugin_hooks=' + ('enabled' if features.get('plugin_hooks') is True else 'disabled'))
        notes.append(f'plugins={_validate_plugin_tables(plugins, allowed, runtime_snapshot, errors)}')


def _render_validation(data: dict[str, object], profile_count: int, snapshot_only: bool,
                       errors: list[str], notes: list[str]) -> int:
    if errors:
        print('[validate-codex-config] validation failed')
        for error in errors:
            print(f'  - {error}')
        return 69 if snapshot_only and any(isinstance(item, ValidationResourceError) for item in errors) else 1
    print('[validate-codex-config] OK')
    print(f'  - profiles={profile_count}')
    servers = data.get('mcp_servers', {})
    print(f"  - mcp_servers={len(servers) if isinstance(servers, dict) else 0}")
    for note in notes:
        print(f'  - {note}')
    return 0


def _validate_config(data: dict[str, object], raw: str, snapshot: bool, runtime_snapshot: bool) -> int:
    errors: list[str] = []
    notes = detect_duplicate_singleton_keys(raw)
    _validate_projection(snapshot, errors)
    _validate_root_approvals(data, errors)
    _validate_root_runtime(data, runtime_snapshot, errors)
    _validate_project_policy(data, errors, notes)
    _validate_history_and_telemetry(data, errors)
    features = _validate_root_features(data, errors)
    profile_count = _validate_profiles_and_agents(data, snapshot, errors, notes)
    mcp_errors, mcp_notes = validate_mcp_servers(data)
    errors.extend(mcp_errors)
    notes.extend(mcp_notes)
    _validate_plugins(data, features, runtime_snapshot, errors, notes)
    return _render_validation(data, profile_count, snapshot, errors, notes)


def main(raw_config: str | None=None, *, runtime_snapshot: bool=False) -> int:
    """Validate tracked policy or the provided canonical or runtime snapshot."""
    snapshot = raw_config is not None
    try:
        raw = CONFIG_PATH.read_text(encoding='utf-8') if raw_config is None else raw_config
        data = tomllib.loads(raw)
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        print(f'[validate-codex-config] invalid TOML: {exc}')
        return 1
    return _validate_config(data, raw, snapshot, runtime_snapshot)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    snapshot = parser.add_mutually_exclusive_group()
    snapshot.add_argument('--config-stdin', action='store_true',
                          help='Validate a canonical config snapshot with all normal policy checks')
    snapshot.add_argument('--runtime-config-stdin', action='store_true',
                          help='Validate a repaired runtime snapshot including its bounded Desktop marker')
    arguments = parser.parse_args()
    from_stdin = arguments.config_stdin or arguments.runtime_config_stdin
    result = main(sys.stdin.read() if from_stdin else None,
                  runtime_snapshot=arguments.runtime_config_stdin)
    raise SystemExit(65 if from_stdin and result == 1 else result)
