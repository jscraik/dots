"""Validate standalone Codex profile settings, transports and OSS isolation."""

from __future__ import annotations

from collections.abc import Callable, Set
from importlib import import_module
from pathlib import Path
from typing import Protocol

try:
    import tomllib
except ModuleNotFoundError:
    tomllib = import_module('tomli')


Config = dict[str, object]
Profiles = dict[str, Config]
ReviewerValidator = Callable[[str], bool]
ConfigValidator = Callable[[Config], list[str]]


class FeatureValidator(Protocol):
    def __call__(self, features: object, *, label: str, errors: list[str]) -> Config: ...


BUILTIN_APPROVALS_REVIEWERS = {'user', 'auto_review'}
REQUIRED_PROFILE_KEYS = {'default_permissions', 'approval_policy', 'model_reasoning_summary', 'web_search'}
EXPECTED_PROFILE_NAMES = {'docs', 'oss-cloud', 'oss-inspect', 'oss-local', 'oss-local-code', 'oss-local-fallback', 'oss-security'}
OSS_PROFILE_NAMES = frozenset({'oss-cloud', 'oss-inspect', 'oss-local', 'oss-local-code', 'oss-local-fallback', 'oss-security'})
OSS_PROFILE_PROVIDER_NAMES = {'oss-cloud': 'ollama-cloud', 'oss-inspect': 'ollama', 'oss-local': 'ollama', 'oss-local-code': 'ollama', 'oss-local-fallback': 'ollama', 'oss-security': 'ollama'}
OSS_CLOUD_PROVIDER_ID = 'ollama-cloud'
OSS_CLOUD_PROVIDER_CONTRACT = {'name': 'Ollama Cloud', 'base_url': 'https://ollama.com/v1', 'wire_api': 'responses', 'env_key': 'OLLAMA_API_KEY'}
CODEX_NON_OVERRIDABLE_MODEL_PROVIDER_IDS = frozenset({'openai', 'ollama', 'lmstudio'})
ISOLATED_OSS_PROFILE_NAMES = frozenset({'oss-cloud', 'oss-inspect', 'oss-local', 'oss-local-code', 'oss-local-fallback', 'oss-security'})
OSS_ISOLATION_FEATURES = frozenset({'plugins', 'skill_mcp_dependency_install', 'apps', 'code_mode', 'code_mode_only'})
OSS_INHERITED_MCP_NAMES = frozenset({'1password', 'aikido', 'chrome-devtools', 'codex-repo', 'context7', 'cua_repl', 'ditto-local', 'github', 'linear', 'mobbin', 'openaiDeveloperDocs', 'repo-prompt', 'spiral', 'tessl-docs'})
READONLY_OSS_1PASSWORD_OVERLAY_PROFILES = frozenset({'oss-cloud', 'oss-inspect', 'oss-local', 'oss-local-code', 'oss-local-fallback', 'oss-security'})
OSS_CLOUD_DISABLED_MCP_OVERLAYS = frozenset({'ditto-local', 'spiral'})
MODELS_WITHOUT_REASONING_EFFORT = {'CyberCrew/notmythos-8b', 'deepseek-v4-flash:0731-cloud', 'minimax-m2.7:cloud', 'gpt-oss:20b', 'qwen3-coder:30b', 'qwen3.5:9b-mlx', 'qwen3.5:latest'}
ALLOWED_NEVER_PROFILES: set[str] = set()
ALLOWED_LIVE_WEB_PROFILES = {'docs'}


def _load_profile(name: str, path: Path, errors: list[str]) -> Config | None:
    if not path.is_file():
        errors.append(f'profile {name!r} must exist at {path.name}')
        return None
    try:
        profile = tomllib.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        errors.append(f'profile {name!r} invalid TOML in {path.name}: {exc}')
        return None
    if not isinstance(profile, dict):
        errors.append(f'profile {name!r} must parse as a TOML table')
        return None
    return profile


def load_profile_configs(repo_root: Path, errors: list[str]) -> Profiles:
    discovered = {path.name.removesuffix('.config.toml')
                  for path in repo_root.glob('*.config.toml') if path.name != 'config.toml'}
    if unexpected := sorted(discovered - EXPECTED_PROFILE_NAMES):
        errors.append(f'unexpected standalone profile configs: {unexpected}')
    profiles = {}
    for name in sorted(EXPECTED_PROFILE_NAMES):
        path = repo_root / f'{name}.config.toml'
        if (profile := _load_profile(name, path, errors)) is not None:
            profiles[name] = profile
    return profiles


def _model_errors(name: str, profile: Config, root_model: object) -> list[str]:
    model = profile.get('model', root_model)
    accepts_effort = not isinstance(model, str) or model not in MODELS_WITHOUT_REASONING_EFFORT
    required = REQUIRED_PROFILE_KEYS | ({'model_reasoning_effort'} if accepts_effort else set())
    errors = []
    if missing := sorted(required - profile.keys()):
        errors.append(f'profile {name!r} missing keys in {name}.config.toml: {missing}')
    if not accepts_effort and 'model_reasoning_effort' in profile:
        errors.append(f'profile {name!r} uses model {model!r}, which does not support model_reasoning_effort')
    return errors


def _permission_errors(name: str, profile: Config, permission_names: Set[str]) -> list[str]:
    errors = []
    if 'sandbox_mode' in profile:
        errors.append(f'profile {name!r} must use default_permissions instead of sandbox_mode')
    if profile.get('default_permissions') not in permission_names:
        errors.append(f'profile {name!r} default_permissions must be one of {sorted(permission_names)}')
    return errors


def _reviewer_errors(name: str, profile: Config, valid_reviewer: ReviewerValidator) -> list[str]:
    reviewer = profile.get('approvals_reviewer')
    if reviewer is None:
        return []
    if not isinstance(reviewer, str):
        return [f'profile {name!r} approvals_reviewer must be a string when provided']
    if not valid_reviewer(reviewer):
        return [f'profile {name!r} approvals_reviewer:{reviewer!r} must resolve to {sorted(BUILTIN_APPROVALS_REVIEWERS)} or a defined agent role']
    return []


def _approval_and_search_errors(name: str, profile: Config) -> list[str]:
    errors = []
    approval = profile.get('approval_policy')
    if approval == 'never' and name not in ALLOWED_NEVER_PROFILES:
        errors.append(f'profile {name!r} uses approval_policy=never but is not in allowed exceptions {sorted(ALLOWED_NEVER_PROFILES)}')
    if approval == 'on-failure':
        errors.append(f'profile {name!r} uses deprecated approval_policy=on-failure; use on-request or never')
    if profile.get('web_search') == 'live' and name not in ALLOWED_LIVE_WEB_PROFILES:
        errors.append(f'profile {name!r} uses live web search but is not in allowed exceptions {sorted(ALLOWED_LIVE_WEB_PROFILES)}')
    return errors


def validate_profile_configs(profiles: Profiles, root_model: object, errors: list[str], *,
                             permission_names: Set[str], valid_reviewer: ReviewerValidator,
                             validate_features: FeatureValidator) -> None:
    for name, profile in sorted(profiles.items()):
        errors.extend(_model_errors(name, profile, root_model))
        errors.extend(_permission_errors(name, profile, permission_names))
        if 'features' in profile:
            validate_features(profile.get('features'), label=f'{name}.config.toml features', errors=errors)
        errors.extend(_reviewer_errors(name, profile, valid_reviewer))
        errors.extend(_approval_and_search_errors(name, profile))
    validate_oss_profile_contracts(profiles, errors)
    for name, profile in sorted(profiles.items()):
        validate_default_auto_review_policy(profile, f'profile {name!r}', errors)


def _inert_computer_use_table(name: str, server: object) -> bool:
    if name != 'cua_repl' or not isinstance(server, dict):
        return False
    keys = set(server)
    disabled = server.get('enabled') is False and server.get('required') is False
    return disabled and (keys == {'enabled', 'required'} or (
        keys == {'command', 'enabled', 'required'} and server.get('command') == '/usr/bin/false'
    ))


def _ownership_profile(name: str, profile: Config) -> Config:
    servers = profile.get('mcp_servers')
    if name not in ISOLATED_OSS_PROFILE_NAMES or not isinstance(servers, dict):
        return dict(profile)
    return {**profile, 'mcp_servers': {
        name: server for name, server in servers.items() if not _inert_computer_use_table(name, server)
    }}


def _inherited_overlay(name: str, server_name: str, server: Config) -> bool:
    return (
        name in ISOLATED_OSS_PROFILE_NAMES and server_name in OSS_INHERITED_MCP_NAMES
        and not (name == 'oss-local' and server_name == 'cua_repl')
        and server.get('enabled') is False and server.get('required') is False
        and 'command' not in server and 'url' not in server
    )


def _transport_errors(name: str, server_name: str, server: object) -> list[str]:
    prefix = f'profile {name!r} mcp_servers.{server_name}'
    if not isinstance(server, dict):
        return [f'{prefix} must be a table']
    if _inherited_overlay(name, server_name, server):
        return []
    command, url = server.get('command'), server.get('url')
    has_command = isinstance(command, str) and bool(command.strip())
    has_url = isinstance(url, str) and bool(url.strip())
    if has_command == has_url:
        return [f'{prefix} must declare exactly one non-empty command or url transport']
    return []


def validate_profile_mcp_transports(profiles: Profiles, errors: list[str], *,
                                    validate_ownership: ConfigValidator) -> None:
    for name, profile in sorted(profiles.items()):
        ownership_errors = validate_ownership(_ownership_profile(name, profile))
        errors.extend(f'profile {name!r}: {error}' for error in ownership_errors)
        servers = profile.get('mcp_servers')
        if servers is None:
            continue
        if not isinstance(servers, dict):
            errors.append(f'profile {name!r} mcp_servers must be a table')
            continue
        for server_name, server in sorted(servers.items()):
            errors.extend(_transport_errors(name, server_name, server))


def validate_default_auto_review_policy(config: Config, label: str, errors: list[str]) -> None:
    """Keep the active reviewer policy instead of replacing it with local prose."""
    if 'auto_review' not in config:
        return
    auto_review = config['auto_review']
    if not isinstance(auto_review, dict):
        errors.append(f'{label} auto_review must be a table')
    elif 'policy' in auto_review:
        errors.append(f'{label} must omit auto_review.policy to inherit the active reviewer policy')


def _oss_model_errors(name: str, profile: Config) -> list[str]:
    errors = []
    model = profile.get('model')
    if not isinstance(model, str) or not model.strip():
        errors.append(f'profile {name!r} must declare a non-empty model')
    expected = {'default_permissions': 'readonly-net', 'approval_policy': 'on-request',
                'approvals_reviewer': 'auto_review'}
    for key, value in expected.items():
        if profile.get(key) != value:
            errors.append(f'profile {name!r} must use {key}={value}')
    provider = OSS_PROFILE_PROVIDER_NAMES[name]
    if profile.get('model_provider') != provider:
        errors.append(f'profile {name!r} must use model_provider={provider!r}')
    return errors


def _cloud_provider_errors(providers: object) -> list[str]:
    cloud = providers.get(OSS_CLOUD_PROVIDER_ID) if isinstance(providers, dict) else None
    if not isinstance(cloud, dict):
        return ["profile 'oss-cloud' must declare the model_providers.ollama-cloud custom provider"]
    return [
        f"profile 'oss-cloud' model_providers.ollama-cloud.{key} must be {value!r}"
        for key, value in OSS_CLOUD_PROVIDER_CONTRACT.items() if cloud.get(key) != value
    ]


def _oss_provider_errors(name: str, providers: object) -> list[str]:
    reserved = CODEX_NON_OVERRIDABLE_MODEL_PROVIDER_IDS & providers.keys() if isinstance(providers, dict) else set()
    errors = [
        f'profile {name!r} must not override the reserved built-in model provider {provider!r}'
        for provider in sorted(reserved)
    ]
    if name == 'oss-cloud':
        errors.extend(_cloud_provider_errors(providers))
    return errors


def _disabled_overlay_errors(name: str, key: str, overlay: Config) -> list[str]:
    return [f'profile {name!r} {key} overlay must stay {flag}=false'
            for flag in ('enabled', 'required') if overlay.get(flag) is not False]


def _oss_1password_overlay_errors(name: str, overlay: object) -> list[str]:
    if overlay is None:
        return [f'profile {name!r} mcp_servers.1password overlay must retain enabled=false and required=false']
    if not isinstance(overlay, dict):
        return [f'profile {name!r} mcp_servers.1password overlay must be a table']
    return _disabled_overlay_errors(name, '1password', overlay)


def _oss_cloud_overlay_errors(servers: Config) -> list[str]:
    errors = []
    for name in sorted(OSS_CLOUD_DISABLED_MCP_OVERLAYS):
        overlay = servers.get(name)
        if not isinstance(overlay, dict):
            errors.append(f"profile 'oss-cloud' mcp_servers.{name} overlay must retain enabled=false and required=false")
        else:
            errors.extend(_disabled_overlay_errors('oss-cloud', name, overlay))
    return errors


def _oss_mcp_errors(name: str, servers: object) -> list[str]:
    servers = servers if isinstance(servers, dict) else {}
    errors = []
    legacy = next((key for key in ('computer-use', 'node_repl') if key in servers), None)
    if legacy is not None:
        errors.append(f'profile {name!r} must not declare mcp_servers.{legacy}; the app-managed unified Computer Use plugin is outside OSS profiles')
    if name in READONLY_OSS_1PASSWORD_OVERLAY_PROFILES:
        errors.extend(_oss_1password_overlay_errors(name, servers.get('1password')))
    if name == 'oss-cloud':
        errors.extend(_oss_cloud_overlay_errors(servers))
    return errors


def validate_oss_profile_contracts(profiles: Profiles, errors: list[str]) -> None:
    for name, profile in sorted(profiles.items()):
        servers = profile.get('mcp_servers')
        if name not in READONLY_OSS_1PASSWORD_OVERLAY_PROFILES and isinstance(servers, dict) and '1password' in servers:
            errors.append(f'profile {name!r} must not declare mcp_servers.1password; only readonly OSS profiles may retain that disabled overlay')
    for name in sorted(OSS_PROFILE_NAMES & profiles.keys()):
        profile = profiles[name]
        errors.extend(_oss_model_errors(name, profile))
        errors.extend(_oss_provider_errors(name, profile.get('model_providers')))
        if profile.get('web_search') == 'live':
            errors.append(f'profile {name!r} must not enable live web search')
        errors.extend(_oss_mcp_errors(name, profile.get('mcp_servers')))


def _isolated_mcp_errors(name: str, servers: object) -> list[str]:
    errors = []
    for server_name in sorted(OSS_INHERITED_MCP_NAMES | {'borumi'}):
        overlay = servers.get(server_name) if isinstance(servers, dict) else None
        if not isinstance(overlay, dict):
            errors.append(f'profile {name!r} mcp_servers.{server_name} must retain enabled=false and required=false for OSS isolation')
        elif overlay.get('enabled') is not False or overlay.get('required') is not False:
            errors.append(f'profile {name!r} mcp_servers.{server_name} must stay enabled=false and required=false for OSS isolation')
    return errors


def validate_oss_profile_isolation(profiles: Profiles, errors: list[str]) -> None:
    for name in sorted(ISOLATED_OSS_PROFILE_NAMES):
        profile = profiles.get(name)
        if not isinstance(profile, dict):
            continue
        features = profile.get('features')
        for feature in sorted(OSS_ISOLATION_FEATURES):
            if not isinstance(features, dict) or features.get(feature) is not False:
                errors.append(f'profile {name!r} features.{feature} must stay false for OSS isolation')
        errors.extend(_isolated_mcp_errors(name, profile.get('mcp_servers')))
