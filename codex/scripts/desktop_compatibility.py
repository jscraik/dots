"""Exact, operator-pinned Desktop restart delta; never an automatic exemption."""
import copy
import hashlib
import importlib.util
import json
import os
import re
import shlex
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


def put(data: dict, path: tuple, value: dict) -> None:
    if not value['present']:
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


def desktop_instruction_errors(canonical, observed, rows, approved_paths):
    """Compare instruction settings using only exact, canonically anchored approvals."""
    errors = []
    for path in (*approved_paths, ('desktop', 'git-pr-watch-instructions')):
        expected = get(canonical, path)
        selected = [row for row in rows if row.get('path') == list(path) and path in approved_paths]
        if selected:
            if len(selected) != 1:
                errors.append(f"Installed Desktop instruction approval differs from canonical source: {'.'.join(path)}")
                continue
            before = selected[0].get('before')
            approved = selected[0].get('after')
            for value in (before, approved):
                if (not isinstance(value, dict) or type(value.get('present')) is not bool
                        or set(value) != ({'present', 'value'} if value['present'] else {'present'})):
                    raise ValueError('Installed Desktop instruction approval is malformed')
                validate_desktop_change(path, value)
            if not equal(before, expected) and not equal(approved, expected):
                errors.append(f"Installed Desktop instruction approval differs from canonical source: {'.'.join(path)}")
                continue
            expected = approved
        if not equal(expected, get(observed, path)):
            errors.append(f"Installed instruction differs from canonical source: {'.'.join(path)}")
    return errors


def delta(installed: str, observed: str, *, hook_source: str | None = None) -> list:
    """Permit only finite reviewed slots; all other policy must agree exactly."""
    before, after = tomllib.loads(installed), tomllib.loads(observed)
    reduced = copy.deepcopy(after)
    changes = []
    # Reset proposals need the same installation binding as hook consent review.
    studio_resets = tuple(
        path for path in (('desktop', 'code-review-local-instructions'), *STUDIO_BOOLEAN_PREFERENCES, STUDIO_MERGE_METHOD)
        if hook_source is not None and get(before, path)['present'] and not get(after, path)['present']
    )
    for path in (*PATHS, *studio_resets):
        old, new = get(before, path), get(after, path)
        if not equal(old, new):
            validate_desktop_change(path, new)
            changes.append({'path': list(path), 'before': old, 'after': new})
            put(reduced, path, old)
    # Only an installation-bound proposal may retain newly granted native
    # consent. Existing hashes cannot be replaced through this route.
    path = ('hooks', 'state')
    old, new = get(before, path), get(after, path)
    omitted_revocation = (not new['present'] and old['present']
                          and type(old['value']) is dict)
    partial_revocation = consent_removals(old.get('value'), new.get('value'))
    if (hook_source is not None and not equal(old, new)
            and (omitted_revocation or partial_revocation or new['present']
                 and (not old['present'] or old['value'] == {} or new['value'] == {}
                      or consent_additions(old['value'], new['value'])))):
        selected = new.get('value', {})
        if old['present'] and consent_additions(old['value'], selected):
            # Other installed sources retain their exact existing records. All
            # additions and this source's aliases still undergo full validation.
            selected = {key: value for key, value in selected.items()
                if key not in old['value'] or type(key) is str
                and key.rsplit(':', 3)[0] in {hook_source, 'user:' + hook_source}}
        if not partial_revocation:
            validate_native_consent(selected, hook_source)
        changes.append({'path': list(path), 'before': old, 'after': new})
        put(reduced, path, old)
    else:
        old_states = before.get('hooks', {}).get('state', {})
        new_states = after.get('hooks', {}).get('state', {})
        if type(old_states) is not dict or type(new_states) is not dict or old_states.keys() != new_states.keys():
            raise ValueError('Hook consent identities changed')
        for identity, old in old_states.items():
            new = new_states[identity]
            if equal(old, new):
                continue
            if (type(old) is not dict or type(new) is not dict
                    or type(old.get('enabled', True)) is not bool or type(new.get('enabled')) is not bool
                    or type(old.get('trusted_hash')) is not str
                    or not re.fullmatch('sha256:[0-9a-f]{64}', old['trusted_hash'])
                    or not equal({k: v for k, v in old.items() if k != 'enabled'},
                                 {k: v for k, v in new.items() if k != 'enabled'})):
                raise ValueError('Only existing trusted hook enabled booleans may be reviewed')
            path = ('hooks', 'state', identity, 'enabled')
            old_value, new_value = get(before, path), get(after, path)
            changes.append({'path': list(path), 'before': old_value, 'after': new_value})
            put(reduced, path, old_value)
    # Empty parent tables are semantic TOML state too. Do not erase arbitrary
    # tables to manufacture policy agreement after deleting a known leaf.
    for parent in ('plugins', 'mcp_servers', 'marketplaces', 'desktop', 'hooks'):
        if parent not in before and reduced.get(parent) == {}:
            reduced.pop(parent)
    if not equal(before, reduced):
        raise ValueError('Desktop delta contains an unreviewable policy change')
    return changes


def consent_additions(before: object, after: object) -> bool:
    """Recognise strict additions without changing any existing identity bytes."""
    return (type(before) is dict and type(after) is dict and before.keys() < after.keys()
            and all(equal(value, after[key]) for key, value in before.items()))


def consent_removals(before: object, after: object) -> bool:
    """Recognise revocations without granting or changing any existing consent."""
    if type(before) is not dict or type(after) is not dict or not after or not after.keys() < before.keys():
        return False
    for identity, retained in after.items():
        prior = before[identity]
        if type(prior) is not dict or type(retained) is not dict:
            return False
        if not equal({'enabled': True} | prior, {'enabled': True} | retained):
            return False
    enabled = {key.removeprefix('user:') for key, row in after.items()
               if row.get('enabled', True) is True}
    return not any(type(before[key]) is dict and before[key].get('enabled') is False
                   and key.removeprefix('user:') in enabled for key in before.keys() - after.keys())


def validate_native_consent(states: object, hook_source: str) -> None:
    """Restrict an explicit review to this installation's native user hooks."""
    source = Path(hook_source)
    if not source.is_absolute() or '..' in source.parts or type(states) is not dict:
        raise ValueError('Native consent needs the exact installed hook source and a state table')
    events = {'session_start', 'session_end', 'interrupt', 'user_prompt_submit', 'pre_tool_use', 'permission_request',
              'post_tool_use', 'pre_compact', 'post_compact', 'stop',
              'subagent_start', 'subagent_stop'}
    seen = set()
    for key, row in states.items():
        parts = key.rsplit(':', 3) if type(key) is str else []
        if (len(parts) != 4 or parts[0] not in {hook_source, 'user:' + hook_source} or parts[1] not in events
                or any(not re.fullmatch(r'0|[1-9][0-9]*', index) for index in parts[2:])
                or type(row) is not dict or not {'trusted_hash'} <= set(row) <= {'enabled', 'trusted_hash'}
                or type(row.get('enabled', True)) is not bool or type(row['trusted_hash']) is not str
                or not re.fullmatch(r'sha256:[0-9a-f]{64}', row['trusted_hash'])):
            raise ValueError('Native consent contains an unbound identity or invalid trust state')
        identity = tuple(parts[1:])
        if identity in seen:
            raise ValueError('Native consent contains duplicate hook aliases')
        seen.add(identity)


def validate_desktop_change(path: tuple, new: dict) -> None:
    """Validate new slots narrowly; custom themes need a separate schema port."""
    if not new['present']:
        return
    value = new['value']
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
    if path == ('desktop', 'daybreak-enabled') and (
            type(value) is not dict or set(value) != {'accountId', 'userId', 'enabled'}
            or type(value['enabled']) is not bool
            or any(type(value[key]) is not str or not value[key].strip()
                   or len(value[key]) > 256 for key in ('accountId', 'userId'))):
        raise ValueError('Daybreak preference requires account, user and enabled fields')
    if path == ('desktop', 'codex-micro-layout'):
        flag = value.get('separateMicrophoneKeys') if type(value) is dict else None
        expected = micro_layout()
        expected['separateMicrophoneKeys'] = flag
        if type(flag) is not bool or not equal(value, expected):
            raise ValueError('Unreviewed Codex Micro bindings remain blocking')
    if path == ('desktop', 'appearanceDarkChromeTheme'):
        raise ValueError('Custom Chrome theme changes require schema validation')
    if path == ('desktop', 'appearanceDarkCodeThemeId') and value != 'codex':
        raise ValueError('Only the verified codex dark code theme is supported')
    if path == ('desktop', 'autoArchiveAfterDays') and (type(value) is not int or value < 0):
        raise ValueError('Auto-archive days must be a nonnegative integer')
    if path == ('plugins', 'codex-app-tools@openai-bundled') and (
            type(value) is not dict or set(value) != {'enabled'}
            or type(value['enabled']) is not bool):
        raise ValueError('App tools permits only an explicit enabled boolean')


def micro_layout() -> dict:
    """Verified bundled default in TOML form; nullable encoder fields are absent."""
    return {'version': 1, 'encoderMode': 'composer-navigation',
        'voiceButtonMode': 'push-to-talk', 'separateMicrophoneKeys': False,
        'slots': {key: {'keycapId': value} for key, value in (
            ('ACT06', 'FAST'), ('ACT07', 'APPR'), ('ACT08', 'REJ'), ('ACT09', 'SPLIT'),
            ('ACT10', 'MIC1'), ('ACT11', 'EMPT1'), ('ACT10_ACT11', 'MIC'), ('ACT12', 'CODEX'))},
        'analogStick': {key: {'type': 'command', 'commandId': value} for key, value in (
            ('up', 'composer.togglePlanMode'), ('right', 'navigateForward'),
            ('down', 'toggleSidebar'), ('left', 'navigateBack'))}, 'encoder': {}}


def hook_quote_candidate(expected_text: str, observed_text: str) -> dict:
    """Restore sealed text only when changed Braid commands have identical literals."""
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate hook JSON key')
            result[key] = value
        return result
    expected = json.loads(expected_text, object_pairs_hook=unique)
    observed = json.loads(observed_text, object_pairs_hook=unique)
    if (type(expected) is not dict or type(observed) is not dict
            or type(expected.get('hooks')) is not dict or type(observed.get('hooks')) is not dict):
        raise ValueError('Hook declarations must be objects')
    reduced, changes = copy.deepcopy(observed), []
    for event, groups in expected['hooks'].items():
        current_groups = observed['hooks'].get(event)
        if type(groups) is not list or type(current_groups) is not list or len(groups) != len(current_groups):
            raise ValueError('Changed hook groups remain blocking')
        for group_index, (group, current_group) in enumerate(zip(groups, current_groups)):
            if type(group) is not dict or type(current_group) is not dict:
                raise ValueError('Hook groups must be objects')
            handlers, current_handlers = group.get('hooks'), current_group.get('hooks')
            if type(handlers) is not list or type(current_handlers) is not list or len(handlers) != len(current_handlers):
                raise ValueError('Changed hook handlers remain blocking')
            for handler_index, (handler, current_handler) in enumerate(zip(handlers, current_handlers)):
                if equal(handler, current_handler):
                    continue
                if (type(handler) is not dict or type(current_handler) is not dict
                        or handler.get('type') != 'command' or current_handler.get('type') != 'command'):
                    raise ValueError('Only Braid command quoting may be restored')
                commands = (handler.get('command'), current_handler.get('command'))
                arguments = []
                for command in commands:
                    if type(command) is not str or any(char in command for char in '\n\r\x00'):
                        raise ValueError('Command must be one literal line')
                    tokens = shlex.split(command)
                    if (not tokens or not Path(tokens[0]).is_absolute() or Path(tokens[0]).name != 'braid'
                            or any(not re.fullmatch(r'[A-Za-z0-9_./:@=+,-]+', token) for token in tokens)):
                        raise ValueError('Nonliteral Braid command remains blocking')
                    arguments.append(tokens)
                if arguments[0] != arguments[1]:
                    raise ValueError('Changed Braid arguments remain blocking')
                reduced['hooks'][event][group_index]['hooks'][handler_index]['command'] = commands[0]
                changes.append((re.sub('[^a-z]', '', event.lower()), group_index, handler_index))
    if not equal(expected, reduced) or len(set(changes)) != len(changes):
        raise ValueError('Other hook declaration changes remain blocking')
    return {'status': 'quote_candidate_only', 'candidate': expected_text,
            'candidate_sha256': sha(expected_text.encode()),
            'observed_sha256': sha(observed_text.encode()), 'identities': changes}


def paired_repair_candidate(installed: str, observed: str, expected_hooks: str,
                            observed_hooks: str, *, hook_source: str) -> dict:
    """Propose a matched sealed pair; never generate or grant fresh hook consent.

    Callers retain sealed-input/native provenance checks and publication authority.
    Mixed pairs remain rejected by the existing installer and receipt checks.
    """
    source = Path(hook_source)
    if not source.is_absolute() or '..' in source.parts:
        raise ValueError('Hook source must be an absolute admitted path')
    hook_candidate = hook_quote_candidate(expected_hooks, observed_hooks)
    before, after = tomllib.loads(installed), tomllib.loads(observed)
    old_states, new_states = get(before, ('hooks', 'state')), get(after, ('hooks', 'state'))
    old = old_states.get('value', {})
    new = new_states.get('value', {})
    if type(old) is not dict or type(new) is not dict or old.keys() != new.keys():
        raise ValueError('Changed hook consent identities remain blocking')
    restored, identities = [], set()
    for key in old:
        if equal(old[key], new[key]):
            continue
        parts = key.rsplit(':', 3)
        if (len(parts) != 4 or parts[0] not in {hook_source, 'user:' + hook_source}
                or not all(re.fullmatch('[0-9]+', part) for part in parts[-2:])
                or type(old[key]) is not dict or type(new[key]) is not dict):
            raise ValueError('Unbound hook consent change')
        identity = (re.sub('[^a-z]', '', parts[1].lower()), int(parts[2]), int(parts[3]))
        if identity in identities:
            raise ValueError('Ambiguous hook consent identity')
        if (not equal({k: v for k, v in old[key].items() if k != 'trusted_hash'},
                      {k: v for k, v in new[key].items() if k != 'trusted_hash'})
                or any(type(row.get('trusted_hash')) is not str or
                       not re.fullmatch('sha256:[0-9a-f]{64}', row['trusted_hash']) for row in (old[key], new[key]))):
            raise ValueError('Only an existing consent hash may be restored')
        identities.add(identity)
        restored.append({'path': ['hooks', 'state', key, 'trusted_hash'],
            'before': {'present': True, 'value': new[key]['trusted_hash']},
            'after': {'present': True, 'value': old[key]['trusted_hash']}})
    if identities != set(hook_candidate['identities']):
        raise ValueError('Consent changes do not match quote-only declarations')
    proposal = repair_candidate(installed, overlay(observed, restored))
    proposal.update(status='paired_repair_candidate_only',
        observed_sha256=sha(observed.encode()), hooks_candidate=hook_candidate['candidate'],
        hooks_candidate_sha256=hook_candidate['candidate_sha256'],
        observed_hooks_sha256=hook_candidate['observed_sha256'])
    proposal['canonical_restorations'].extend(restored)
    return proposal


def repair_candidate(installed: str, observed: str) -> dict:
    """Prepare text only; never accept unrepaired drift or publish runtime state.

    Installation callers retain canonical validation, sealed-plan validation,
    managed-target checks and explicit digest-bound operator acceptance.
    """
    canonical, current = tomllib.loads(installed), tomllib.loads(observed)
    feature_path = ('features', 'multi_agent')
    expected, actual = get(canonical, feature_path), get(current, feature_path)
    restorations = []
    # Only a sealed predecessor that declared the V1 setting may restore it.
    if expected['present'] and type(expected['value']) is not bool:
        raise ValueError('Canonical multi_agent must be boolean when present')
    if expected['present'] and not equal(expected, actual):
        if actual['present']:
            raise ValueError('Explicit multi_agent policy changes remain blocking')
        restorations.append({'path': list(feature_path), 'before': actual, 'after': expected})
    aliases = ('sandbox_mode', 'sandbox_workspace_write')
    if any(key in canonical for key in aliases):
        raise ValueError('Canonical policy must use named permissions without legacy aliases')
    if any(key in current for key in aliases):
        selected = canonical.get('default_permissions')
        permissions = canonical.get('permissions')
        if type(selected) is not str or type(permissions) is not dict:
            raise ValueError('Canonical named permissions are required')
        profile = permissions.get(selected)
        if (type(profile) is not dict or profile.get('extends') != ':workspace'
                or type(profile.get('network')) is not dict
                or profile['network'].get('enabled') is not True
                or current.get('sandbox_mode') != 'workspace-write'
                or not equal(current.get('sandbox_workspace_write'), {'network_access': True})):
            raise ValueError('Legacy alias shape is outside this bounded repair')
        for key in aliases:
            restorations.append({'path': [key], 'before': get(current, (key,)),
                                 'after': {'present': False}})
    normalized = overlay(observed, restorations)
    desktop_changes = delta(installed, normalized)
    candidate = overlay(installed, desktop_changes)
    if not equal(delta(installed, candidate), desktop_changes):
        raise ValueError('Repaired Desktop delta did not roundtrip')
    return {'schema_version': 1, 'status': 'repair_candidate_only',
            'installed_sha256': sha(installed.encode()),
            'observed_sha256': sha(observed.encode()),
            'candidate_sha256': sha(candidate.encode()), 'candidate': candidate,
            'desktop_changes': desktop_changes, 'canonical_restorations': restorations}


def reviewed_rollback(original: str, installed: str, changes: list, *, baseline_kind: str = 'file') -> str:
    """A toggle must also bind an unchanged trusted identity in the rollback home."""
    if baseline_kind not in {'file', 'absent'} or baseline_kind == 'absent' and original != '':
        raise ValueError('Invalid config baseline kind')
    if baseline_kind == 'absent' and (not changes or any(
            tuple(row['path']) != ('hooks', 'state') or not row['after'].get('value')
            for row in changes)):
        raise ValueError('Absent config baseline permits only a nonempty native consent review')
    before, current = tomllib.loads(original), tomllib.loads(installed)
    for row in changes:
        path = tuple(row['path'])
        if path[:2] != ('hooks', 'state'):
            continue
        if path == ('hooks', 'state'):
            if (row['after'] in ({'present': False}, {'present': True, 'value': {}})
                    or consent_removals(row['before'].get('value'), row['after'].get('value'))):
                if (not equal(get(before, path), get(current, path))
                        or not equal(get(current, path), row['before'])):
                    raise ValueError('Revocation needs an unchanged trusted rollback baseline')
                continue
            original_state, installed_state = get(before, path), get(current, path)
            if (original_state['present'] and installed_state['present']
                    and equal(original_state, installed_state)
                    and equal(installed_state, row['before'])
                    and consent_additions(installed_state['value'], row['after']['value'])):
                continue
            if (any(value['present'] and value['value'] != {}
                    for value in (original_state, installed_state))
                    or not equal(installed_state, row['before'])):
                raise ValueError('New native consent requires a trust-free unchanged baseline')
            continue
        old = get(before, path[:3])
        selected = get(current, path[:3])
        if (not old['present'] or not selected['present']
                or type(old['value']) is not dict or type(selected['value']) is not dict
                or not equal({k: v for k, v in old['value'].items() if k != 'enabled'},
                             {k: v for k, v in selected['value'].items() if k != 'enabled'})):
            raise ValueError('Hook toggle has no unchanged trusted rollback identity')
    return overlay(original, changes)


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


def load(path: Path, digest: str, *, state: Path, plan_digest: str,
         plan: dict) -> dict:
    """Validate the private review pin and recompute every derived field."""
    if path == state / 'desktop-review.json':
        path = review_path(state, digest)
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
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate Desktop review field')
            result[key] = value
        return result

    data = json.loads(raw, object_pairs_hook=unique)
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
    backup = state / 'backups/config.toml'
    original_record = plan['before']['config.toml']
    if original_record['kind'] == 'absent':
        if data['original'] != '' or os.path.lexists(backup):
            raise ValueError('Desktop review absent baseline changed')
    elif original_record['kind'] == 'file':
        backup_info = backup.lstat()
        if (not stat.S_ISREG(backup_info.st_mode) or backup_info.st_uid != os.getuid()
                or backup_info.st_nlink != 1):
            raise ValueError('Desktop review backup must be an owned unaliased regular file')
        backup_fd = os.open(backup, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(backup_fd, 'rb') as stream:
            backup_raw = stream.read(2 * 1024 * 1024 + 1)
        if (sha(data['original'].encode()) != original_record['sha256']
                or sha(backup_raw) != original_record['sha256']):
            raise ValueError('Desktop review backup changed')
    else:
        raise ValueError('Unsupported Desktop review config baseline')
    if (sha(data['installed'].encode()) != plan['expected']['config.toml']['sha256']
            or not equal(delta(data['installed'], data['observed'],
                               hook_source=str(Path(plan['home']) / '.codex/hooks.json')), data['changes'])
            or reviewed_rollback(data['original'], data['installed'], data['changes'],
                                 baseline_kind=original_record['kind']) != data['rollback']):
        raise ValueError('Desktop review disagrees with the verified installation')
    return data
