"""Validate a packaged deployment context; this is scope, never task authority."""
import functools
import hashlib
import importlib.util
import json
import os
import pwd
import stat
import subprocess
import sys
import tomllib
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MARKER = ROOT / 'codex/.deployment.json'
PROVIDER_KEYS = ('GITHUB_TOKEN', 'GH_TOKEN', 'GH_ENTERPRISE_TOKEN',
                 'GITHUB_ENTERPRISE_TOKEN', 'OPENAI_API_KEY', 'OP_SERVICE_ACCOUNT_TOKEN')
_CHECKED_MARKER = None
_MACOS_TEMP_PARENT = Path('/private/var/folders')
# Native app metadata is not consumed by migrated handlers. It adds no resource
# root, provider input or execution authority; rehearsals retain path isolation.
_NATIVE_APP_METADATA = frozenset({
    'CODEX_APP_TOOLS_PIPE_PATH', 'CODEX_TECTONIC_PATH',
    'CODEX_APP_RUNTIME_CLI_PATH', 'CODEX_MCP_NODE_PATH',
})
_ENVIRONMENT_PATHS = ('GH_CONFIG_DIR', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME',
                      'TMPDIR', 'CODEX_CONFIG_SOURCE_ROOT', 'CODEX_SOURCE_SCHEMA_PATH',
                      'CODEX_PROJECT_CONFIG_SEARCH_ROOTS')
_DIAGNOSTIC_FIELDS = {
    'deployment': frozenset({'context', 'policy_roots', 'final_context'}),
    'environment': frozenset(_ENVIRONMENT_PATHS) | _NATIVE_APP_METADATA | {
        'configuration', 'CODEX_HOME', 'CODEX_HOOK_USAGE_ROOT', 'CODEX_COMPACT_HOOK_LOG',
        'CODEX_SUBAGENT_HOOK_LOG', 'CODEX_HOOK_BYPASS_LOG', 'CODEX_RUNTIME_CARD_PATH',
        'other_CODEX_path', 'other_DOTS_path',
    },
    'event': frozenset({'cwd', 'transcript_path', 'tool_input.cwd',
                        'tool_input.workdir', 'runtime_card.path'}),
    'outputs': frozenset({'.codex/state', '.codex/usage-data', '.codex/.tmp'}),
}
_ADMISSION_ERRORS = (IndexError, OSError, TypeError, ValueError, RuntimeError)
_SAFE_DIAGNOSTICS = frozenset(
    f'stage={stage}; field={field}; error={kind.__name__}'
    for stage, fields in _DIAGNOSTIC_FIELDS.items() for field in fields
    for kind in _ADMISSION_ERRORS
)


def package_source_path(name):
    """Keep runtime files and fixtures used by installed helpers."""
    return not name.startswith('tests/') and (
        not name.startswith('codex/scripts/tests/')
        or name.startswith('codex/scripts/tests/fixtures/')
        or name == 'codex/scripts/tests/runtime_config_fixture.py'
    )


def _checked(stage, field, operation, *args, **kwargs):
    """Annotate a rejection with fixed labels, without changing its semantics."""
    try:
        return operation(*args, **kwargs)
    except _ADMISSION_ERRORS as error:
        try:
            if getattr(error, '_dots_admission_diagnostic', None) not in _SAFE_DIAGNOSTICS:
                kind = next(kind for kind in _ADMISSION_ERRORS if isinstance(error, kind))
                diagnostic = f'stage={stage}; field={field}; error={kind.__name__}'
                if diagnostic in _SAFE_DIAGNOSTICS:
                    error._dots_admission_diagnostic = diagnostic
        except (AttributeError, TypeError):
            # Diagnostic metadata must never replace the original rejection.
            pass
        raise


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate deployment field')
        result[key] = value
    return result


def validate_marker_shape(data):
    if (not isinstance(data, dict) or set(data) != {'schema_version', 'mode', 'home',
            'state_dir', 'files', 'package_digest', 'retained', 'before', 'session_evidence_root'}
            or type(data['schema_version']) is not int
            or data['schema_version'] != 2 or not isinstance(data['files'], list)):
        raise ValueError('Invalid deployment context')


def physical(path):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('Deployment paths must be absolute without traversal')
    for parent in (path, *path.parents):
        if parent.is_symlink():
            raise ValueError('Deployment control paths cannot contain symlinks')
    return path


def read_regular(path, limit=None):
    path = physical(path)
    if limit is None:
        # Only content-addressed adapter payloads receive the larger default.
        packaged_braid = (path.name == 'braid' and path.parent.name.startswith('braid-')
                          and len(path.parent.name) == 70
                          and all(char in '0123456789abcdef' for char in path.parent.name[6:])
                          and path.parent.parent.name == 'hooks')
        limit = (64 if packaged_braid else 16) * 1024 * 1024
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                or before.st_uid != os.getuid() or before.st_mode & 0o022
                or before.st_size > limit):
            raise ValueError('Deployment input must be an owned unshared regular file')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            data = stream.read(limit + 1)
        after = os.fstat(fd)
        if (len(data) > limit or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
            raise ValueError('Deployment input changed while reading')
        return data
    finally:
        os.close(fd)


def fingerprint(root):
    result = []
    for path in sorted(root.rglob('*')):
        if path == root / 'codex/.deployment.json':
            continue
        physical(path)
        if path.is_dir():
            continue
        data = read_regular(path)
        result.append({'path': path.relative_to(root).as_posix(),
                       'sha256': hashlib.sha256(data).hexdigest(),
                       'mode': stat.S_IMODE(path.stat().st_mode)})
    return result


def directory_modes(root):
    result = []
    for path in sorted(root.rglob('*')):
        physical(path)
        if path.is_dir():
            info = path.stat()
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ValueError('Managed directories must be owned and unshared')
            result.append({'path': str(path.relative_to(root)), 'mode': stat.S_IMODE(info.st_mode)})
    return result


def identity(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def target_home(value, mode):
    home = physical(Path(value))
    account = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    temporary = Path('/tmp').resolve()
    if not home.is_dir() or home.stat().st_uid != os.getuid():
        raise ValueError('An existing owned target home is required')
    if mode == 'rehearsal':
        if home == temporary or not home.is_relative_to(temporary) or home.is_relative_to(account):
            raise ValueError('Rehearsal cannot target an account home')
    elif mode == 'machine':
        if home != account:
            raise ValueError('Machine deployment must name the current OS account home')
    else:
        raise ValueError('Unknown deployment mode')
    return home


@functools.lru_cache(maxsize=3)
def _load_sibling(name):
    # The dispatcher passes hooks/../scripts. Keep sibling resolution tied to
    # the physical scope file used to bind the installed package.
    source = Path(os.path.abspath(__file__))
    if Path(__file__).resolve() != source:
        raise ValueError('Deployment scope source traverses a symlink')
    path = source.with_name(f'{name}.py')
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    exec(compile(read_regular(path), str(path), 'exec'), module.__dict__)
    return module


def usage_directory_parents(home, backup):
    return _load_sibling('deployment_usage').directory_parents(home, backup, physical)


def usage_directory_pair(home, proof):
    return _load_sibling('deployment_usage').directory_pair(home, proof, physical)


def usage_target_parents(home, link):
    return _load_sibling('deployment_usage').target_parents(home, link, physical)


def exchange_usage_directory(home, proof):
    return _load_sibling('deployment_usage').exchange_directory(home, proof, physical)


_ROLLBACK_ADMISSION = None


def validate_file_evidence(record):
    digest = record.get('sha256')
    if (not isinstance(digest, str) or len(digest) != 64
            or any(char not in '0123456789abcdef' for char in digest)
            or type(record.get('size')) is not int or record['size'] < 0):
        raise ValueError('Invalid managed-file evidence')


def managed_leaf_fields(record):
    metadata = ('mode', 'inode', 'device', 'mtime_ns')
    if any(type(record.get(key)) is not int or record[key] < 0 for key in metadata) or record['mode'] > 0o7777:
        raise ValueError('Invalid managed-target metadata')
    if record['kind'] == 'file':
        validate_file_evidence(record)
        return {*metadata, 'sha256', 'size'}
    if not isinstance(record.get('link'), str) or not record['link'] or '\0' in record['link']:
        raise ValueError('Invalid managed-link evidence')
    return {*metadata, 'link'}


def managed_directory_fields(record):
    if (not isinstance(record.get('files'), list) or not isinstance(record.get('directories'), list)
            or type(record.get('mode')) is not int or not 0 <= record['mode'] <= 0o7777):
        raise ValueError('Invalid managed directory inventory')
    return {'files', 'directories', 'mode'}


def validate_managed_record(name, record):
    if (Path(name).name != name or name in {'.', '..'} or not isinstance(record, dict)
            or record.get('kind') not in {'absent', 'file', 'symlink', 'directory'}):
        raise ValueError('Invalid managed-target record')
    fields = {'kind'}
    if record['kind'] in {'file', 'symlink'}:
        fields.update(managed_leaf_fields(record))
    if record['kind'] == 'directory' and name in {'hooks', 'scripts', 'instructions', 'schemas', 'model-catalogs', 'rules'}:
        fields.update(managed_directory_fields(record))
    if set(record) != fields:
        raise ValueError('Unexpected managed-target fields')


def validate_retained_inventory(retained):
    if not isinstance(retained, dict) or set(retained) != {'automations', 'usage-data', 'browser', 'pets'}:
        raise ValueError('Incomplete retained-state boundary')
    for record in retained.values():
        if record in ({'type': 'absent'}, {'type': 'directory'}, {'type': 'conflict'}):
            continue
        if (not isinstance(record, dict) or set(record) != {'type', 'target'} or record['type'] != 'symlink'
                or not isinstance(record['target'], str) or not record['target'] or '\0' in record['target']):
            raise ValueError('Invalid retained-state record')


def validate_inventory(data, projection):
    names = {row['name'] for row in projection['codex_projection']}
    if not isinstance(data['before'], dict) or set(data['before']) != names:
        raise ValueError('Incomplete managed-target inventory')
    for name, record in data['before'].items():
        validate_managed_record(name, record)
    validate_retained_inventory(data['retained'])


def context(*, retained_usage_repair=None):
    global _CHECKED_MARKER, ROOT, MARKER
    code_root = Path(__file__).resolve().parents[1]
    reference = code_root / '.dots-package.json'
    copied = code_root == Path(os.environ.get('HOME', '')) / '.codex'
    if copied:
        data = json.loads(read_regular(reference), object_pairs_hook=unique)
        if (not isinstance(data, dict) or set(data) != {'schema_version', 'state_dir'}
                or type(data['schema_version']) is not int or data['schema_version'] != 1):
            raise ValueError('Invalid runtime package reference')
        state = physical(Path(data['state_dir']))
        home = physical(Path(os.environ['HOME']))
        if state == home or not state.is_relative_to(home) or state.is_relative_to(home / '.codex'):
            raise ValueError('Runtime package reference leaves its private state boundary')
        ROOT = state / 'payload'
        MARKER = ROOT / 'codex/.deployment.json'
        if read_regular(reference) != read_regular(ROOT / 'codex/.runtime-source.json'):
            raise ValueError('Runtime reference differs from its package')
    marker_bytes = read_regular(MARKER, 2 * 1024 * 1024)
    data = json.loads(marker_bytes, object_pairs_hook=unique)
    validate_marker_shape(data)
    if any(os.environ.get(name) for name in ('DOTS_TEST_HOME', 'DOTS_FIXTURE_ROOT', 'DOTS_PROJECTION_FIXTURE')):
        raise ValueError('Deployment context cannot reuse fixture admission flags')
    home = target_home(data['home'], data['mode'])
    state = physical(Path(data['state_dir']))
    if (os.environ.get('HOME') != str(home) or not state.is_relative_to(home)
            or state == home or state.is_relative_to(home / '.codex')
            or ROOT != state / 'payload'):
        raise ValueError('Deployment source, state and HOME disagree')
    physical(home / '.codex')
    validate_inventory(data, json.loads(read_regular(ROOT / 'codex/projection-map.json')))
    marker_digest = hashlib.sha256(marker_bytes).hexdigest()
    if marker_digest != _CHECKED_MARKER:
        files = fingerprint(ROOT)
        if (files != data['files'] or identity(files) != data['package_digest']
                or any(row['mode'] & 0o222 for row in files)):
            raise ValueError('Deployment package changed or is not sealed read-only')
        # Private packages are sealed before use. Check code once per process;
        # HOME, retention and resource/environment checks remain per call.
        if copied:
            for name in ('hooks', 'scripts', 'instructions', 'schemas', 'model-catalogs', 'rules'):
                if (fingerprint(code_root / name) != fingerprint(ROOT / 'codex' / name)
                        or directory_modes(code_root / name) != directory_modes(ROOT / 'codex' / name)
                        or stat.S_IMODE((code_root / name).stat().st_mode) != stat.S_IMODE((ROOT / 'codex' / name).stat().st_mode)):
                    raise ValueError('Installed runtime resources differ from their package')
        _CHECKED_MARKER = marker_digest
    for name, expected in data['retained'].items():
        path = home / '.codex' / name
        actual = {'type': 'symlink', 'target': os.readlink(path)} if path.is_symlink() else {
            'type': 'directory' if path.is_dir() else 'absent' if not path.exists() else 'conflict'}
        if actual != expected:
            if name == 'usage-data' and retained_usage_repair is not None:
                proof = retained_usage_repair
                if (proof['previous_state'] == str(state)
                        and proof['previous_package_digest'] == data['package_digest']
                        and expected == {'type': 'symlink', 'target': proof['old_link']['link']}
                        and data['before']['usage-data'] == proof['old_link']
                        and usage_directory_pair(home, proof) == 'migrated'):
                    continue
            transition_path = ROOT / 'codex/.policy-transition.json'
            if name == 'usage-data' and expected == {'type': 'directory'} and transition_path.exists():
                transition = json.loads(read_regular(transition_path), object_pairs_hook=unique)
                proof = transition.get('usage_directory_repair')
                result = json.loads(read_regular(state / 'result.json'), object_pairs_hook=unique)
                if _ROLLBACK_ADMISSION is not None:
                    result = _ROLLBACK_ADMISSION(data, proof, result)
                if (proof is not None and result.get('status') in {'restoring', 'rolled_back'}
                        and usage_directory_pair(home, proof) == 'original'):
                    continue
            raise ValueError('Retained-state ownership changed')
    session_root = data['session_evidence_root']
    if (not isinstance(session_root, str) or not Path(session_root).is_absolute()
            or '..' in Path(session_root).parts or Path(session_root).name != 'sessions'):
        raise ValueError('Invalid bound session-evidence root')
    require_path(Path(session_root), data=data)
    return data


@functools.lru_cache(maxsize=16)
def _read_policy(package_digest):
    # The digest has already passed context validation. Dynamic aliases remain
    # checked per path; immutable policy need not be reparsed for every leaf.
    return tomllib.loads(read_regular(ROOT / 'codex/config.toml').decode())


@functools.lru_cache(maxsize=1)
def _macos_temp_path():
    try:
        result = subprocess.run(['/usr/bin/getconf', 'DARWIN_USER_TEMP_DIR'],
                                capture_output=True, text=True, check=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError('OS user temporary directory unavailable') from error
    path = Path(result.stdout.strip())
    if not path.is_absolute() or '..' in path.parts or path.name != 'T':
        raise ValueError('Invalid OS user temporary directory')
    return path


def native_temp_roots(data, policy):
    selected = policy.get('default_permissions')
    settings = policy.get('permissions', {}).get(selected, {})
    if data['mode'] != 'machine' or sys.platform != 'darwin' or settings.get('extends') != ':workspace':
        return []
    return _load_sibling('deployment_resources').native_temp_directory(_macos_temp_path(), physical, _MACOS_TEMP_PARENT)


def trusted_project_roots(policy):
    yield from _load_sibling('deployment_resources').trusted_roots(policy)


def _read_sealed_machine_policy(digest):
    raw = read_regular(ROOT / 'codex/.machine-policy.json', 2 * 1024 * 1024)
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError('Deployment machine policy changed')
    return json.loads(raw, object_pairs_hook=unique)


@functools.lru_cache(maxsize=16)
def _sealed_machine_policy(digest):
    return _read_sealed_machine_policy(digest)


@functools.lru_cache(maxsize=16)
def _native_only_projects(digest):
    policy = _sealed_machine_policy(digest)
    roots = validate_native_only_projects(policy.get('native_only_projects', []))
    exceptions = policy.get('native_only_project_exceptions', {})
    return roots, _load_sibling('deployment_resources').checked_exceptions(roots, exceptions)


def validate_native_only_projects(projects):
    return _load_sibling('deployment_resources').validate_native_roots(projects)


def native_only_roots(data, *, requested=None, resolved=None):
    # Bind the exclusion to the same sealed inventory that admitted the policy.
    digest = next((row['sha256'] for row in data.get('files', ())
                   if row['path'] == 'codex/.machine-policy.json'), None)
    if digest is None:
        return ()
    roots, exceptions = _native_only_projects(digest)
    return native_only_exclusions(roots, exceptions, requested=requested, resolved=resolved)


def native_only_exclusions(roots, exceptions, *, requested=None, resolved=None):
    return _load_sibling('deployment_resources').native_exclusions(roots, exceptions, requested, resolved)


def native_only_path(path, resolved, data):
    roots = native_only_roots(data, requested=path, resolved=resolved)
    return path_under_native_only_root(path, resolved, roots)


def path_under_native_only_root(path, resolved, roots):
    return _load_sibling('deployment_resources').under_native_root(path, resolved, roots)


def helper_project_roots(policy, data):
    return (root for root in trusted_project_roots(policy)
            if not native_only_path(root, root.resolve(), data))


def resource_roots(data):
    policy = _read_policy(data['package_digest'])
    return _load_sibling('deployment_resources').resource_roots(
        data, ROOT, policy, lambda: native_temp_roots(data, policy), lambda: helper_project_roots(policy, data))


def _within(path, root):
    # POSIX component containment, without Python 3.12 constructing each parent.
    # Callers still resolve aliases separately and reject traversal explicitly.
    return path.parts[:len(root.parts)] == root.parts


def _event_directory_identity(directory):
    info = physical(directory).lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError('Managed worktree directory changed during admission')
    return info.st_dev, info.st_ino, info.st_uid, stat.S_IMODE(info.st_mode)


def create_readiness_project(data):
    digest = next((row['sha256'] for row in data.get('files', ())
                   if row['path'] == 'codex/.machine-policy.json'), None)
    if digest is None:
        return {}
    return _sealed_machine_policy(digest).get('create_readiness_project', {})


def create_readiness_repository(worktree):
    data = context()
    grant = create_readiness_project(data)
    if not grant or not Path(worktree).is_relative_to(Path(data['home']) / '.codex/worktrees'):
        return None
    require_repository_path(worktree, worktree, data=data, create_readiness=True)
    gitdir = Path(read_regular(Path(worktree) / '.git').decode().strip()[8:])
    return grant['repository'] if str(gitdir.parent.parent.parent) == grant['path'] else None


def body_repair_project(data):
    digest = next((row['sha256'] for row in data.get('files', ())
                   if row['path'] == 'codex/.machine-policy.json'), None)
    if digest is None:
        return {}
    return _read_sealed_machine_policy(digest).get('body_repair_project', {})


def body_repair_binding(worktree):
    data = context()
    grant = body_repair_project(data)
    root = Path(worktree)
    if not grant or not root.is_relative_to(Path(data['home']) / '.codex/worktrees'):
        return None
    require_repository_path(root, root, data=data, body_repair=True)
    gitdir = Path(read_regular(root / '.git').decode().splitlines()[0][8:])
    return grant['repository'] if str(gitdir.parent.parent.parent) == grant['path'] else None


def hosted_readiness_project(data):
    digest = next((row['sha256'] for row in data.get('files', ())
                   if row['path'] == 'codex/.machine-policy.json'), None)
    return _read_sealed_machine_policy(digest).get('hosted_readiness_project', {}) if digest else {}


def hosted_readiness_binding(worktree):
    data = context()
    grant = hosted_readiness_project(data)
    root = Path(worktree)
    if not grant or not root.is_relative_to(Path(data['home']) / '.codex/worktrees'):
        return None
    require_repository_path(root, root, data=data, hosted_readiness=True)
    gitdir = Path(read_regular(root / '.git').decode().splitlines()[0][8:])
    return grant['repository'] if str(gitdir.parent.parent.parent) == grant['path'] else None


def _managed_source_grant(data, create_readiness, body_repair, hosted_readiness):
    if body_repair:
        return body_repair_project(data)
    if create_readiness:
        return create_readiness_project(data)
    if hosted_readiness:
        return hosted_readiness_project(data)
    return {}


def _require_managed_source(repository, is_root, data, grant):
    home = Path(data['home'])
    policy = _read_policy(data['package_digest'])
    trusted = [root for root in helper_project_roots(policy, data)
               if root != home and not _within(root, home / '.codex')]
    resolved = repository.resolve()
    selected_grant = grant()
    matches = _load_sibling('deployment_events').source_is_trusted
    exact_grant = (is_root and repository == resolved and str(repository) == selected_grant.get('path')
                   and matches(repository, resolved, (root for root in trusted_project_roots(policy) if root != home)))
    if not exact_grant and (native_only_path(repository, resolved, data) or not matches(repository, resolved, trusted)):
        raise ValueError('Managed worktree source is not a trusted project')


def _require_managed_event_directory(value, *, data, create_readiness=False, body_repair=False,
                                     hosted_readiness=False):
    """Admit a managed Git worktree only as an event working directory."""
    events = _load_sibling('deployment_events')
    grant = functools.partial(_managed_source_grant, data, create_readiness, body_repair, hosted_readiness)
    return events.admit_managed_event(
        value, data, events.WorktreeFilesystem(physical, read_regular, _event_directory_identity),
        lambda path: require_path(path, data=data),
        lambda path, resolved: native_only_path(path, resolved, data),
        functools.partial(_require_managed_source, data=data, grant=grant))


def hook_event_directory(data):
    digest = next((row['sha256'] for row in data.get('files', ())
                   if row['path'] == 'codex/.machine-policy.json'), None)
    return _sealed_machine_policy(digest).get('hook_event_directory') if digest else None


def require_workspace_event_path(path, data):
    home = Path(data['home'])
    protected = (home / '.codex', home / '.config', home / '.ssh', home / '.aws',
                 home / 'Library', Path(data['state_dir']), Path(data['session_evidence_root']))
    if any(_within(path, root.resolve()) for root in protected):
        raise ValueError('Private runtime storage is not a project directory')


def trusted_project_event_stat(path):
    info = physical(path).stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError('Unsafe runtime project directory')
    return info


def require_event_directory(value, *, data, hook_cwd=False):
    """Recognise Desktop trust for event directories without granting output access."""
    try:
        return _require_managed_event_directory(value, data=data)
    except ValueError:
        if data['mode'] != 'machine':
            raise
    home = Path(data['home'])
    requested = Path(value).absolute()
    path = physical(requested)
    native_only = native_only_path(requested, path, data)
    if native_only and not (hook_cwd and str(requested) == str(path) == hook_event_directory(data)):
        raise ValueError('Native-only project is not a helper event directory')
    require_workspace_event_path(path, data)
    return _load_sibling('deployment_events').verify_runtime_project(
        path, home, native_only, read_regular, physical, trusted_project_event_stat)


def _require_repository_event(root, data, create_readiness, body_repair, hosted_readiness):
    if create_readiness or body_repair or hosted_readiness:
        return _require_managed_event_directory(root, data=data, create_readiness=create_readiness,
                                                body_repair=body_repair, hosted_readiness=hosted_readiness)
    return require_event_directory(root, data=data)


def require_repository_path(repository, value, *, output=False, data=None, create_readiness=False, body_repair=False,
                            hosted_readiness=False):
    """Admit readiness resources in one verified managed checkout, never a root."""
    data = context() if data is None else data
    root, path = Path(repository).absolute(), Path(value).absolute()
    if output and body_repair:
        raise ValueError('Body repair does not admit repository outputs')
    if output and _within(root, Path(data['home']) / '.codex/worktrees'):
        if path.parent != root / '.tmp' or path.suffix != '.json':
            raise ValueError('Managed readiness receipts require an existing .tmp JSON destination')
    base = Path(data['home']) / '.codex/worktrees'
    if _within(root, base):
        if not _within(root, base) or len(root.relative_to(base).parts) != 2:
            raise ValueError('Readiness requires an exact managed repository root') from None
        _require_repository_event(root, data, create_readiness, body_repair, hosted_readiness)
        if path.is_symlink():
            raise ValueError('Readiness resource cannot be a symlink')
        if output and os.path.lexists(path):
            leaf = path.lstat()
            if (not stat.S_ISREG(leaf.st_mode) or leaf.st_nlink != 1
                    or leaf.st_uid != os.getuid() or stat.S_IMODE(leaf.st_mode) & 0o022):
                raise ValueError('Readiness receipt destination is unsafe')
        if '..' in path.parts or not _within(path, root):
            raise ValueError('Readiness resource leaves its repository')
        retained = [Path(data['session_evidence_root']), ROOT, Path(data['state_dir'])]
        retained.extend(Path(data['home']) / '.codex' / name for name in (
            'sessions', 'archived_sessions', 'auth.json', '.env', 'plugins', 'browser',
            'pets', 'automations', 'state.db', 'sqlite', 'session_index.json'))
        if any(_within(path.resolve(), item.resolve()) for item in retained):
            raise ValueError('Readiness cannot use retained or installed resources')
        if path != root and path.relative_to(root).parts[0] == '.git':
            raise ValueError('Readiness resources cannot use Git administration')
        parent = path if path.exists() else path.parent
        physical(parent)
        if not parent.exists() or not _within(parent.resolve(), root):
            raise ValueError('Readiness resource parent is unavailable')
        if path.exists() and path.is_file() and path.stat().st_nlink != 1:
            raise ValueError('Readiness resource shares an inode')
        _require_repository_event(root, data, create_readiness, body_repair, hosted_readiness)
        if native_only_path(path, path.resolve(), data):
            raise ValueError('Readiness resource leaves the deployment policy scope: native-only project')
        return path
    return require_path(path, output=output, data=data)


def repository_read(repository, value, *, create_readiness=False, body_repair=False,
                            hosted_readiness=False):
    path = require_repository_path(repository, value, create_readiness=create_readiness,
                                   body_repair=body_repair, hosted_readiness=hosted_readiness)
    raw = read_regular(path)
    require_repository_path(repository, value, create_readiness=create_readiness,
                                   body_repair=body_repair, hosted_readiness=hosted_readiness)
    return raw


def repository_identity(repository, *, create_readiness=False, body_repair=False,
                            hosted_readiness=False):
    data = context()
    root = Path(repository).absolute()
    if not _within(root, Path(data['home']) / '.codex/worktrees'):
        return None
    require_repository_path(root, root, data=data, create_readiness=create_readiness,
                                   body_repair=body_repair, hosted_readiness=hosted_readiness)
    marker = read_regular(root / '.git')
    gitdir = Path(marker.decode().splitlines()[0][8:])
    paths = dict.fromkeys((root, *root.parents, gitdir, *gitdir.parents))
    result = (tuple((str(path), _event_directory_identity(path)) for path in paths),
              marker, read_regular(gitdir / 'commondir'), read_regular(gitdir / 'gitdir'))
    require_repository_path(root, root, data=data, create_readiness=create_readiness,
                                   body_repair=body_repair, hosted_readiness=hosted_readiness)
    return result


def require_repository_identity(repository, expected, *, create_readiness=False, body_repair=False,
                            hosted_readiness=False):
    if repository_identity(repository, create_readiness=create_readiness,
                                   body_repair=body_repair, hosted_readiness=hosted_readiness) != expected:
        raise ValueError('Readiness repository identity changed')


def repository_receipt(repository, fallback, *, create_readiness=False, hosted_readiness=False):
    data = context()
    root = Path(repository).absolute()
    if _within(root, Path(data['home']) / '.codex/worktrees'):
        require_repository_path(root, root, data=data, create_readiness=create_readiness,
                                hosted_readiness=hosted_readiness)
        receipt = root / '.tmp/pr-readiness.v1.json'
        ignored = subprocess.run(['git', '-C', str(root), 'check-ignore', '--quiet',
                                  str(receipt)], check=False, capture_output=True)
        if ignored.returncode != 0:
            raise ValueError('Managed receipt destination requires a Git ignore rule or local info/exclude entry')
        receipt.parent.mkdir(mode=0o700, exist_ok=True)
        require_repository_path(root, receipt, output=True, data=data, create_readiness=create_readiness,
                                hosted_readiness=hosted_readiness)
        return receipt
    return fallback


def write_repository_receipt(repository, value, raw, expected_identity=None, *, create_readiness=False, hosted_readiness=False):
    data = context()
    path = require_repository_path(repository, value, output=True, data=data, create_readiness=create_readiness,
                                hosted_readiness=hosted_readiness)
    root = Path(repository).absolute()
    if not _within(root, Path(data['home']) / '.codex/worktrees'):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return
    def recheck():
        require_repository_path(root, path, output=True, data=data, create_readiness=create_readiness,
                                hosted_readiness=hosted_readiness)
        if expected_identity is not None:
            require_repository_identity(root, expected_identity, create_readiness=create_readiness,
                                        hosted_readiness=hosted_readiness)

    _write_contained_receipt(path, raw, recheck)


def _write_contained_receipt(path, raw, recheck):
    parent_identity = _event_directory_identity(path.parent)
    if parent_identity[2] != os.getuid() or parent_identity[3] & 0o022:
        raise ValueError('Readiness receipt parent is unsafe')
    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temporary = '.readiness-' + secrets.token_hex(16)
    try:
        info = os.fstat(descriptor)
        if (info.st_dev, info.st_ino) != parent_identity[:2]:
            raise ValueError('Readiness receipt parent changed')
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=descriptor)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        recheck()
        if _event_directory_identity(path.parent) != parent_identity:
            raise ValueError('Readiness receipt parent changed before publication')
        os.replace(temporary, path.name, src_dir_fd=descriptor, dst_dir_fd=descriptor)
    finally:
        try:
            os.unlink(temporary, dir_fd=descriptor)
        except FileNotFoundError:
            pass
        os.close(descriptor)


def _resource_path(value, data, root_resolver):
    home, path = Path(data['home']), Path(value).absolute()
    if data['mode'] == 'rehearsal' and not _within(path.resolve(), home):
        raise ValueError('Rehearsal resource leaves its owned home')
    # Bulk admission validates these immutable policy roots once up front.
    roots = resource_roots(data) if root_resolver is None else []
    resolved = path.resolve()
    if native_only_path(path, resolved, data):
        raise ValueError('Resource leaves the deployment policy scope: native-only project')
    return path, resolved, home, roots


def _resource_output_roots(resources, path, resolved, home, data, resolve_root):
    resources.require_output_boundary(path, resolved, data, ROOT, resolve_root)
    policy = _read_policy(data['package_digest'])
    return resources.output_roots(path, resolved, home, lambda: native_temp_roots(data, policy),
                                  lambda: helper_project_roots(policy, data), resolve_root)


def require_path(value, *, output=False, data=None, _root_resolver=None, _resolved_outputs=None):
    data = context() if data is None else data
    path, resolved, home, roots = _resource_path(value, data, _root_resolver)
    resolve_root = Path.resolve if _root_resolver is None else _root_resolver
    resources = _load_sibling('deployment_resources')
    if output:
        roots = _resource_output_roots(resources, path, resolved, home, data, resolve_root)
    elif resources.exact_read_path(path, home):
        return path
    resources.require_contained_resource(path, resolved, roots, resolve_root)
    if output and _resolved_outputs is not None:
        _resolved_outputs.setdefault(path, resolved)
    return path


def protected_aikido_binary():
    """Resolve the versioned provider from the sealed protected inventory."""
    validator = Path(__file__).with_name('validate-hook-toolchain.py')
    spec = importlib.util.spec_from_file_location('aikido_toolchain_validator', validator)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.runtime_aikido()


def require_provider_input(value, role, data=None, _aikido_resolver=None):
    """Admit named provider inputs without adding read/write resource roots."""
    data = context() if data is None else data
    home = Path(data['home'])
    path = Path(value)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('Provider inputs need absolute paths without traversal')
    if role == 'aikido-binary':
        root = home / '.codex/utilities/aikido-mcp'
        local_binary = root / 'bin/aikido-mcp'
        if data['mode'] == 'machine':
            if path != local_binary:
                raise ValueError('Aikido binary overrides are not admitted in machine mode')
            resolver = protected_aikido_binary if _aikido_resolver is None else _aikido_resolver
            return resolver()
        if path == local_binary:
            physical(root)
            if not path.resolve().is_relative_to(root):
                raise ValueError('Aikido binary leaves its local installation')
            return path
    elif role == 'aikido-reference':
        if path == home / '.codex/aikido-mcp.env':
            return physical(path)
    elif role == 'onepassword':
        if data['mode'] == 'machine':
            # Match the launcher's existing trusted install locations, including
            # their resolved Homebrew binary. Never admit host providers in a
            # rehearsal; this check is input scope, not execution authority.
            for root in (Path('/opt/homebrew/bin'), Path('/usr/local/bin')):
                for name in ('op', 'op-beta'):
                    trusted = root / name
                    if path in (trusted, trusted.resolve()):
                        return path
    else:
        raise ValueError('Unknown provider-input role')
    return require_path(path, data=data)


def require_environment(data=None):
    data = context() if data is None else data
    if data['mode'] == 'rehearsal':
        if any(os.environ.get(name) for name in PROVIDER_KEYS):
            raise ValueError('Provider credentials are not admitted in rehearsals')
        for name in ('CODEX_HOOK_OTEL', 'CODEX_HOOK_TELEMETRY', 'CODEX_HOOK_OTEL_ENABLED',
                     'CODEX_HOOK_OTEL_ENDPOINT', 'OTEL_EXPORTER_OTLP_ENDPOINT',
                     'OTEL_EXPORTER_OTLP_LOGS_ENDPOINT'):
            if os.environ.get(name):
                raise ValueError('Telemetry is not admitted in rehearsals')
        # Inspect authentication-store paths without reading credential contents.
        # Follow an in-home alias only after checking every nested leaf.
        home = Path(data['home'])
        store = Path(os.environ.get('GH_CONFIG_DIR') or str(
            Path(os.environ.get('XDG_CONFIG_HOME') or home / '.config') / 'gh')).expanduser()
        pending, seen = [store], set()
        while pending:
            path = pending.pop()
            if (not path.is_absolute() or '..' in path.parts
                    or not path.resolve().is_relative_to(home)):
                raise ValueError('Rehearsal authentication store leaves its owned home')
            resolved = path.resolve()
            if resolved.is_dir() and resolved not in seen:
                seen.add(resolved)
                pending.extend(resolved.iterdir())
    for name in _ENVIRONMENT_PATHS:
        for value in os.environ.get(name, '').split(os.pathsep):
            if value:
                _checked('environment', name, require_path, Path(value).expanduser(), data=data)


def admit_event(event):
    """Check deployed event resources without walking session or auth stores."""
    data = _checked('deployment', 'context', context)
    _checked('environment', 'configuration', require_environment, data)
    _checked('deployment', 'policy_roots', resource_roots, data)
    resolved_roots = {}
    native_roots = native_only_roots(data)
    resolved_native_roots = tuple(path.resolve() for path in native_roots)
    admitted_outputs = {} if native_roots else None

    def resolve_root(path):
        if path not in resolved_roots:
            resolved_roots[path] = path.resolve()
        return resolved_roots[path]
    if not isinstance(event, dict):
        raise TypeError('Hook event must be an object')
    if event.get('cwd'):
        _checked('event', 'cwd', require_event_directory,
                 Path(event['cwd']).expanduser(), data=data, hook_cwd=True)
    if event.get('transcript_path'):
        _checked('event', 'transcript_path', require_path,
                 Path(event['transcript_path']).expanduser(), data=data)
    tool_input = event.get('tool_input')
    if isinstance(tool_input, dict):
        for name in ('cwd', 'workdir'):
            if tool_input.get(name):
                _checked('event', 'tool_input.' + name, require_event_directory,
                         Path(tool_input[name]).expanduser(), data=data)
    card = event.get('runtime_card')
    if isinstance(card, dict) and card.get('path'):
        _checked('event', 'runtime_card.path', require_path,
                 Path(card['path']).expanduser(), data=data)
    for name, value in os.environ.items():
        if name.startswith(('CODEX_', 'DOTS_')) and value.startswith('/') and name not in {
                'CODEX_VALIDATION_PYTHON', 'CODEX_VALIDATION_UV_PYTHON'}:
            if data['mode'] == 'machine' and name in _NATIVE_APP_METADATA:
                continue
            field = name if name in _DIAGNOSTIC_FIELDS['environment'] else (
                'other_CODEX_path' if name.startswith('CODEX_') else 'other_DOTS_path')
            for item in value.split(os.pathsep):
                output = name in {'CODEX_HOOK_USAGE_ROOT', 'CODEX_COMPACT_HOOK_LOG', 'CODEX_SUBAGENT_HOOK_LOG',
                                  'CODEX_HOOK_BYPASS_LOG', 'CODEX_RUNTIME_CARD_PATH'}
                _checked('environment', field, require_path, Path(item), data=data, output=output,
                         _resolved_outputs=admitted_outputs)
    # Only own output trees are traversed. Auth/session/plugin state remains local.
    home = Path(data['home'])
    for relative in ('.codex/state', '.codex/usage-data', '.codex/.tmp'):
        root = _checked('outputs', relative, require_path, home / relative, data=data, output=True,
                        _resolved_outputs=admitted_outputs)
        if root.exists():
            for child in root.rglob('*'):
                _checked('outputs', relative, require_path, child, data=data, output=True,
                         _root_resolver=resolve_root, _resolved_outputs=admitted_outputs)
    if any(path.resolve() != resolved for path, resolved in resolved_roots.items()):
        raise ValueError('Output resource alias changed during admission')
    final = _checked('deployment', 'final_context', context)
    if (native_only_roots(final) != native_roots
            or any(path.resolve() != resolved or native_only_path(path, resolved, final)
                   for path, resolved in (admitted_outputs or {}).items())
            or tuple(path.resolve() for path in native_roots) != resolved_native_roots):
        raise ValueError('Native-only output boundary changed during admission')
    return home


if __name__ == '__main__':
    try:
        require_environment()
        if sys.argv[1:] == ['--state-dir']:
            print(context()['state_dir'])
        elif not sys.argv[1:]:
            print('PASS: deployment source and resource context verified; no authority granted')
        else:
            raise ValueError('Unknown context operation')
    except (KeyError, OSError, TypeError, ValueError) as error:
        print('Deployment context refused: ' + str(error), file=sys.stderr)
        raise SystemExit(2) from error
