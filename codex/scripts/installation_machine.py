"""Reconcile only reviewed Desktop and project changes against the previous machine policy."""

import copy
import hashlib
import json
import re
import tomllib
from pathlib import Path


def helper_children(scope, parent, previous_projects, excluded, preserved):
    children = []
    for root in scope.trusted_project_roots({'projects': previous_projects}):
        resolved = root.resolve()
        if root == parent or not scope.path_under_native_only_root(root, resolved, (parent,)):
            continue
        exclusions = scope.native_only_exclusions(excluded, preserved, requested=root, resolved=resolved)
        if scope.path_under_native_only_root(root, resolved, exclusions):
            continue
        if root != resolved or not root.is_relative_to(parent):
            raise ValueError('Reviewed parent trust would change helper access through an existing project alias')
        children.append(str(root))
    return children


def upstream_digests(template, tables):
    return {key: hashlib.sha256(json.dumps(template[key], sort_keys=True).encode()).hexdigest() for key in tables}


def observed_policy(compat, observed, upstream, paths, tables):
    desktop = []
    for path in paths:
        value = compat.get(observed, path)
        if value['present']:
            compat.validate_desktop_change(path, value)
            desktop.append({'path': list(path), 'after': value})
    policy = {'schema_version': 1, 'upstream': upstream, 'desktop': desktop, 'predecessor': None}
    expected = {name: observed.get(name, {}) for name in tables}
    return policy, expected


def reviewed_row(compat, row, old, path, desktop, baseline_paths):
    prior_row = desktop.get(path, {})
    desktop[path] = {'path': row['path'], 'after': row['after']}
    if path in baseline_paths:
        # A prior approval can become canonical before the next review.
        anchor = compat.get(old, path)
        if not compat.equal(anchor, prior_row.get('after')):
            anchor = prior_row.get('before', row.get('before', anchor))
        desktop[path]['before'] = anchor


def update_desktop(compat, old, desktop, desktop_review, studio, paths, baseline_paths):
    for row in desktop_review['changes']:
        path = tuple(row['path'])
        if (path in paths or (path in baseline_paths and path in desktop)
                or (studio and path in baseline_paths and 'before' in row)):
            reviewed_row(compat, row, old, path, desktop, baseline_paths)


def apply_node_change(desktop, expected):
    node_repl = desktop.get(('mcp_servers', 'node_repl'))
    if node_repl:
        if node_repl['after']['present']:
            expected['mcp_servers']['node_repl'] = node_repl['after']['value']
        else:
            expected['mcp_servers'].pop('node_repl', None)


def previous_policy(previous, upstream, tables):
    policy, old = previous
    if policy['upstream'] != upstream:
        raise ValueError('Reviewed source changed controls for preserved MCP or project trust policy')
    expected = {name: copy.deepcopy(old.get(name, {})) for name in tables}
    desktop = {tuple(row['path']): row for row in policy['desktop']}
    return policy, old, expected, desktop


def apply_review(policy, expected, project_review, desktop_review):
    expected['projects'].update({name: {'trust_level': 'trusted'} for name in project_review['additional_projects']})
    policy['project_review'] = project_review
    if project_review.get('studio', {}).get('use_shared_pr_instructions') is True:
        policy['desktop'] = [row for row in policy['desktop'] if row['path'] != ['desktop', 'git-pr-instructions']]
    for key in ('create_readiness_project', 'body_repair_project', 'hosted_readiness_project', 'hook_event_directory'):
        if key in project_review:
            policy[key] = project_review[key]
    retirement = project_review.get('studio', {}).get('braid_retirement')
    if desktop_review and 'retained_hook_state' in desktop_review:
        policy['braid_retirement']['hooks_state'] = desktop_review['retained_hook_state']
    if retirement is not None:
        policy['braid_retirement'] = retirement


def overlay(generated, policy, expected, approved, aikido_launcher, compat, tables):
    if (type(approved) is not dict or set(approved) != set(tables)
            or any(type(value) is not dict for value in approved.values())
            or not compat.equal(expected, approved)):
        raise ValueError('Explicit reviewed machine policy must match the pinned MCP and project trust tables')
    selected = copy.deepcopy(approved)
    if aikido_launcher is not None:
        selected['mcp_servers']['aikido']['command'] = str(aikido_launcher)
    selected['mcp_servers'].pop('node_repl', None)
    changes = [{'path': [key], 'after': {'present': True, 'value': value}}
               for key, value in selected.items()]
    return compat.overlay(generated, changes), policy


def validate_policy(policy):
    if (type(policy) is not dict or set(policy) - {'instruction_update', 'project_review', 'native_only_projects',
                                      'native_only_project_exceptions', 'braid_retirement', 'runner_policy',
                                      'create_readiness_project', 'body_repair_project',
                                      'hosted_readiness_project', 'hook_event_directory'} != {'schema_version', 'upstream', 'desktop', 'predecessor'}
            or type(policy['schema_version']) is not int or policy['schema_version'] != 1
            or type(policy['desktop']) is not list):
        raise ValueError('Invalid installation-local policy')
    review = policy.get('project_review')
    pinned = isinstance(review, dict) and 'runner_successor' in review
    digest = policy.get('runner_policy')
    valid = isinstance(digest, str) and re.fullmatch('[a-f0-9]{64}', digest)
    if (pinned or 'runner_policy' in policy) and (not valid or pinned and digest != review['runner_successor']):
        raise ValueError('Invalid installation-local runner approval')


def validate_baseline(key, before, compat):
    if (type(before) is not dict or type(before.get('present')) is not bool
            or set(before) != ({'present', 'value'} if before['present'] else {'present'})):
        raise ValueError('Invalid Studio Desktop policy baseline')
    compat.validate_desktop_change(key, before)


def validate_plugin(key, row, plugins):
    if key[0] == 'plugins' and key[1] in plugins and row['after']['present']:
        value = row['after']['value']
        if type(value) is not dict or type(value.get('enabled')) is not bool:
            raise ValueError('Desktop-owned plugin registration needs an explicit enabled boolean')


def desktop_rows(policy, canonical, compat, paths, baseline_paths, plugins):
    rows = {}
    for row in policy['desktop']:
        key = tuple(row['path'])
        fields = {'path', 'after', 'before'} if key in baseline_paths else {'path', 'after'}
        if set(row) != fields or key not in paths + baseline_paths or key in rows:
            raise ValueError('Unexpected preserved Desktop setting')
        compat.validate_desktop_change(key, row['after'])
        before = row.get('before', compat.get(canonical, key))
        if key in baseline_paths:
            validate_baseline(key, before, compat)
        validate_plugin(key, row, plugins)
        rows[key] = dict(row, before=before)
    return list(rows.values())


def hook_toggles(previous, observed, changes, compat, old_states, new_states):
    for identity, value in new_states.items():
        if ('hooks', 'state') in changes:
            break
        old = old_states[identity]
        if 'enabled' not in value:
            continue
        if (type(value.get('enabled')) is not bool
                or not compat.equal({k: v for k, v in old.items() if k != 'enabled'},
                                    {k: v for k, v in value.items() if k != 'enabled'})):
            raise ValueError('Reviewed hook trust changed')
        path = ('hooks', 'state', identity, 'enabled')
        changes[path] = {'path': list(path), 'before': compat.get(previous, path),
                         'after': compat.get(observed, path)}
    return changes


def restored_preferences(compat, previous, observed, changes, themes):
    # Carry accepted absences through empty follow-ups. Theme and archive choices stay canonical.
    for path in compat.PATHS:
        if path in themes or path == ('desktop', 'autoArchiveAfterDays'):
            continue
        value = compat.get(observed, path)
        compat.validate_desktop_change(path, value)
        changes[path] = {'path': list(path), 'before': compat.get(previous, path), 'after': value}


def merge_reviews(compat, review, local):
    changes = {tuple(row['path']): row for row in review['changes']}
    for row in local['changes']:
        path = tuple(row['path'])
        if path in changes and not compat.equal(changes[path]['after'], row['after']):
            raise ValueError('Desktop review differs from preserved installation-local policy')
        changes[path] = row
    return dict(review, changes=list(changes.values()))


def check_hook_identity(review, parsed, path, compat):
    previous = tomllib.loads(review['canonical'])
    old = previous.get('hooks', {}).get('state', {}).get(path[2])
    new = parsed.get('hooks', {}).get('state', {}).get(path[2])
    if (not isinstance(old, dict) or not isinstance(new, dict)
            or not compat.equal({k: v for k, v in old.items() if k != 'enabled'},
                                {k: v for k, v in new.items() if k != 'enabled'})):
        raise ValueError('New canonical hook trust differs from reviewed identity')


def reviewed_overlay(merged, canonical, review, compat, plugins):
    parsed = tomllib.loads(canonical)
    for row in review['changes']:
        path = tuple(row['path'])
        if len(path) == 2 and path[0] == 'plugins' and path[1] in plugins:
            continue
        if path[:2] == ('hooks', 'state') and len(path) >= 3:
            check_hook_identity(review, parsed, path, compat)
        value = compat.get(parsed, path)
        if not compat.equal(value, row['before']) and not compat.equal(value, row['after']):
            raise ValueError('New canonical policy conflicts with approved Desktop state')
    return compat.overlay(merged, review['changes'])


def transition_overlay(merged, transition, paths, compat):
    observed_preferences = tomllib.loads(transition['observed_config'])
    selected = []
    for path in paths:
        value = compat.get(observed_preferences, path)
        compat.validate_desktop_change(path, value)
        selected.append({'path': list(path), 'after': value})
    return compat.overlay(merged, selected)


def disable_all(parsed):
    # A generation may add or relocate hook identities. An operator
    # who disabled every hook must not acquire enabled replacements.
    preserved = copy.deepcopy(parsed)
    for value in preserved.get('hooks', {}).get('state', {}).values():
        value['enabled'] = False
    return preserved


def initial_changes(original, canonical, paths, compat):
    observed = tomllib.loads(original)
    policy = tomllib.loads(canonical)
    changes = []
    normalizers = []
    for path in paths:
        value = compat.get(observed, path)
        if not compat.equal(value, {'present': True, 'value': False}):
            raise ValueError('Prepared hook revocation changed')
        changes.append({'path': list(path), 'after': value})
        normalizers.append({'path': list(path), 'after': compat.get(policy, path)})
    return compat.overlay(original, normalizers), changes


def transition_changes(changes, selected, compat, paths):
    changes = [dict(row, after=compat.get(selected, ('hooks', 'state')))
               if row['path'] == ['hooks', 'state'] else row for row in changes]
    for path in paths:
        changes.append({'path': list(path), 'after': compat.get(selected, path)})
    for identity, value in selected.get('hooks', {}).get('state', {}).items():
        path = ('hooks', 'state', identity, 'enabled')
        if value.get('enabled') is False:
            changes = [row for row in changes if tuple(row['path']) != path]
            changes.append({'path': ['hooks', 'state', identity, 'enabled'],
                            'after': {'present': True, 'value': False}})
    return changes


def normalize_changes(original, canonical, changes, compat):
    observed, policy = tomllib.loads(original), tomllib.loads(canonical)
    normalizers = []
    for row in changes:
        path = tuple(row['path'])
        if not compat.equal(compat.get(observed, path), row['after']):
            raise ValueError('Approved Desktop registration changed after update')
        normalizers.append({'path': row['path'], 'after': compat.get(policy, path)})
    normalized = compat.overlay(original, normalizers)
    if ('hooks' not in policy and tomllib.loads(normalized).get('hooks') == {}
            and any(row['path'] == ['hooks', 'state'] for row in changes)):
        normalized = compat.overlay(normalized, [{'path': ['hooks'], 'after': {'present': False}}])
    return normalized, changes


def overlay_disables(merged, parsed, preserved, disabled, compat):
    if not compat.equal(parsed, preserved):
        merged = compat.overlay(merged, [
            {'path': ['hooks', 'state', key, 'enabled'], 'after': {'present': True, 'value': False}}
            for key in disabled])
    return merged


def validate_retirement_plugin(states, plugin_key):
    if plugin_key in states:
        plugin = states[plugin_key]
        if (type(plugin) is not dict or set(plugin) != {'trusted_hash', 'trusted_content_hash'}
                or any(type(value) is not str or not re.fullmatch('sha256:[0-9a-f]{64}', value)
                       for value in plugin.values())):
            raise ValueError('Invalid existing Studio plugin hook consent')


def validate_retirement_states(proof, observed, compat, active_source, old_ids):
    states = proof['hooks_state']
    if type(states) is not dict or not compat.equal(observed.get('hooks'), {'state': states}):
        raise ValueError('Studio native consent differs from the reviewed retirement')
    plugin_key = 'skill-factory@agent-skills-local:hooks/hooks.json:session_start:0:0'
    user_states = {key: value for key, value in states.items() if key != plugin_key}
    compat.validate_native_consent(user_states, active_source)
    identities = {tuple(key.rsplit(':', 3)[1:]) for key in user_states}
    if identities != {(event, str(group), str(hook)) for event, group, hook in old_ids} or any(
            row.get('enabled') is not False for row in user_states.values()):
        raise ValueError('Reviewed retirement requires every existing user hook to remain disabled')
    validate_retirement_plugin(states, plugin_key)


def is_legacy_notifier(notifier):
    return (type(notifier) is list and len(notifier) == 2
            and type(notifier[0]) is str and Path(notifier[0]).is_absolute()
            and '..' not in Path(notifier[0]).parts and Path(notifier[0]).name == 'SkyComputerUseClient'
            and notifier[1] == 'turn-ended')


def validate_toggles(old, new, active, source, compat):
    for key in old:
        if compat.equal(old[key], new[key]):
            continue
        if key not in active or type(old[key]) is not dict or type(new[key]) is not dict:
            raise ValueError('Studio trust review may toggle only active user hooks')
        compat.validate_native_consent({key: old[key]}, source)
        compat.validate_native_consent({key: new[key]}, source)
        if (type(new[key].get('enabled')) is not bool
                or not compat.equal({k: v for k, v in old[key].items() if k != 'enabled'},
                                    {k: v for k, v in new[key].items() if k != 'enabled'})):
            raise ValueError('Studio trust review cannot change a trusted hook hash')


def validate_studio_selection(studio):
    if (type(studio) is not dict or type(studio.get('reconcile_shared_defaults', False)) is not bool
            or set(studio) - {'braid_retirement', 'reconcile_shared_defaults', 'use_shared_pr_instructions'}
            != {'desktop_paths', 'catalogs', 'retire_legacy_notifier'}
            or type(studio['retire_legacy_notifier']) is not bool
            or type(studio['desktop_paths']) is not list):
        raise ValueError('Invalid Studio combined review selection')
    if 'use_shared_pr_instructions' in studio and (studio['use_shared_pr_instructions'] is not True
            or not studio.get('reconcile_shared_defaults') or ['desktop', 'git-pr-instructions'] in studio['desktop_paths']):
        raise ValueError('Shared PR instructions require shared review without a local edit')


def normalize_studio_hooks(expected, normalized, studio, retired, compat):
    if 'braid_retirement' in studio:
        if 'hooks' in expected or 'notify' in expected or studio['retire_legacy_notifier']:
            raise ValueError('Unexpected Studio retirement predecessor or notifier selection')
        del normalized['hooks']
        del normalized['notify']
    elif retired:
        compat.put(normalized, ('hooks', 'state'), compat.get(expected, ('hooks', 'state')))
    elif any(compat.get(config, ('hooks', 'state'))['present'] for config in (expected, normalized)):
        raise ValueError('Studio combined update requires a separate native hook consent review')
    if studio['retire_legacy_notifier']:
        notifier = normalized.get('notify')
        if 'notify' in expected or not is_legacy_notifier(notifier):
            raise ValueError('Studio notifier does not match the reviewed retirement')
        del normalized['notify']


def catalog_source(selection):
    if (type(selection) is not dict or set(selection) != {'source', 'last_revision'}
            or type(selection['source']) is not str or type(selection['last_revision']) is not str):
        raise ValueError('Invalid Studio marketplace selection')
    return Path(selection['source'])


def validate_catalog_metadata(selection, source, before, live, compat):
    if (not source.is_absolute() or str(source) != selection['source'] or '..' in source.parts
            or type(before) is not dict or type(live) is not dict
            or not compat.equal({k: v for k, v in before.items() if k not in {'last_revision', 'last_updated'}},
                                {k: v for k, v in live.items() if k not in {'last_revision', 'last_updated'}})
            or live.get('source_type') != 'local'):
        raise ValueError('Studio marketplace drift exceeds revision and timestamp metadata')


def validate_catalog_location(name, source, selection, live, home, mode, bundled):
    if (name == 'openai-primary-runtime' and selection['source'] != live.get('source')
            or name == 'openai-bundled' and source != home / bundled
            or mode == 'rehearsal' and not source.is_relative_to(home)):
        raise ValueError('Studio marketplace source differs from its admitted location')
    # Canonical preflight rehashes both selected trees before publication.
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', selection['last_revision']):
        raise ValueError('Studio marketplace selection requires a SHA-256 content pin')


def reviewed_repl_env(old, new):
    """Admit Desktop's complete audio registration once, keeping existing values pinned."""
    audio = {'SKY_ENABLE_AUDIO': '1', 'NODE_REPL_ENABLE_AUDIO': '1',
             'SKY_AUDIO_MODEL_ALLOWLIST': '["gpt-6.3-astra"]'}
    if type(old) is not dict or type(new) is not dict:
        raise ValueError('Studio node_repl review requires Desktop environment tables')
    if old.keys().isdisjoint(audio) and all(new.get(k) == v for k, v in audio.items()):
        return {key: value for key, value in new.items() if key not in audio}
    return new


def validate_repl(before, live, compat, allowed):
    old_repl, new_repl = before.get('value'), live['value']
    if (type(old_repl) is not dict or type(new_repl) is not dict
            or not compat.equal({k: v for k, v in old_repl.items() if k != 'env'},
                                {k: v for k, v in new_repl.items() if k != 'env'})):
        raise ValueError('Studio node_repl review admits only the existing launcher environment')
    old_env, new_env = old_repl.get('env'), new_repl.get('env')
    new_env = reviewed_repl_env(old_env, new_env)
    if (old_env.keys() != new_env.keys()
            or any(type(value) is not str or k not in allowed and value != old_env[k]
                   for k, value in new_env.items())):
        raise ValueError('Studio node_repl review admits only the known Desktop environment values')


def validate_setting(path, before, live, compat, allowed):
    if path == ('desktop', 'microphoneInputDeviceId'):
        if live['present'] and type(live['value']) is not str:
            raise ValueError('Studio microphone selection must be a device identifier')
        return
    if not live['present']:
        raise ValueError('Studio review cannot remove a preserved Desktop setting')
    compat.validate_desktop_change(path, live)
    if path == ('mcp_servers', 'node_repl'):
        validate_repl(before, live, compat, allowed)
    if path == ('desktop', 'conversationDetailMode') and live['value'] not in ('STEPS_PROSE', 'STEPS_COMMANDS'):
        raise ValueError('Unknown Desktop conversation detail mode')
    if path[0] == 'plugins' and (type(live['value']) is not dict
            or set(live['value']) != {'enabled'} or type(live['value']['enabled']) is not bool):
        raise ValueError('Studio plugin preference needs an explicit enabled boolean')


def validate_private_marketplace(home, value):
    source = home / '.local/share/no-ai-slop-private'
    if (value != {'source_type': 'local', 'source': str(source)}
            or not source.is_dir() or source.resolve() != source):
        raise ValueError('Studio private marketplace must match the local installation')


def studio_changes(expected, normalized, compat, paths, allowed, home):
    changes = []
    for path in paths:
        before, live = compat.get(expected, path), compat.get(normalized, path)
        if compat.equal(before, live):
            continue
        validate_setting(path, before, live, compat, allowed)
        if path == ('marketplaces', 'no-ai-slop-private'):
            validate_private_marketplace(home, live['value'])
        changes.append({'path': list(path), 'after': live})
        compat.put(normalized, path, before)
    return changes
