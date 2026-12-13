"""Validate plugin IDs against reviewed, identity-bound marketplace trees."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TypeGuard

from marketplace_identity import MarketplaceIdentityError, verify_marketplace_revision


STATIC_ALLOWED_PLUGIN_IDS = {
    'github@openai-curated',
    'cloudflare@openai-curated',
    'build-web-apps@openai-curated',
    'build-web-data-visualization@openai-curated',
    'linear@openai-curated',
    'build-ios-apps@openai-curated',
    'build-macos-apps@openai-curated',
    'circleci@openai-curated',
    'coderabbit@agent-skills-local',
    'coderabbit@openai-curated',
    'codex-security@openai-curated',
    'unified-computer-use@openai-bundled',
    'record-and-replay@openai-bundled',
    'sites@openai-bundled',
    'skill-factory@agent-skills-local',
    'video-reference-analysis@created-by-me-remote',
    'plugin-factory@agent-skills-local',
    'harness-engineering@agent-skills-local',
    'synaipse-harness@agent-skills-local',
    'aidevcon@agent-skills-local',
    'atlassian-rovo@openai-curated-remote',
    'box@openai-curated-remote',
    'figma@openai-curated',
    'figma@openai-curated-remote',
    'gmail@openai-curated-remote',
    'google-calendar@openai-curated-remote',
    'google-drive@openai-curated-remote',
    'notion@openai-curated-remote',
    'sentry@openai-curated',
    'sharepoint@openai-curated-remote',
    'slack@openai-curated',
    'teams@openai-curated-remote',
    'gmail@openai-curated',
    'openai-developers@openai-curated',
    'plugin-eval@openai-curated',
    'remotion@openai-curated',
    'browser@openai-bundled',
    'browser-use@openai-bundled',
    'chrome@openai-bundled',
    'visualize@openai-bundled',
    'documents@openai-primary-runtime',
    'pdf@openai-primary-runtime',
    'spreadsheets@openai-primary-runtime',
    'presentations@openai-primary-runtime',
    'template-creator@openai-primary-runtime',
    'drawio@drawio',
}
CONTENT_BOUND_MARKETPLACE_NAMES = {'agent-skills-local', 'drawio', 'openai-bundled', 'openai-primary-runtime'}
OPTIONAL_CONFIG_MARKETPLACES = {'openai-curated'}


class ValidationResourceError(str):
    """A diagnostic for resources unavailable to the policy validator."""


def _nonblank(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and bool(value.strip())


def _manifest_errors(payload: object, path: Path) -> list[str]:
    if not isinstance(payload, dict):
        return [f'Marketplace JSON {path} must be an object/dict, got {type(payload).__name__}']
    if not _nonblank(payload.get('name')):
        return [f"Marketplace JSON {path} missing valid 'name' field"]
    if not isinstance(payload.get('plugins'), list):
        return [f"Marketplace JSON {path} 'plugins' must be a list"]
    return []


def _entry_marketplace(entry: dict, default: str) -> str:
    marketplace = entry.get('marketplace')
    if _nonblank(marketplace):
        return marketplace
    source = entry.get('source')
    if isinstance(source, dict) and _nonblank(source.get('marketplace')):
        return source['marketplace']
    return default


def parse_marketplace_file(path: Path) -> tuple[set[str], str, list[str]]:
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as exc:
        message = f'Failed to parse marketplace JSON {path}: {exc}'
        print(f'[validate-codex-config] {message}', file=sys.stderr)
        error = ValidationResourceError(message) if isinstance(exc, OSError) else message
        return set(), str(path), [error]
    if errors := _manifest_errors(payload, path):
        return set(), str(path), errors
    allowed = {
        f"{entry['name']}@{_entry_marketplace(entry, payload['name'])}"
        for entry in payload['plugins'] if isinstance(entry, dict) and _nonblank(entry.get('name'))
    }
    return allowed, str(path), []


def has_codex_plugin_marker(plugin_dir: Path) -> bool:
    if (plugin_dir / '.codex-plugin').exists():
        return True
    try:
        return any(
            version.is_dir() and (version / '.codex-plugin').exists()
            for version in plugin_dir.iterdir()
        )
    except OSError:
        return False


def _bound_manifest_ids(ids, prefix, name, errors):
    accepted = set()
    for plugin_id in ids:
        _, separator, marketplace = plugin_id.rpartition('@')
        if separator and marketplace == name:
            accepted.add(plugin_id)
        else:
            errors.append(f'{prefix} declares plugin for a different marketplace: {plugin_id}')
    return accepted


def _local_plugin_path(entry: object) -> str | None:
    if not isinstance(entry, dict):
        return None
    source = entry.get('source')
    if not isinstance(source, dict) or source.get('source') != 'local':
        return None
    value = source.get('path')
    return value if _nonblank(value) else None


def _local_manifest_errors(entries, source_path, prefix):
    if not isinstance(entries, list):
        return []
    errors = []
    for entry in entries:
        if (value := _local_plugin_path(entry)) is None:
            continue
        relative = Path(value)
        if relative.is_absolute() or '..' in relative.parts or '.' in relative.parts:
            errors.append(f'{prefix} contains an unsafe local plugin path: {value!r}')
            continue
        plugin_path = source_path.joinpath(*relative.parts)
        if not plugin_path.is_dir():
            errors.append(f'{prefix} references missing local plugin path: {plugin_path}')
    return errors


def _validate_manifest(name, source_path, manifest, errors):
    ids, _, parse_errors = parse_marketplace_file(manifest)
    errors.extend(parse_errors)
    prefix = f'marketplace {name!r} manifest {manifest}'
    accepted = _bound_manifest_ids(ids, prefix, name, errors)
    try:
        payload = json.loads(manifest.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return set()
    if not isinstance(payload, dict) or payload.get('name') != name:
        errors.append(f'marketplace {name!r} manifest name does not match its configured marketplace: {manifest}')
        return set()
    errors.extend(_local_manifest_errors(payload.get('plugins'), source_path, prefix))
    return accepted


def validate_marketplace_manifest_paths(marketplace_name: str, source_path: Path) -> tuple[set[str], list[str]]:
    candidates = (source_path / '.agents' / 'plugins' / 'marketplace.json', source_path / 'marketplace.json')
    manifests = [path for path in candidates if path.exists()]
    if not manifests:
        return set(), [f'marketplace {marketplace_name!r} source does not contain a supported manifest: {source_path}']
    allowed, errors = set(), []
    for manifest in manifests:
        allowed.update(_validate_manifest(marketplace_name, source_path, manifest, errors))
    return allowed, errors


def _marker_ids(root, name):
    return {
        f'{path.name}@{name}'
        for path in sorted(child for child in root.iterdir() if child.is_dir())
        if has_codex_plugin_marker(path)
    }


def _read_source_plugins(name, root, errors):
    allowed, manifest_errors = validate_marketplace_manifest_paths(name, root)
    errors.extend(manifest_errors)
    allowed.update(_marker_ids(root, name))
    for plugins in (root / 'plugins', root / '.agents' / 'plugins'):
        if plugins.exists() and plugins.is_dir():
            allowed.update(_marker_ids(plugins, name))
    return allowed


def _verify_initial_identity(name, marketplace, state):
    if marketplace.get('source_type') != 'local':
        state.errors.append(f'marketplace {name!r} must use an identity-bound local source')
        return None
    source = marketplace.get('source')
    if not _nonblank(source):
        state.errors.append(f'marketplace {name!r} must declare a local source path')
        return None
    root = Path(source).expanduser()
    try:
        return root, verify_marketplace_revision(root, marketplace.get('last_revision'))
    except MarketplaceIdentityError as exc:
        state.errors.append(f'marketplace {name!r} source identity rejected: {exc}')
    except OSError as exc:
        _record_unavailable_source(name, root, exc, state)


def _record_unavailable_source(name, root, exc, state):
    if name in OPTIONAL_CONFIG_MARKETPLACES:
        state.sources.append(f'{root} [{name}; optional missing]')
        return
    state.errors.append(ValidationResourceError(
        f'marketplace {name!r} source path is not currently accessible: {root} ({exc})'
    ))


def _register_root(name, root, identity, state):
    root_key = (identity.device, identity.inode)
    if previous := state.verified_roots.get(root_key):
        state.errors.append(f'marketplaces {previous!r} and {name!r} must not share one physical source root')
        return False
    state.verified_roots[root_key] = name
    state.sources.append(f'{root} [{name}; {identity.revision}]')
    return True


def _source_still_bound(name, root, identity, errors):
    try:
        if verify_marketplace_revision(root, identity.revision) != identity:
            raise MarketplaceIdentityError('marketplace source path changed physical identity')
    except (MarketplaceIdentityError, OSError) as exc:
        errors.append(f'marketplace {name!r} source changed during manifest validation: {exc}')
        return False
    return True


def _read_bound_plugins(name, root, identity, errors):
    try:
        allowed = _read_source_plugins(name, root, errors)
    except OSError as exc:
        errors.append(ValidationResourceError(
            f'marketplace {name!r} source changed or became unreadable during manifest validation: {exc}'
        ))
        return None
    if _source_still_bound(name, root, identity, errors):
        return allowed
    return None


def _scan_source(name, marketplace, state):
    binding = _verify_initial_identity(name, marketplace, state)
    if binding is None or not _register_root(name, *binding, state):
        return
    if (allowed := _read_bound_plugins(name, *binding, state.errors)) is not None:
        state.allowed.update(allowed)
        state.configured_names.add(name)
        return
    state.allowed.difference_update(
        plugin_id for plugin_id in state.allowed if plugin_id.endswith(f'@{name}')
    )


class _MarketplaceScan:
    def __init__(self) -> None:
        self.allowed: set[str] = set()
        self.configured_names: set[str] = set()
        self.sources: list[str] = []
        self.errors: list[str] = []
        self.verified_roots: dict[tuple[int, int], str] = {}


def scan_config_marketplace_sources(marketplaces: object) -> tuple[set[str], set[str], list[str], list[str]]:
    state = _MarketplaceScan()
    if isinstance(marketplaces, dict):
        for name, marketplace in sorted(marketplaces.items()):
            if _nonblank(name) and isinstance(marketplace, dict):
                _scan_source(name, marketplace, state)
    return state.allowed, state.configured_names, state.sources, state.errors


def _declared_marketplace_names(marketplaces: object) -> set[str]:
    if not isinstance(marketplaces, dict):
        return set()
    return {name for name, value in marketplaces.items() if _nonblank(name) and isinstance(value, dict)}


def _discover_allowed_plugin_ids(marketplaces: object) -> tuple[set[str], list[str], list[str]]:
    configured_ids, configured_names, sources, errors = scan_config_marketplace_sources(marketplaces)
    content_bound = CONTENT_BOUND_MARKETPLACE_NAMES | _declared_marketplace_names(marketplaces)
    allowed = {
        plugin_id for plugin_id in STATIC_ALLOWED_PLUGIN_IDS
        if plugin_id.rpartition('@')[2] not in content_bound
        or (plugin_id.rpartition('@')[2] in configured_names and plugin_id in configured_ids)
    }
    return allowed, ['static reviewed allowlist', *sources], errors


def plugin_id_is_allowed(plugin_id: str, allowed_plugin_ids: set[str]) -> bool:
    return plugin_id in allowed_plugin_ids
