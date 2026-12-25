"""Managed installation desktop."""
import copy
import hashlib
import json
import tomllib
from pathlib import Path

# Bound by the installer after it authenticates this module.
api = None


def previous_review_state(descriptor, home):
    if (not isinstance(descriptor, dict) or set(descriptor) !=
            {'state_dir', 'plan_digest', 'review_sha256', 'home'} or descriptor['home'] != str(home)):
        raise ValueError('Invalid previous Desktop review descriptor')
    previous = api.SCOPE.physical(Path(descriptor['state_dir']))
    if not previous.is_relative_to(home) or previous.is_relative_to(home / '.codex'):
        raise ValueError('Previous Desktop review leaves private state')
    return previous


def load_previous_review(descriptor, home):
    previous = previous_review_state(descriptor, home)
    raw = api.SCOPE.read_regular(previous / 'plan.json')
    if hashlib.sha256(raw).hexdigest() != descriptor['plan_digest']:
        raise ValueError('Previous installation plan changed')
    plan = json.loads(raw, object_pairs_hook=api.SCOPE.unique)
    result = api.load_result(previous, plan)
    if plan.get('home') != str(home) or result['status'] != 'applied':
        raise ValueError('Previous installation is not applied')
    compat = api.module('previous_desktop', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    review = compat.load(previous / 'desktop-review.json', descriptor['review_sha256'],
                         state=previous, plan_digest=descriptor['plan_digest'], plan=plan)
    return review, plan, result


def packaged_previous_review():
    path = api.ROOT / 'codex/.previous-desktop-review.json'
    if not path.exists():
        return None
    context = api.SCOPE.context()
    descriptor = api.read_json(path)
    review, plan, _ = api.load_previous_review(descriptor, Path(context['home']))
    previous_payload = Path(descriptor['state_dir']) / 'payload'
    return dict(review, canonical=previous_canonical(previous_payload, plan))


def previous_canonical(previous_payload, plan):
    marker = api.read_json(previous_payload / 'codex/.deployment.json')
    if not isinstance(marker, dict):
        raise ValueError('Previous Desktop package marker is invalid')
    files = marker.get('files')
    if (not isinstance(files, list) or marker.get('package_digest') != plan['package_digest']
            or api.SCOPE.identity(files) != plan['package_digest']):
        raise ValueError('Previous Desktop package inventory changed')
    selected = [row for row in files if row.get('path') == 'codex/config.toml']
    canonical = api.SCOPE.read_regular(previous_payload / 'codex/config.toml')
    if len(selected) != 1 or hashlib.sha256(canonical).hexdigest() != selected[0].get('sha256'):
        raise ValueError('Previous Desktop canonical input changed')
    return canonical.decode()


THEME_PATHS = {('desktop', 'appearanceDarkChromeTheme'), ('desktop', 'appearanceDarkCodeThemeId')}
TRANSITION_PRESERVED_PATHS = {('desktop', 'git-commit-instructions'), ('desktop', 'git-pr-instructions'),
                               ('model',), ('model_reasoning_effort',), ('desktop', 'daybreak-enabled')}


def policy_transition():
    path = api.ROOT / 'codex/.policy-transition.json'
    if not path.exists():
        return None
    proof = api.read_json(path)
    validate_transition_proof(proof)
    return proof


def validate_transition_proof(proof):
    if (not isinstance(proof, dict) or set(proof) - {'usage_directory_repair'} != {'schema_version', 'previous',
            'canonical_sha256', 'bindings_sha256', 'source_inventory_sha256',
            'approved_projects', 'observed_config', 'next_state_dir'} or type(proof['schema_version']) is not int
            or proof['schema_version'] != 1):
        raise ValueError('Invalid canonical policy transition')
    if proof['next_state_dir'] != str(api.ROOT.parent):
        raise ValueError('Canonical transition belongs to another package')
    if hashlib.sha256(api.SCOPE.read_regular(api.ROOT / 'codex/config.toml')).hexdigest() != proof['canonical_sha256']:
        raise ValueError('Canonical transition configuration changed')
    if api.SCOPE.identity(api.read_json(api.ROOT / 'codex/.public-source.json')) != proof['source_inventory_sha256']:
        raise ValueError('Canonical transition source inventory changed')


def rebase_hook_identity(key, old_prefix, new_prefix):
    scope = 'user:' if key.startswith('user:') else ''
    bare = key[len(scope):]
    return scope + new_prefix + bare[len(old_prefix):] if bare.startswith(old_prefix) else key


def rebase_reviewed_hook_keys(text, review):
    """Rebase package-local historical keys only; never change hook trust values."""
    compat = api.module('rebase_hook_keys', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    data = tomllib.loads(text)
    states = data.get('hooks', {}).get('state', {})
    old_prefix = str(Path(review['state_dir']) / 'payload') + '/'
    new_prefix = str(api.ROOT) + '/'
    rebased = rebase_hook_states(states, old_prefix, new_prefix)
    if states == rebased:
        return text
    return compat.overlay(text, [{'path': ['hooks', 'state'],
                                 'after': {'present': True, 'value': rebased}}])


def rebase_hook_states(states, old_prefix, new_prefix):
    rebased = {}
    for key, value in states.items():
        target = rebase_hook_identity(key, old_prefix, new_prefix)
        if target in rebased:
            raise ValueError('Hook identity rebase is ambiguous')
        rebased[target] = value
    return rebased


def reviewed_runner_preferences(policy):
    preferences = api.runner_preferences()
    if 'runner_successor' in (policy.get('project_review') or {}):
        return preferences
    review = api.packaged_previous_review()
    timestamp = ('marketplaces', 'openai-bundled', 'last_updated')
    for row in review['changes'] if review else ():
        if tuple(row['path']) == timestamp:
            preferences[timestamp] = row['after']
    return preferences


def machine_desktop_review():
    path = api.ROOT / api.MACHINE_POLICY
    if not path.exists():
        return None
    policy = api.read_json(path)
    machine = api.SCOPE._load_sibling('installation_machine')
    machine.validate_policy(policy)
    compat = api.module('local_desktop_validation', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    canonical = tomllib.loads(api.SCOPE.read_regular(api.ROOT / 'codex/config.toml').decode())
    rows = machine.desktop_rows(policy, canonical, compat, api.LOCAL_DESKTOP_PATHS,
                                api.studio_baseline_preferences(compat), api.LOCAL_DESKTOP_PLUGINS)
    if policy.get('runner_policy'):
        for key, after in reviewed_runner_preferences(policy).items():
            rows.append({'path': list(key), 'before': compat.get(canonical, key), 'after': after})
    return {'state_dir': str(api.ROOT.parent), 'changes': rows}


def reviewed_native_hook_changes(previous, observed, changes, compat, home):
    old_states = previous.get('hooks', {}).get('state', {})
    new_states = observed.get('hooks', {}).get('state', {})
    if ('hooks', 'state') in changes and compat.consent_removals(old_states, new_states):
        return changes
    if not old_states and (compat.get(observed, ('hooks', 'state'))['present'] or ('hooks', 'state') in changes):
        compat.validate_native_consent(new_states, str(Path(home) / '.codex/hooks.json'))
        changes = {path: row for path, row in changes.items() if path[:2] != ('hooks', 'state')}
        changes[('hooks', 'state')] = {'path': ['hooks', 'state'],
            'before': compat.get(previous, ('hooks', 'state')),
            'after': compat.get(observed, ('hooks', 'state'))}
    elif old_states.keys() != new_states.keys():
        raise ValueError('Reviewed hook identities changed')
    return api.SCOPE._load_sibling('installation_machine').hook_toggles(
        previous, observed, changes, compat, old_states, new_states)


def first_adoption_review():
    path = api.ROOT / api.FIRST_ADOPTION
    return api.read_json(path)['review'] if path.exists() else None


def rebase_review(review):
    old_prefix = str(Path(review['state_dir']) / 'payload') + '/'
    new_prefix = str(api.ROOT) + '/'
    rows = copy.deepcopy(review['changes'])
    for row in rows:
        path = row['path']
        if path[:2] == ['hooks', 'state'] and len(path) >= 3:
            path[2] = rebase_hook_identity(path[2], old_prefix, new_prefix)
    return dict(review, canonical=api.rebase_reviewed_hook_keys(review['canonical'], review),
                  observed=api.rebase_reviewed_hook_keys(review['observed'], review), changes=rows)


def effective_hook_changes(previous, observed, changes, compat, review):
    retirement_rows = retired_studio_rows()
    if retirement_rows:
        # The retirement state is already bound by the sealed policy and
        # any accepted revocation. Do not feed the plugin row into native
        # user-hook admission or restore it through an earlier review.
        if not compat.equal(compat.get(observed, ('hooks', 'state')), retirement_rows[0]['after']):
            raise ValueError('Desktop review differs from pinned Studio hook consent')
        return {path: row for path, row in changes.items() if path[:2] != ('hooks', 'state')}
    return reviewed_native_hook_changes(previous, observed, changes, compat, review['home'])


def restore_review_settings(review):
    compat = api.module('effective_desktop', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    review = rebase_review(review)
    previous = tomllib.loads(review['canonical'])
    observed = tomllib.loads(review['observed'])
    changes = {tuple(row['path']): row for row in review['changes']}
    api.SCOPE._load_sibling('installation_machine').restored_preferences(compat, previous, observed, changes, THEME_PATHS)
    changes = effective_hook_changes(previous, observed, changes, compat, review)
    return dict(review, changes=list(changes.values()))


def merge_local_review(review, local):
    if review and local and api.read_json(api.ROOT / api.MACHINE_POLICY).get('instruction_update') is True:
        compat = api.module('instruction_prompt_review', api.ROOT / 'codex/scripts/desktop_compatibility.py')
        review = dict(review, changes=[
            row for row in review['changes']
            if not (tuple(row['path']) in api.INSTRUCTION_PROMPTS and compat.equal(row['before'], row['after']))])

    if local and review:
        compat = api.module('merge_desktop_reviews', api.ROOT / 'codex/scripts/desktop_compatibility.py')
        return api.SCOPE._load_sibling('installation_machine').merge_reviews(compat, review, local)
    return review or local or first_adoption_review()


def effective_previous_review():
    review = api.packaged_previous_review()
    if review:
        review = restore_review_settings(review)
    if review and policy_transition():
        preserved = THEME_PATHS | TRANSITION_PRESERVED_PATHS | {('desktop', 'autoArchiveAfterDays')}
        review = dict(review, changes=[row for row in review['changes'] if tuple(row['path']) not in preserved])
    return merge_local_review(review, machine_desktop_review())


def reviewed_plugin_validation_text(text, review):
    """Exclude only exact pinned Desktop plugin tables from automatic policy."""
    if not review:
        return text
    compat = api.module('reviewed_plugin_values', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    parsed = tomllib.loads(text)
    changes = []
    for row in review['changes']:
        path = tuple(row['path'])
        if len(path) != 2 or path[0] != 'plugins' or path[1] not in api.LOCAL_DESKTOP_PLUGINS:
            continue
        if not compat.equal(compat.get(parsed, path), row['after']):
            raise ValueError('Pinned Desktop plugin registration changed')
        changes.append({'path': list(path), 'after': {'present': False}})
    return compat.overlay(text, changes)


def retirement_state_value(proof):
    value = proof['hooks_state']
    return {'present': False} if value is None else {'present': True, 'value': value}


def reviewed_retirement_state(proof, review, compat):
    path = ('hooks', 'state')
    accepted = retirement_state_value(proof)
    installed = compat.get(tomllib.loads(review['installed']), path)
    observed = compat.get(tomllib.loads(review['observed']), path)
    if not compat.equal(installed, accepted):
        raise ValueError('Desktop review does not start from the pinned retirement consent')
    if (not compat.equal(accepted, observed) and observed not in (
            {'present': False}, {'present': True, 'value': {}})
            and not compat.consent_removals(accepted.get('value'), observed.get('value'))):
        raise ValueError('Studio retirement consent cannot add or change existing approvals')
    return dict(proof, hooks_state=observed.get('value'))


def retired_studio_rows():
    path = api.ROOT / api.MACHINE_POLICY
    proof = api.read_json(path).get('braid_retirement') if path.exists() else None
    if proof is None:
        return []
    return [{'path': ['hooks', 'state'], 'after': retirement_state_value(proof)},
            {'path': ['notify'], 'after': {'present': True, 'value': proof['notify']}}]


def normalize_retired_studio(text, rows, compat):
    observed = tomllib.loads(text)
    for row in rows:
        if not compat.equal(compat.get(observed, tuple(row['path'])), row['after']):
            raise ValueError('Pinned Studio hook consent or notifier changed')
    return compat.overlay(text, [{'path': row['path'], 'after': {'present': False}} for row in rows])


def validate_reviewed_consent(original, review, state_path):
    compat = api.module('native_consent_update', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    approved = tomllib.loads(review['observed'])
    observed = tomllib.loads(api.rebase_reviewed_hook_keys(original, review))
    actual = compat.get(observed, state_path)
    if ((not actual['present'] and compat.get(approved, state_path)['present'])
            or actual['present'] and type(actual['value']) is not dict):
        raise ValueError('Native hook consent disappeared after its pinned review')
    preserved = api.preserve_hook_disables(approved, observed)
    if not compat.equal(compat.get(preserved, state_path), actual):
        raise ValueError('Native hook consent changed after its pinned review')
    return compat


def desktop_validation_input(original, review, retirement_rows):
    validation_original = reviewed_plugin_validation_text(original, review)
    if retirement_rows:
        compat = api.module('retired_studio_config', api.ROOT / 'codex/scripts/desktop_compatibility.py')
        validation_original = api.normalize_retired_studio(validation_original, retirement_rows, compat)
    state_path = ('hooks', 'state')
    if review and any(tuple(row['path'][:2]) == state_path for row in review['changes']):
        compat = validate_reviewed_consent(original, review, state_path)
        # The canonical renderer rejects all runtime consent. Pass it a copy
        # without verified state, then restore the reviewed rows below.
        validation_original = compat.overlay(validation_original,
            [{'path': list(state_path), 'after': {'present': False}}])
    return validation_original


def approved_overlays(merged, canonical, review, transition, retirement_rows):
    machine = api.SCOPE._load_sibling('installation_machine')
    if review:
        compat = api.module('update_desktop', api.ROOT / 'codex/scripts/desktop_compatibility.py')
        merged = machine.reviewed_overlay(merged, canonical, review, compat, api.LOCAL_DESKTOP_PLUGINS)
    if transition:
        compat = api.module('transition_preferences', api.ROOT / 'codex/scripts/desktop_compatibility.py')
        merged = machine.transition_overlay(merged, transition, TRANSITION_PRESERVED_PATHS, compat)
    if retirement_rows:
        compat = api.module('retired_studio_config', api.ROOT / 'codex/scripts/desktop_compatibility.py')
        merged = compat.overlay(merged, retirement_rows)
    return merged


def preserve_disabled_hooks(merged, observed):
    disabled = {key: value for key, value in observed.get('hooks', {}).get('state', {}).items()
                if isinstance(value, dict) and value.get('enabled') is False}
    if not disabled:
        return merged
    compat = api.module('disabled_hook_values', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    parsed = tomllib.loads(merged)
    observed_states = observed['hooks']['state']
    if len(disabled) == len(observed_states):
        preserved = api.SCOPE._load_sibling('installation_machine').disable_all(parsed)
        disabled = preserved.get('hooks', {}).get('state', {})
    else:
        preserved = api.preserve_hook_disables(parsed, observed)
    machine = api.SCOPE._load_sibling('installation_machine')
    return machine.overlay_disables(merged, parsed, preserved, disabled, compat)


def update_desktop_text(canonical, original):
    repair = api.module('update_policy', api.ROOT / 'codex/scripts/repair-runtime-config-drift.py')
    review = api.effective_previous_review()
    retirement_rows = retired_studio_rows()
    validation_original = desktop_validation_input(original, review, retirement_rows)
    merged, error = repair._canonical_with_desktop_plugins(canonical, validation_original)
    if merged is None:
        raise ValueError('Unsupported Desktop state: ' + str(error))
    transition = policy_transition()
    merged = approved_overlays(merged, canonical, review, transition, retirement_rows)
    active = {'state_dir': transition['previous']['state_dir']} if transition else review
    observed = tomllib.loads(api.rebase_reviewed_hook_keys(original, active) if active else original)
    return preserve_disabled_hooks(merged, observed)


def initial_revocations(canonical):
    context = api.SCOPE.context()
    before = context['before']['config.toml']
    if before['kind'] != 'file':
        return []
    state = Path(context['state_dir'])
    backup = api.SCOPE.read_regular(state / 'backups/config.toml')
    if hashlib.sha256(backup).hexdigest() != before['sha256']:
        raise ValueError('Initial configuration backup changed')
    prepared = api.update_desktop_text(canonical, backup.decode())
    expected_states = tomllib.loads(prepared).get('hooks', {}).get('state', {})
    canonical_states = tomllib.loads(canonical).get('hooks', {}).get('state', {})
    return [('hooks', 'state', key, 'enabled') for key, value in expected_states.items()
             if value.get('enabled') is False and canonical_states[key].get('enabled') is not False]


def normalized_initial_update(original, canonical):
    paths = initial_revocations(canonical)
    if not paths:
        return original, None
    compat = api.module('initial_hook_preferences', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    return api.SCOPE._load_sibling('installation_machine').initial_changes(original, canonical, paths, compat)


def normalized_desktop_update(original, canonical):
    review = api.effective_previous_review()
    if not review:
        return normalized_initial_update(original, canonical)
    compat = api.module('normalize_desktop', api.ROOT / 'codex/scripts/desktop_compatibility.py')
    machine = api.SCOPE._load_sibling('installation_machine')
    changes = [*review['changes'], *retired_studio_rows()]
    transition = policy_transition()
    if transition:
        # Repair must preserve the same pinned revocations as installation.
        # Derive them from the transition, never from mutable runtime flags.
        selected = tomllib.loads(api.update_desktop_text(canonical, transition['observed_config']))
        changes = machine.transition_changes(changes, selected, compat, TRANSITION_PRESERVED_PATHS)
    return machine.normalize_changes(original, canonical, changes, compat)


def case_variant_of_trusted_project(path, existing, projects):
    return (path != existing and str(path).casefold() == str(existing).casefold()
            and projects.get(str(existing)) == {'trust_level': 'trusted'}
            and api.SCOPE.physical(path).samefile(api.SCOPE.physical(existing)))


def newly_admitted_projects(review, previous_projects):
    additions = review['additional_projects']
    if not review.get('studio', {}).get('reconcile_shared_defaults'):
        return additions
    return [name for name in additions if not any(
        case_variant_of_trusted_project(Path(name), Path(existing), previous_projects)
        for existing in previous_projects)]


def studio_shared_defaults(root):
    packaged = root / api.PACKAGED_PUBLIC_CONFIG
    return tomllib.loads(api.SCOPE.read_regular(packaged if packaged.is_file() else root / api.PUBLIC_CONFIG).decode())


def reconcile_studio_shared(expected, observed, defaults, compat):
    reviewer = observed.get('review_model')
    if (not isinstance(defaults.get('review_model'), str)
            or reviewer not in (expected.get('review_model'), defaults['review_model'], observed.get('model'))
            or not isinstance(reviewer, str)):
        raise ValueError('Studio review model differs from the predecessor, signed policy and current model')
    fallback = ('project_doc_fallback_filenames',)
    actual = compat.get(observed, fallback)
    if not any(compat.equal(actual, compat.get(config, fallback)) for config in (expected, defaults)):
        raise ValueError('Studio project fallback differs from the predecessor and signed policy')
    for path in api.STUDIO_SHARED_PATHS:
        compat.put(observed, path, compat.get(expected, path))
