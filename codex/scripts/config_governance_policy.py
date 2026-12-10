"""Validate config approval, feature, schema and agent registry contracts."""

from __future__ import annotations

import json
from pathlib import Path


Config = dict[str, object]

LEGACY_APPROVALS_REVIEWERS = {'guardian_subagent'}
APP_TOOL_APPROVAL_MODES = {'auto', 'prompt', 'writes', 'approve'}
REQUIRED_MCP_TOOL_APPROVALS = {
    ('github', 'add_issue_comment'): 'prompt',
    ('github', 'create_pull_request'): 'prompt',
    ('github', 'create_pull_request_review'): 'prompt',
    ('github', 'get_file_contents'): 'approve',
    ('github', 'get_pull_request'): 'approve',
    ('github', 'get_pull_request_comments'): 'approve',
    ('github', 'get_pull_request_reviews'): 'approve',
    ('github', 'get_pull_request_status'): 'approve',
    ('github', 'list_pull_requests'): 'approve',
    ('github', 'push_files'): 'prompt',
    ('linear', 'save_comment'): 'approve',
    ('openaiDeveloperDocs', 'fetch_openai_doc'): 'approve',
    ('openaiDeveloperDocs', 'search_openai_docs'): 'approve',
}
REQUIRED_REJECT_APPROVAL_KEYS = {'sandbox_approval', 'rules', 'mcp_elicitations'}
REMOVED_OR_NOOP_FEATURE_KEYS = {'apply_patch_freeform', 'codex_git_commit', 'enable_fanout', 'guardian_approval', 'image_detail_original', 'js_repl', 'js_repl_tools_only', 'personality', 'plugin_hooks', 'realtime_conversation', 'responses_websockets', 'responses_websockets_v2', 'skill_env_var_dependency_prompt', 'sqlite', 'tool_search', 'undo'}
UNSUPPORTED_LOCAL_FEATURE_KEYS = {'apps_mcp_gateway', 'auto_review', 'child_agents_md', 'general_analytics', 'multi_agent_mcp_gateway', 'request_user_input', 'smart_approvals', 'voice_transcription'}
SYSTEM_AGENT_TABLE_KEYS = {'interrupt_message', 'job_max_runtime_seconds', 'max_depth', 'max_threads'}


def approvals_reviewer_is_valid(reviewer: object, roles: set[str], builtin_reviewers: set[str]) -> bool:
    """Resolve a built-in reviewer or an explicitly defined role."""
    if not isinstance(reviewer, str) or reviewer in LEGACY_APPROVALS_REVIEWERS:
        return False
    return reviewer in builtin_reviewers or reviewer in roles


def root_approval_policy_is_allowed(value: object) -> bool:
    """Accept the repository approval modes and fully specified rejection policy."""
    if value in {'never', 'on-request'}:
        return True
    if not isinstance(value, dict):
        return False
    reject = value.get('reject')
    return isinstance(reject, dict) and all(
        reject.get(key) is True for key in REQUIRED_REJECT_APPROVAL_KEYS
    )


def validate_root_approvals_reviewer(data: Config) -> list[str]:
    if data.get('approvals_reviewer') == 'auto_review':
        return []
    return ['root approvals_reviewer must stay auto_review; guardian_subagent is retired']


def _default_app_errors(app: object) -> list[str]:
    if not isinstance(app, dict):
        return ['apps._default must stay configured for app approval defaults']
    if app.get('approvals_reviewer') != 'auto_review':
        return ['apps._default.approvals_reviewer must stay auto_review']
    return [
        f'apps._default.{key} must stay {expected}'
        for key, expected, valid in (
            ('default_tools_approval_mode', 'prompt', app.get('default_tools_approval_mode') == 'prompt'),
            ('destructive_enabled', 'false', app.get('destructive_enabled') is False),
            ('open_world_enabled', 'false', app.get('open_world_enabled') is False),
        ) if not valid
    ]


def _app_tool_errors(prefix: str, tools: object) -> list[str]:
    if tools is None:
        return []
    if not isinstance(tools, dict):
        return [f'{prefix} must be a table']
    errors = []
    for name, tool in tools.items():
        if not isinstance(tool, dict):
            errors.append(f'{prefix}.{name} must be a table')
            continue
        mode = tool.get('approval_mode')
        if mode is not None and mode not in APP_TOOL_APPROVAL_MODES:
            errors.append(f'{prefix}.{name}.approval_mode must be one of {sorted(APP_TOOL_APPROVAL_MODES)}')
    return errors


def _app_errors(name: str, app: object, builtin_reviewers: set[str]) -> list[str]:
    label = f'apps.{name}'
    if not isinstance(app, dict):
        return [f'{label} must be a table']
    errors = []
    reviewer, mode = app.get('approvals_reviewer'), app.get('default_tools_approval_mode')
    if reviewer is not None and reviewer not in builtin_reviewers:
        errors.append(f'{label}.approvals_reviewer must be one of {sorted(builtin_reviewers)}')
    if mode is not None and mode not in APP_TOOL_APPROVAL_MODES:
        errors.append(f'{label}.default_tools_approval_mode must be one of {sorted(APP_TOOL_APPROVAL_MODES)}')
    return [*errors, *_app_tool_errors(label + '.tools', app.get('tools'))]


def validate_app_approvals_reviewers(data: Config, builtin_reviewers: set[str]) -> list[str]:
    apps = data.get('apps')
    if not isinstance(apps, dict):
        return []
    errors = _default_app_errors(apps.get('_default'))
    for name, app in apps.items():
        errors.extend(_app_errors(name, app, builtin_reviewers))
    return errors


def _mcp_tool_approval_error(servers: Config, server_name: str, tool_name: str, expected: str) -> str | None:
    if server_name == 'github' and server_name not in servers:
        return None
    server = servers.get(server_name)
    if not isinstance(server, dict):
        return f'mcp server {server_name!r} must stay configured'
    tools = server.get('tools')
    if not isinstance(tools, dict):
        return f'mcp_servers.{server_name}.tools must stay configured'
    tool = tools.get(tool_name)
    if not isinstance(tool, dict):
        return f'mcp_servers.{server_name}.tools.{tool_name} must stay configured'
    if tool.get('approval_mode') != expected:
        return f'mcp_servers.{server_name}.tools.{tool_name}.approval_mode must stay {expected}'
    return None


def validate_mcp_tool_approval_modes(data: Config) -> list[str]:
    servers = data.get('mcp_servers')
    if not isinstance(servers, dict):
        return []
    return [
        error for (server, tool), expected in sorted(REQUIRED_MCP_TOOL_APPROVALS.items())
        if (error := _mcp_tool_approval_error(servers, server, tool, expected)) is not None
    ]


def _valid_context_management(value: object) -> bool:
    if isinstance(value, bool):
        return True
    return (
        isinstance(value, dict) and not (set(value) - {'experimental_mode'})
        and all(isinstance(item, bool) for item in value.values())
    )


def _deprecated_feature_errors(features: Config, label: str) -> list[str]:
    return [
        f'{label}.{old} is deprecated; use {label}.{current}'
        for old, current in (('codex_hooks', 'hooks'), ('multi_agent', 'multi_agent_v2'))
        if old in features
    ]


def validate_feature_table(features: object, *, label: str, errors: list[str]) -> Config:
    if not isinstance(features, dict):
        errors.append(f'{label} must be a table')
        return {}
    for key in sorted(UNSUPPORTED_LOCAL_FEATURE_KEYS & set(features)):
        errors.append(f'{label}.{key} is not a live Codex feature key; remove it or map it to a current feature')
    for key in sorted(REMOVED_OR_NOOP_FEATURE_KEYS & set(features)):
        errors.append(f'{label}.{key} is removed or ignored by the live Codex feature registry')
    errors.extend(_deprecated_feature_errors(features, label))
    if 'context_management' in features and not _valid_context_management(features['context_management']):
        errors.append(f'{label}.context_management must be a boolean or a table containing only boolean experimental_mode')
    return features


def _schema_legacy_feature_error(properties: object) -> str | None:
    if not isinstance(properties, dict):
        return 'schemas/config.schema.json must define properties.features.properties'
    if 'codex_hooks' in properties:
        return 'schemas/config.schema.json must not advertise deprecated features.codex_hooks; use features.hooks'
    if 'guardian_approval' in properties:
        return 'schemas/config.schema.json must not advertise legacy features.guardian_approval; use features.auto_review'
    if removed := sorted(REMOVED_OR_NOOP_FEATURE_KEYS & properties.keys()):
        return 'schemas/config.schema.json must not advertise removed or ignored feature keys: ' + ', '.join(removed)
    return None


_CONTEXT_MANAGEMENT_REF = {'$ref': '#/definitions/ContextManagementConfigToml'}


def _feature_location_errors(location: str, properties: object) -> list[str]:
    errors = []
    entries = properties if isinstance(properties, dict) else {}
    if 'multi_agent' in entries:
        errors.append(f'schemas/config.schema.json must not advertise deprecated {location}.properties.multi_agent')
    if location.startswith('definitions') and REMOVED_OR_NOOP_FEATURE_KEYS & entries.keys():
        errors.append(f'schemas/config.schema.json must not advertise removed features under {location}.properties')
    expected = {'$ref': '#/definitions/FeatureToml_for_ContextManagementConfigToml'}
    if entries.get('context_management') != expected:
        errors.append(f'schemas/config.schema.json must reference FeatureToml_for_ContextManagementConfigToml at {location}.properties.context_management')
    return errors


def _is_closed_context_table(table: object) -> bool:
    if not isinstance(table, dict) or table.get('type') != 'object' or table.get('additionalProperties') is not False:
        return False
    properties = table.get('properties')
    if not isinstance(properties, dict) or set(properties) != {'experimental_mode'}:
        return False
    mode = properties.get('experimental_mode')
    return isinstance(mode, dict) and mode.get('type') == 'boolean'


def _context_schema_errors(definitions: Config) -> list[str]:
    errors = []
    union = definitions.get('FeatureToml_for_ContextManagementConfigToml')
    if not isinstance(union, dict) or union.get('anyOf') != [{'type': 'boolean'}, _CONTEXT_MANAGEMENT_REF]:
        errors.append('context_management schema must accept a boolean or ContextManagementConfigToml')
    if not _is_closed_context_table(definitions.get('ContextManagementConfigToml')):
        errors.append('context_management schema must define a closed table with boolean experimental_mode')
    return errors


def _schema_table(value: object, name: str) -> object:
    return value.get(name, {}) if isinstance(value, dict) else {}


def _profile_features(definitions: Config) -> object:
    profile = definitions.get('ConfigProfile', {})
    properties = _schema_table(profile, 'properties')
    features = _schema_table(properties, 'features')
    return _schema_table(features, 'properties')


def _feature_schema_errors(schema: object) -> list[str]:
    root = schema.get('properties', {}).get('features', {}).get('properties', {}) if isinstance(schema, dict) else {}
    if error := _schema_legacy_feature_error(root):
        return [error]
    definitions = _schema_table(schema, 'definitions')
    definitions = definitions if isinstance(definitions, dict) else {}
    return [
        *_feature_location_errors('properties.features', root),
        *_feature_location_errors('definitions.ConfigProfile.properties.features', _profile_features(definitions)),
        *_context_schema_errors(definitions),
    ]


def _read_schema(path: Path, resource_error: type[str]) -> tuple[object, str | None]:
    try:
        return json.loads(path.read_text(encoding='utf-8')), None
    except (OSError, json.JSONDecodeError) as exc:
        message = f'config schema is not readable: {path} ({exc})'
        return None, resource_error(message) if isinstance(exc, OSError) else message


def validate_config_schema_feature_flags(path: Path, resource_error: type[str]) -> list[str]:
    if not path.is_file():
        return [resource_error(f'config schema does not exist: {path}')]
    schema, error = _read_schema(path, resource_error)
    return [error] if error is not None else _feature_schema_errors(schema)


def app_tool_approval_modes_from_schema(path: Path, resource_error: type[str]) -> tuple[set[str], str | None]:
    schema, error = _read_schema(path, resource_error)
    if error is not None:
        return set(), error
    definitions = _schema_table(schema, 'definitions')
    approval = _schema_table(definitions, 'AppToolApproval')
    modes = _schema_table(approval, 'enum')
    if not isinstance(modes, list) or not all(isinstance(mode, str) for mode in modes):
        return set(), f'config schema must define definitions.AppToolApproval.enum: {path}'
    return set(modes), None


def validate_app_tool_approval_schema_parity(local: Path, live: Path, resource_error: type[str],
                                             notes: list[str] | None) -> list[str]:
    errors = []
    paths = [local]
    if live.is_file() and live != local:
        paths.append(live)
    elif notes is not None:
        notes.append(f'warning: CODEX_SOURCE_SCHEMA_PATH is unavailable ({live}); live-schema parity was skipped')
    for path in paths:
        modes, error = app_tool_approval_modes_from_schema(path, resource_error)
        if error is not None:
            errors.append(error)
        elif modes != APP_TOOL_APPROVAL_MODES:
            errors.append(f'APP_TOOL_APPROVAL_MODES must match {path}: expected {sorted(modes)}, actual {sorted(APP_TOOL_APPROVAL_MODES)}')
    return errors


def _invalid_minimum(value: object, minimum: int) -> bool:
    return isinstance(value, bool) or not isinstance(value, int) or value < minimum


def _agent_setting_errors(agents: Config) -> list[str]:
    errors = []
    threads = agents.get('max_threads')
    if threads is not None and _invalid_minimum(threads, 1):
        errors.append('[agents].max_threads must be an integer >= 1')
    interrupt = agents.get('interrupt_message')
    if interrupt is not None and not isinstance(interrupt, bool):
        errors.append('[agents].interrupt_message must be a boolean when provided')
    if 'enabled' in agents:
        errors.append('[agents].enabled is unsupported; use [features.multi_agent_v2].enabled instead')
    if _invalid_minimum(agents.get('max_depth'), 2):
        errors.append('[agents].max_depth must be an integer >= 2')
    if _invalid_minimum(agents.get('job_max_runtime_seconds'), 60):
        errors.append('[agents].job_max_runtime_seconds must be an integer >= 60')
    return errors


def _agent_role_error(name: str, role: object) -> str | None:
    if not isinstance(role, dict):
        return f'[agents].{name} is unsupported; use a documented [agents] system setting or a role-object table'
    value = role.get('config_file')
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        return f'agent {name!r} config_file must be a non-empty string when provided'
    return f'agent {name!r} config_file is retired by repository policy; route generic collaborators by task capability and evidence requirements instead'


def validate_agent_registry(data: Config) -> list[str]:
    agents = data.get('agents', {})
    if not isinstance(agents, dict):
        return []
    errors = _agent_setting_errors(agents)
    recognized = SYSTEM_AGENT_TABLE_KEYS | {'enabled'}
    for name, role in sorted(agents.items()):
        if name not in recognized and (error := _agent_role_error(name, role)) is not None:
            errors.append(error)
    return errors


def validate_multi_agent_v2_schema_policy(features: dict[str, object]) -> list[str]:
    """Keep the local collaboration tool schema aligned with model-reserved functions."""
    multi_agent_v2 = features.get('multi_agent_v2')
    if not isinstance(multi_agent_v2, dict):
        return ['features.multi_agent_v2 must use table form so its reserved tool schema policy is explicit']
    if multi_agent_v2.get('hide_spawn_agent_metadata') is not True:
        return ['features.multi_agent_v2.hide_spawn_agent_metadata must stay true so collaboration.spawn_agent matches the model-reserved schema']
    return []

def feature_enabled(features: dict[str, object], key: str) -> bool:
    """Return whether a boolean or table-form feature is explicitly enabled."""
    feature = features.get(key)
    if isinstance(feature, bool):
        return feature
    if isinstance(feature, dict):
        return feature.get('enabled') is True
    return False
