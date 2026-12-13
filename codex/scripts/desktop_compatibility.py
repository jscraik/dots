"""Exact, operator-pinned Desktop restart delta; never an automatic exemption."""
import copy
import functools
import hashlib
import importlib.util
import json
import os
import re
import stat
import tomllib
from pathlib import Path


MAX_REVIEW_BYTES = 2 * 1024 * 1024
DESKTOP_PRESENTATION_VALUES = {'model_verbosity': frozenset({'low', 'medium', 'high'}), 'model_reasoning_summary': frozenset({'auto', 'concise', 'detailed', 'none'})}
STUDIO_BOOLEAN_PREFERENCES = (
    ('desktop', 'autoInstallUpdatesWhenIdle'), ('desktop', 'toys-audio-visualizer-enabled'),
)
STUDIO_MERGE_METHOD = ('desktop', 'git-pull-request-merge-method')


def invalid_presentation(config: dict[str, object]) -> list[str]:
    return [key for key, choices in DESKTOP_PRESENTATION_VALUES.items() if key in config and (not isinstance(config[key], str) or config[key] not in choices)]



def is_review_filename(name: str) -> bool:
    """Recognise published review names, excluding notes and staging files."""
    return name == 'desktop-review.json' or re.fullmatch(r'desktop-review-[0-9a-f]{64}\.json', name) is not None


def review_path(state: Path, digest: str) -> Path:
    """Select an immutable proposal without changing older review pins."""
    if not isinstance(digest, str) or re.fullmatch(r'[0-9a-f]{64}', digest) is None:
        raise ValueError('Invalid Desktop review digest')
    addressed = state / f'desktop-review-{digest}.json'
    return addressed if os.path.lexists(addressed) else state / 'desktop-review.json'


PATHS = (
    ('model',),
    ('model_reasoning_effort',),
    ('desktop', 'git-commit-instructions'), ('desktop', 'git-pr-instructions'),
    ('desktop', 'daybreak-enabled'),
    ('desktop', 'selected-avatar-id'),
    ('marketplaces', 'openai-bundled', 'last_updated'),
    ('mcp_servers', 'node_repl'), ('notify',),
    ('plugins', 'computer-history@openai-bundled'),
    ('plugins', 'computer-use@openai-bundled'),
    ('plugins', 'unified-computer-use@openai-bundled'),
    ('desktop', 'appearanceDarkChromeTheme'),
    ('desktop', 'appearanceDarkCodeThemeId'),
    ('desktop', 'autoArchiveAfterDays'),
    ('plugins', 'codex-app-tools@openai-bundled'),
    ('desktop', 'codex-micro-layout'),
)
DESKTOP_OWNED_COMPUTER_USE_PLUGIN_IDS = frozenset({
    'computer-use@openai-bundled',
    'unified-computer-use@openai-bundled',
})


def computer_use_plugin_preservation_errors(config: dict) -> list[str]:
    """Allow automatic repair to retain only an inert Desktop consent marker."""
    plugins = config.get('plugins')
    if not isinstance(plugins, dict):
        return []
    errors = []
    for plugin_id in sorted(DESKTOP_OWNED_COMPUTER_USE_PLUGIN_IDS):
        if plugin_id not in plugins:
            continue
        plugin = plugins[plugin_id]
        if (type(plugin) is not dict or set(plugin) != {'enabled'}
                or type(plugin['enabled']) is not bool or plugin['enabled'] is not False):
            errors.append(
                f'plugins.{plugin_id} may preserve only the exact disabled consent marker')
    return errors


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def requires_preservation(config: dict) -> bool:
    """Independent executable registrations also need an operator decision."""
    return bool(computer_use_plugin_preservation_errors(config)) or any(
        get(config, path)['present'] for path in (
        ('mcp_servers', 'node_repl'), ('notify',),
        ('plugins', 'computer-history@openai-bundled'),
        ('plugins', 'codex-app-tools@openai-bundled'),
        ('desktop', 'codex-micro-layout'), ('hooks', 'state')))


def get(data: dict, path: tuple) -> dict:
    for key in path:
        if not isinstance(data, dict) or key not in data:
            return {'present': False}
        data = data[key]
    return {'present': True, 'value': data}


def _remove_path(data, path):
    current = data
    for key in path[:-1]:
        if not isinstance(current, dict):
            raise ValueError('Desktop path conflicts with a policy scalar')
        if key not in current:
            return
        current = current[key]
    if not isinstance(current, dict):
        raise ValueError('Desktop path conflicts with a policy scalar')
    current.pop(path[-1], None)


def put(data: dict, path: tuple, value: dict) -> None:
    if not value['present']:
        _remove_path(data, path)
        return
    current = data
    for key in path[:-1]:
        current = current.setdefault(key, {})
        if not isinstance(current, dict):
            raise ValueError('Desktop path conflicts with a policy scalar')
    current[path[-1]] = copy.deepcopy(value['value'])


def equal(left: object, right: object) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(equal(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(equal(a, b) for a, b in zip(left, right))
    return left == right


def _validate_instruction_approval(path, value):
    if (not isinstance(value, dict) or type(value.get('present')) is not bool
            or set(value) != ({'present', 'value'} if value['present'] else {'present'})):
        raise ValueError('Installed Desktop instruction approval is malformed')
    validate_desktop_change(path, value)


def _instruction_error(canonical, observed, path, selected):
    expected = get(canonical, path)
    mismatch = f"Installed Desktop instruction approval differs from canonical source: {'.'.join(path)}"
    if selected:
        if len(selected) != 1:
            return mismatch
        before, approved = selected[0].get('before'), selected[0].get('after')
        _validate_instruction_approval(path, before)
        _validate_instruction_approval(path, approved)
        if not equal(before, expected) and not equal(approved, expected):
            return mismatch
        expected = approved
    if not equal(expected, get(observed, path)):
        return f"Installed instruction differs from canonical source: {'.'.join(path)}"
    return None


def desktop_instruction_errors(canonical, observed, rows, approved_paths):
    """Compare instruction settings using only exact, canonically anchored approvals."""
    errors = []
    for path in (*approved_paths, ('desktop', 'git-pr-watch-instructions')):
        selected = [row for row in rows if row.get('path') == list(path) and path in approved_paths]
        if error := _instruction_error(canonical, observed, path, selected):
            errors.append(error)
    return errors


HOOK_STATE = ('hooks', 'state')
PRUNABLE_PARENTS = ('plugins', 'mcp_servers', 'marketplaces', 'desktop', 'hooks')


def _reviewable_paths(before, after, hook_source):
    # Reset proposals require the installation binding used for hook consent.
    resettable = (('desktop', 'code-review-local-instructions'), *STUDIO_BOOLEAN_PREFERENCES, STUDIO_MERGE_METHOD)
    resets = tuple(path for path in resettable if hook_source is not None
                   and get(before, path)['present'] and not get(after, path)['present'])
    return (*PATHS, *resets)


def _revert_change(reduced, path, old, new):
    put(reduced, path, old)
    return {'path': list(path), 'before': old, 'after': new}


def _review_desktop_paths(before, after, reduced, hook_source):
    changes = []
    for path in _reviewable_paths(before, after, hook_source):
        old, new = get(before, path), get(after, path)
        if not equal(old, new):
            validate_desktop_change(path, new)
            changes.append(_revert_change(reduced, path, old, new))
    return changes


def _reviewable_state(old, new, hook_source):
    omitted_revocation = (not new['present'] and old['present']
                          and type(old['value']) is dict)
    return (hook_source is not None and not equal(old, new)
            and (omitted_revocation or new['present']
                 and (not old['present'] or old['value'] == {} or new['value'] == {}
                      or consent_additions(old['value'], new['value']))))


def _selected_consent(old, new, hook_source):
    selected = new.get('value', {})
    if old['present'] and consent_additions(old['value'], selected):
        # Existing records from other sources keep their bytes without re-admission.
        return {key: value for key, value in selected.items()
                if key not in old['value'] or type(key) is str
                and key.rsplit(':', 3)[0] in {hook_source, 'user:' + hook_source}}
    return selected


def _without_enabled(value):
    return {key: item for key, item in value.items() if key != 'enabled'}


def _validate_hook_toggle(old, new):
    if (type(old) is not dict or type(new) is not dict
            or type(old.get('enabled', True)) is not bool or type(new.get('enabled')) is not bool
            or type(old.get('trusted_hash')) is not str
            or not re.fullmatch('sha256:[0-9a-f]{64}', old['trusted_hash'])
            or not equal(_without_enabled(old), _without_enabled(new))):
        raise ValueError('Only existing trusted hook enabled booleans may be reviewed')


def _review_hook_toggles(before, after, reduced):
    old_states = before.get('hooks', {}).get('state', {})
    new_states = after.get('hooks', {}).get('state', {})
    if type(old_states) is not dict or type(new_states) is not dict or old_states.keys() != new_states.keys():
        raise ValueError('Hook consent identities changed')
    changes = []
    for identity, old in old_states.items():
        new = new_states[identity]
        if not equal(old, new):
            _validate_hook_toggle(old, new)
            path = (*HOOK_STATE, identity, 'enabled')
            changes.append(_revert_change(reduced, path, get(before, path), get(after, path)))
    return changes


def _review_hook_changes(before, after, reduced, hook_source):
    old, new = get(before, HOOK_STATE), get(after, HOOK_STATE)
    if hook_source is not None and consent_removals(old.get('value'), new.get('value')):
        return [_revert_change(reduced, HOOK_STATE, old, new)]
    if not _reviewable_state(old, new, hook_source):
        return _review_hook_toggles(before, after, reduced)
    validate_native_consent(_selected_consent(old, new, hook_source), hook_source)
    return [_revert_change(reduced, HOOK_STATE, old, new)]


def delta(installed: str, observed: str, *, hook_source: str | None = None) -> list:
    """Permit only finite reviewed slots and require equality elsewhere."""
    before, after = tomllib.loads(installed), tomllib.loads(observed)
    reduced = copy.deepcopy(after)
    changes = _review_desktop_paths(before, after, reduced, hook_source)
    changes.extend(_review_hook_changes(before, after, reduced, hook_source))
    # Remove empty parents introduced by reverting known leaves, never arbitrary tables.
    for parent in PRUNABLE_PARENTS:
        if parent not in before and reduced.get(parent) == {}:
            reduced.pop(parent)
    if not equal(before, reduced):
        raise ValueError('Desktop delta contains an unreviewable policy change')
    return changes


def consent_additions(before: object, after: object) -> bool:
    """Recognise strict additions without changing any existing identity bytes."""
    return (type(before) is dict and type(after) is dict and before.keys() < after.keys()
            and all(equal(value, after[key]) for key, value in before.items()))


NATIVE_EVENTS = {
    'session_start', 'session_end', 'interrupt', 'user_prompt_submit', 'pre_tool_use',
    'permission_request', 'post_tool_use', 'pre_compact', 'post_compact', 'stop',
    'subagent_start', 'subagent_stop',
}


def _native_hook_identity(key, row, hook_source):
    parts = key.rsplit(':', 3) if type(key) is str else []
    if (len(parts) != 4 or parts[0] not in {hook_source, 'user:' + hook_source}
            or parts[1] not in NATIVE_EVENTS
            or any(not re.fullmatch(r'0|[1-9][0-9]*', index) for index in parts[2:])
            or type(row) is not dict or not {'trusted_hash'} <= set(row) <= {'enabled', 'trusted_hash'}
            or type(row.get('enabled', True)) is not bool or type(row['trusted_hash']) is not str
            or not re.fullmatch(r'sha256:[0-9a-f]{64}', row['trusted_hash'])):
        raise ValueError('Native consent contains an unbound identity or invalid trust state')
    return tuple(parts[1:])


def validate_native_consent(states: object, hook_source: str) -> None:
    """Restrict an explicit review to this installation's native user hooks."""
    source = Path(hook_source)
    if not source.is_absolute() or '..' in source.parts or type(states) is not dict:
        raise ValueError('Native consent needs the exact installed hook source and a state table')
    seen = set()
    for key, row in states.items():
        identity = _native_hook_identity(key, row, hook_source)
        if identity in seen:
            raise ValueError('Native consent contains duplicate hook aliases')
        seen.add(identity)


def _validate_core_preference(path, value):
    if path == ('desktop', 'worktree-upstream-refresh-mode') and value != 'best-effort':
        raise ValueError('Unsupported reviewed Desktop worktree refresh mode')
    if path in {('model',), ('model_reasoning_effort',)} and (type(value) is not str or not value.strip()
            or len(value) > 256 or any(ord(char) < 32 for char in value)):
        raise ValueError('Selected model or reasoning effort must be a bounded nonempty identifier')
    if path in {('desktop', 'git-commit-instructions'), ('desktop', 'git-pr-instructions'),
                ('desktop', 'code-review-local-instructions')} and type(value) is not str:
        raise ValueError('Desktop instructions must be text')
    if path in STUDIO_BOOLEAN_PREFERENCES and type(value) is not bool:
        raise ValueError('Studio Desktop preference must be a boolean')
    if path == STUDIO_MERGE_METHOD and (type(value) is not str or value not in ('merge', 'squash')):
        raise ValueError('Studio Desktop merge method must be merge or squash')


def _validate_daybreak(value):
    if (type(value) is not dict or set(value) != {'accountId', 'userId', 'enabled'}
            or type(value['enabled']) is not bool
            or any(type(value[key]) is not str or not value[key].strip()
                   or len(value[key]) > 256 for key in ('accountId', 'userId'))):
        raise ValueError('Daybreak preference requires account, user and enabled fields')


DISPLAY_PATHS = {
    ('desktop', 'codex-micro-layout'), ('desktop', 'appearanceDarkChromeTheme'),
    ('desktop', 'appearanceDarkCodeThemeId'), ('desktop', 'autoArchiveAfterDays'),
}


def validate_desktop_change(path: tuple, new: dict) -> None:
    """Validate new slots narrowly while keeping custom themes blocked."""
    if not new['present']:
        return
    value = new['value']
    _validate_core_preference(path, value)
    if path == ('desktop', 'daybreak-enabled'):
        _validate_daybreak(value)
    if path in DISPLAY_PATHS:
        _repair_module().validate_display_preference(path, value, equal)
    if path == ('plugins', 'codex-app-tools@openai-bundled') and (
            type(value) is not dict or set(value) != {'enabled'}
            or type(value['enabled']) is not bool):
        raise ValueError('App tools permits only an explicit enabled boolean')


def micro_layout() -> dict:
    return _repair_module().micro_layout()


@functools.cache
def _repair_module():
    path = Path(__file__).resolve().with_name('desktop_repair.py')
    if path.is_symlink():
        raise ValueError('Desktop repair source must not be a symlink')
    spec = importlib.util.spec_from_file_location('desktop_repair', path)
    if spec is None or spec.loader is None:
        raise ValueError('Desktop repair source is unavailable')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _repair_operations(module):
    return module.RepairOperations(get, equal, sha, overlay, delta)


def hook_quote_candidate(expected_text: str, observed_text: str) -> dict:
    """Restore sealed text only when changed Braid commands have identical literals."""
    module = _repair_module()
    return module.hook_quote_candidate(expected_text, observed_text, _repair_operations(module))


def paired_repair_candidate(installed: str, observed: str, expected_hooks: str,
                            observed_hooks: str, *, hook_source: str) -> dict:
    """Prepare a verified pair; installation callers own publication."""
    module = _repair_module()
    return module.paired_repair_candidate(
        installed, observed, expected_hooks, observed_hooks, hook_source, _repair_operations(module))


def repair_candidate(installed: str, observed: str) -> dict:
    """Prepare candidate config text and leave runtime state with the caller."""
    module = _repair_module()
    return module.repair_candidate(installed, observed, _repair_operations(module))


def reviewed_rollback(original: str, installed: str, changes: list, *, baseline_kind: str = 'file') -> str:
    """Bind reviewed hook changes to the same trusted rollback identity."""
    module = _repair_module()
    return module.reviewed_rollback(original, installed, changes, baseline_kind,
                                    _repair_operations(module), consent_additions)


def overlay(original: str, changes: list) -> str:
    """Render through the existing generator and prove a lossless TOML roundtrip."""
    spec = importlib.util.spec_from_file_location(
        'desktop_toml', Path(__file__).resolve().parents[2] / 'scripts/generate-codex-policy.py')
    generator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generator)
    data = tomllib.loads(original)
    for change in changes:
        put(data, tuple(change['path']), change['after'])
    rendered = generator.toml_document(json.loads(json.dumps(data, sort_keys=True)))
    if not equal(tomllib.loads(rendered), data):
        raise ValueError('Desktop rollback TOML could not roundtrip')
    return rendered


def _read_pinned_review(path: Path, digest: str) -> bytes:
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
            or info.st_size > MAX_REVIEW_BYTES):
        raise ValueError('Desktop review must be a private unaliased regular file')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        opened = os.fstat(stream.fileno())
        raw = stream.read(MAX_REVIEW_BYTES + 1)
    if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino) or sha(raw) != digest:
        raise ValueError('Desktop review digest or generation changed')
    return raw


def _unique_review_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate Desktop review field')
        result[key] = value
    return result

def _require_review_identity(data, state, plan, plan_digest):
    keys = {'schema_version', 'state_dir', 'home', 'package_digest', 'plan_digest',
            'installed', 'observed', 'original', 'rollback', 'changes'}
    if (not isinstance(data, dict) or set(data) != keys
            or type(data['schema_version']) is not int or data['schema_version'] != 1
            or data['state_dir'] != str(state) or data['home'] != plan['home']
            or data['package_digest'] != plan['package_digest']
            or data['plan_digest'] != plan_digest):
        raise ValueError('Desktop review belongs to another installation')
    if any(not isinstance(data[k], str) for k in ('installed', 'observed', 'original', 'rollback')):
        raise ValueError('Invalid Desktop review configuration')


def _require_review_backup(backup, original_record, original):
    backup_info = backup.lstat()
    if (not stat.S_ISREG(backup_info.st_mode) or backup_info.st_uid != os.getuid()
            or backup_info.st_nlink != 1):
        raise ValueError('Desktop review backup must be an owned unaliased regular file')
    backup_fd = os.open(backup, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(backup_fd, 'rb') as stream:
        backup_raw = stream.read(MAX_REVIEW_BYTES + 1)
    if (sha(original.encode()) != original_record['sha256']
            or sha(backup_raw) != original_record['sha256']):
        raise ValueError('Desktop review backup changed')


def _require_review_baseline(data, state, original_record):
    backup = state / 'backups/config.toml'
    if original_record['kind'] == 'absent':
        if data['original'] != '' or os.path.lexists(backup):
            raise ValueError('Desktop review absent baseline changed')
    elif original_record['kind'] == 'file':
        _require_review_backup(backup, original_record, data['original'])
    else:
        raise ValueError('Unsupported Desktop review config baseline')


def _require_plan_agreement(data, plan, baseline_kind):
    if (sha(data['installed'].encode()) != plan['expected']['config.toml']['sha256']
            or not equal(delta(data['installed'], data['observed'],
                               hook_source=str(Path(plan['home']) / '.codex/hooks.json')), data['changes'])
            or reviewed_rollback(data['original'], data['installed'], data['changes'],
                                 baseline_kind=baseline_kind) != data['rollback']):
        raise ValueError('Desktop review disagrees with the verified installation')


def load(path: Path, digest: str, *, state: Path, plan_digest: str,
         plan: dict) -> dict:
    """Validate the private review pin and recompute every derived field."""
    if path == state / 'desktop-review.json':
        path = review_path(state, digest)
    raw = _read_pinned_review(path, digest)
    data = json.loads(raw, object_pairs_hook=_unique_review_keys)
    _require_review_identity(data, state, plan, plan_digest)
    baseline = plan['before']['config.toml']
    _require_review_baseline(data, state, baseline)
    _require_plan_agreement(data, plan, baseline['kind'])
    return data


def consent_removals(before, after):
    return _repair_module().consent_removals(before, after, equal)
