"""Validate a packaged deployment context; this is scope, never task authority."""
import functools
import hashlib
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tomllib
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MARKER = ROOT / 'codex/.deployment.json'
_MACOS_TEMP_PARENT = Path('/private/var/folders')
# Bind the helpers that can run before the checkout or installed tree is verified.
_BOOTSTRAP = {
    'installation_transition': 'bfd2de3544b7ac1a0ee9251a1efc5bdeda5ff26d43a90f53ac9050e153ce8c82',
    'installation_copy': '48e982a80365103ce11da5b7f2a010ae385cb96bda915cf33bbc222511d02380',
    'installation_helper': 'f81173a097c159a889a17400878c3fc1b25fe5f604b970a5caa8c8f5ebf3f734',
    'installation_machine': '76fafb5ed42680e7496985fb374fddb3d44628e8f999bce513ccc6e5166a8458',
    'installation_rename': 'e0d7c81d04d928b82a7fa62eaa12d2dd2b12e432f4c415036488cb4e3da3a3b7',
    'installation_source': '533c89fdea5071387cc14569a3c97579d9eccae423aaffe5511b9869f92e2258',
    'deployment_repository': 'ffb5a80388e3d5ceedc5d6dc14d9eb819e5289ebbe8f83eb922caf68af5c0bd4',
    'deployment_package': '81d0e4c5d6c8b4ab43dc3005c2f68d7de60685dbed2295af1fd90d39bc5dc72f',
    'deployment_environment': '15225fa81d50c7c89377b7e98a09afd5df75ddefe102f8d481f23d1993597d5b',
}

def package_source_path(name):
    return _load_sibling('deployment_package').package_source_path(name)

def _checked(stage, field, operation, *args, **kwargs):
    return _load_sibling('deployment_environment')._checked(stage, field, operation, *args, **kwargs)

def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate deployment field')
        result[key] = value
    return result

def physical(path):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('Deployment paths must be absolute without traversal')
    for parent in (path, *path.parents):
        if parent.is_symlink():
            raise ValueError('Deployment control paths cannot contain symlinks')
    return path

def _default_read_limit(path):
    # Only content-addressed adapter payloads receive the larger default.
    packaged_braid = (path.name == 'braid' and path.parent.name.startswith('braid-')
                      and len(path.parent.name) == 70
                      and all(char in '0123456789abcdef' for char in path.parent.name[6:])
                      and path.parent.parent.name == 'hooks')
    return (64 if packaged_braid else 16) * 1024 * 1024

def _input_readback(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns

def _read_open_regular(fd, limit):
    before = os.fstat(fd)
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or before.st_uid != os.getuid() or before.st_mode & 0o022
            or before.st_size > limit):
        raise ValueError('Deployment input must be an owned unshared regular file')
    with os.fdopen(fd, 'rb', closefd=False) as stream:
        data = stream.read(limit + 1)
    after = os.fstat(fd)
    if len(data) > limit or _input_readback(before) != _input_readback(after):
        raise ValueError('Deployment input changed while reading')
    return data

def read_regular(path, limit=None):
    path = physical(path)
    limit = _default_read_limit(path) if limit is None else limit
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        return _read_open_regular(fd, limit)
    finally:
        os.close(fd)


@functools.cache
def _load_sibling(name):
    # The dispatcher passes hooks/../scripts. Keep sibling resolution tied to
    # the physical scope file used to bind the installed package.
    source = Path(os.path.abspath(__file__))
    if Path(__file__).resolve() != source:
        raise ValueError('Deployment scope source traverses a symlink')
    path = source.with_name(f'{name}.py')
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    raw = read_regular(path)
    if name in _BOOTSTRAP and hashlib.sha256(raw).hexdigest() != _BOOTSTRAP[name]:
        raise ValueError('Deployment bootstrap source changed')
    exec(compile(raw, str(path), 'exec'), module.__dict__)
    return module

def fingerprint(root):
    return _load_sibling('deployment_package').fingerprint(root, physical, read_regular)

def directory_modes(root):
    return _load_sibling('deployment_package').directory_modes(root, physical)

def target_home(value, mode):
    return _load_sibling('deployment_package').target_home(value, mode, physical)

def validate_inventory(data, projection):
    _load_sibling('deployment_package').validate_inventory(data, projection)

def validate_marker_shape(data):
    _load_sibling('deployment_package').validate_marker_shape(data)

def identity(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()

def usage_directory_parents(home, backup):
    return _load_sibling('deployment_usage').directory_parents(home, backup, physical)

def usage_directory_pair(home, proof):
    return _load_sibling('deployment_usage').directory_pair(home, proof, physical)

def usage_target_parents(home, link):
    return _load_sibling('deployment_usage').target_parents(home, link, physical)

def exchange_usage_directory(home, proof):
    return _load_sibling('deployment_usage').exchange_directory(home, proof, physical)


_ROLLBACK_ADMISSION = None

def _read_retained_json(path):
    return json.loads(read_regular(path), object_pairs_hook=unique)

def _require_retained_state(home, state, data, proof):
    usage = _load_sibling('deployment_usage')
    checks = usage.RetainedChecks(ROOT / 'codex/.policy-transition.json', _read_retained_json,
                                  usage_directory_pair, _ROLLBACK_ADMISSION)
    usage.require_retained_state(home, state, data, proof, checks)

def context(*, retained_usage_repair=None):
    global ROOT, MARKER
    package = _load_sibling('deployment_package')
    code_root = Path(__file__).resolve().parents[1]
    copied = code_root == Path(os.environ.get('HOME', '')) / '.codex'
    if copied:
        ROOT = package.bind_runtime_package(code_root, physical, read_regular, unique)
        MARKER = ROOT / 'codex/.deployment.json'
    data, home, state, marker_digest = package.read_admitted_marker(ROOT, MARKER, physical, read_regular, target_home, unique)
    package.require_sealed_package(data, marker_digest, code_root, copied, ROOT, fingerprint, directory_modes, identity)
    _require_retained_state(home, state, data, retained_usage_repair)
    package.require_session_root(data, require_path)
    return data


@functools.lru_cache(maxsize=16)
def _read_policy(package_digest):
    # Cache only immutable policy keyed by the verified package digest.
    return tomllib.loads(read_regular(ROOT / 'codex/config.toml').decode())


@functools.lru_cache(maxsize=1)
def _macos_temp_path():
    return _load_sibling('deployment_environment').macos_temp_path(subprocess)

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


_sealed_machine_policy = functools.lru_cache(maxsize=16)(_read_sealed_machine_policy)


@functools.lru_cache(maxsize=16)
def _native_only_projects(digest):
    policy = _sealed_machine_policy(digest)
    roots = validate_native_only_projects(policy.get('native_only_projects', []))
    exceptions = policy.get('native_only_project_exceptions', {})
    return roots, _load_sibling('deployment_resources').checked_exceptions(roots, exceptions)


def validate_native_only_projects(projects):
    return _load_sibling('deployment_resources').validate_native_roots(projects)


def _machine_policy_digest(data):
    return next((row['sha256'] for row in data.get('files', ())
                 if row['path'] == 'codex/.machine-policy.json'), None)


def native_only_roots(data, *, requested=None, resolved=None):
    # Bind the exclusion to the same sealed inventory that admitted the policy.
    digest = _machine_policy_digest(data)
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


def resource_roots(data, *, projects=helper_project_roots):
    policy = _read_policy(data['package_digest'])
    return _load_sibling('deployment_resources').resource_roots(
        data, ROOT, policy, lambda: native_temp_roots(data, policy), lambda: projects(policy, data))


def _within(path, root):
    # Avoid constructing each parent while checking lexical containment on Python 3.12.
    return path.parts[:len(root.parts)] == root.parts


def _event_directory_identity(directory):
    info = physical(directory).lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError('Managed worktree directory changed during admission')
    return info.st_dev, info.st_ino, info.st_uid, stat.S_IMODE(info.st_mode)


def _repository():
    return _load_sibling('deployment_repository').Repository(
        require_repository_path, read_regular, _load_sibling('deployment_events'),
        _event_directory_identity, require_repository_identity, _write_contained_receipt, native_only_path, physical)


def create_readiness_project(data):
    digest = _machine_policy_digest(data)
    return _sealed_machine_policy(digest).get('create_readiness_project', {}) if digest is not None else {}


def create_readiness_repository(worktree):
    data = context()
    return _repository().binding(worktree, data, create_readiness_project(data), create_readiness=True)


def body_repair_project(data):
    return readiness_project(data, "body_repair_project")


def body_repair_binding(worktree):
    data = context()
    return _repository().binding(worktree, data, body_repair_project(data), body_repair=True)


def hosted_readiness_project(data):
    return _load_sibling('deployment_repository').hosted_project(readiness_project(data, 'hosted_readiness_project'))


def readiness_project(data, name):
    digest = _machine_policy_digest(data)
    return _read_sealed_machine_policy(digest).get(name, {}) if digest else {}


def hosted_readiness_binding(worktree):
    data = context()
    return _repository().binding(worktree, data, hosted_readiness_project(data), hosted_readiness=True)


def _managed_source_grant(data, create_readiness, body_repair, hosted_readiness):
    choices = ((body_repair, body_repair_project), (create_readiness, create_readiness_project),
               (hosted_readiness, hosted_readiness_project))
    return next((lookup(data) for selected, lookup in choices if selected), {})


def _require_managed_source(repository, is_root, data, grant, desktop):
    _load_sibling('deployment_repository').require_managed_source(
        repository, is_root, data, grant, _read_policy(data['package_digest']), trusted_project_roots,
        helper_project_roots, native_only_path, _load_sibling('deployment_events').source_is_trusted, desktop)


def _require_managed_event_directory(value, *, data, create_readiness=False, body_repair=False,
                                     hosted_readiness=False, desktop_event=False):
    """Admit a managed Git worktree only as an event working directory."""
    events = _load_sibling('deployment_events')
    grant = functools.partial(_managed_source_grant, data, create_readiness, body_repair, hosted_readiness)
    readiness = create_readiness or body_repair or hosted_readiness
    desktop = functools.partial(_repository().admit_source, Path(value).absolute(), data, readiness, desktop_event, hosted=hosted_readiness)
    return events.admit_managed_event(
        value, data, events.WorktreeFilesystem(physical, read_regular, _event_directory_identity),
        lambda path: require_path(path, data=data),
        lambda path, resolved: native_only_path(path, resolved, data),
        functools.partial(_require_managed_source, data=data, grant=grant, desktop=desktop))


def hook_event_directory(data):
    digest = _machine_policy_digest(data)
    return _sealed_machine_policy(digest).get('hook_event_directory') if digest else None


def require_workspace_event_path(path, data):
    _load_sibling('deployment_repository').require_workspace_event_path(path, data)


def trusted_project_event_stat(path):
    return _load_sibling('deployment_repository').trusted_project_event_stat(path, physical)


def trusted_desktop_checkout(path, root, home):
    return _load_sibling('deployment_repository').trusted_desktop_checkout(path, root, home, physical)


def require_desktop_worktree_source(repository, worktree, home):
    return _repository().require_desktop_worktree_source(repository, worktree, home)

def require_stop_event_directory(path, data):
    helper = _load_sibling('deployment_repository')
    if helper.stop_workspace(path, data):
        return helper.require_stop_event_directory(path, data, physical)
    return require_event_directory(path, data=data, hook_cwd=True, desktop_cwd=True)

def desktop_test_wrapper(cwd, data):
    return _repository().desktop_test_wrapper(_require_managed_event_directory, cwd, data)


def require_event_directory(value, *, data, hook_cwd=False, desktop_cwd=False, stop_event=False):
    if stop_event:
        return require_stop_event_directory(Path(value), data)
    try:
        return _require_managed_event_directory(value, data=data, desktop_event=desktop_cwd)
    except ValueError:
        if data['mode'] != 'machine':
            raise
    return _load_sibling('deployment_repository').runtime_event_directory(
        value, data, hook_cwd, desktop_cwd, physical, native_only_path, hook_event_directory,
        _load_sibling('deployment_events'), read_regular, trusted_project_event_stat, trusted_desktop_checkout)


def _require_repository_event(root, data, create_readiness, body_repair, hosted_readiness):
    if create_readiness or body_repair or hosted_readiness:
        return _require_managed_event_directory(root, data=data, create_readiness=create_readiness,
                                                body_repair=body_repair, hosted_readiness=hosted_readiness)
    return require_event_directory(root, data=data)


def require_repository_path(repository, value, *, output=False, data=None, create_readiness=False, body_repair=False,
                            hosted_readiness=False):
    data = context() if data is None else data
    root, path = Path(repository).absolute(), Path(value).absolute()
    if output and body_repair:
        raise ValueError('Body repair does not admit repository outputs')
    base = Path(data['home']) / '.codex/worktrees'
    if not _within(root, base):
        return require_path(path, output=output, data=data)
    admit = functools.partial(_require_repository_event, root, data, create_readiness, body_repair, hosted_readiness)
    return _load_sibling('deployment_events').admit_readiness_resource(
        root, path, base, output, data, admit, ROOT, physical, native_only_path)


def repository_read(repository, value, *, create_readiness=False, body_repair=False, hosted_readiness=False):
    access = dict(create_readiness=create_readiness, body_repair=body_repair, hosted_readiness=hosted_readiness)
    raw = read_regular(require_repository_path(repository, value, **access))
    require_repository_path(repository, value, **access)
    return raw


def repository_identity(repository, *, create_readiness=False, body_repair=False, hosted_readiness=False):
    data = context()
    return _repository().snapshot(repository, data, create_readiness=create_readiness,
                                  body_repair=body_repair, hosted_readiness=hosted_readiness)


def require_repository_identity(repository, expected, **access):
    if repository_identity(repository, **access) != expected:
        raise ValueError('Readiness repository identity changed')


def repository_receipt(repository, fallback, **access):
    data = context()
    return _repository().receipt(repository, fallback, data, **access)


def write_repository_receipt(repository, value, raw, expected_identity=None, **access):
    data = context()
    _repository().write(repository, value, raw, data, expected_identity, **access)


def _write_temporary_receipt(descriptor, temporary, raw, parent_identity):
    info = os.fstat(descriptor)
    if (info.st_dev, info.st_ino) != parent_identity[:2]:
        raise ValueError('Readiness receipt parent changed')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=descriptor)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _close_temporary_receipt(descriptor, temporary):
    try:
        os.unlink(temporary, dir_fd=descriptor)
    except FileNotFoundError:
        pass
    finally:
        # A cleanup failure still has to release the open directory.
        os.close(descriptor)


def _write_contained_receipt(path, raw, recheck):
    parent_identity = _event_directory_identity(path.parent)
    if parent_identity[2] != os.getuid() or parent_identity[3] & 0o022:
        raise ValueError('Readiness receipt parent is unsafe')
    temporary = '.readiness-' + secrets.token_hex(16)
    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _write_temporary_receipt(descriptor, temporary, raw, parent_identity)
        recheck()
        if _event_directory_identity(path.parent) != parent_identity:
            raise ValueError('Readiness receipt parent changed before publication')
        os.replace(temporary, path.name, src_dir_fd=descriptor, dst_dir_fd=descriptor)
    finally:
        _close_temporary_receipt(descriptor, temporary)


def _resource_output_roots(resources, path, resolved, home, data, resolve_root, *, projects=helper_project_roots):
    resources.require_output_boundary(path, resolved, data, ROOT, resolve_root)
    policy = _read_policy(data['package_digest'])
    return resources.output_roots(path, resolved, home, lambda: native_temp_roots(data, policy),
                                  lambda: projects(policy, data), resolve_root)

def require_path(value, *, output=False, data=None, _root_resolver=None, _resolved_outputs=None, _bounds=None):
    data = context() if data is None else data
    projects = _bounds.helpers if _bounds else helper_project_roots
    return _load_sibling('deployment_environment').require_path(
        value, output, data, _root_resolver, _resolved_outputs, _load_sibling('deployment_resources'),
        functools.partial(resource_roots, projects=projects), _bounds.native if _bounds else native_only_path,
        functools.partial(_resource_output_roots, projects=projects))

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
    resolver = protected_aikido_binary if _aikido_resolver is None else _aikido_resolver
    return _load_sibling('deployment_resources').provider_input(
        value, role, data, physical, resolver, require_path)


def require_environment(data=None, *, check_path=require_path):
    data = context() if data is None else data
    _load_sibling('deployment_environment').require_environment(data, check_path, _load_sibling('deployment_resources'))


def admit_event(event, *, cwd_scope=None):
    data = _checked('deployment', 'context', context)
    scan, final = (_load_sibling('deployment_resources').EventBoundaries(native_only_roots) for _ in range(2))
    check_path = functools.partial(require_path, _bounds=scan)
    _checked('environment', 'configuration', require_environment, data, check_path=check_path)
    _checked('deployment', 'policy_roots', resource_roots, data, projects=scan.helpers)
    events = _load_sibling('deployment_events')
    operations = events.EventResources(_checked, check_path, require_event_directory)
    home = _load_sibling('deployment_environment').admit_event(
        event, cwd_scope, data, events, operations, context, native_only_roots, final.native)
    _checked('deployment', 'final_context', scan.verify, final)
    return home


if __name__ == '__main__':
    _load_sibling('deployment_package').run(require_environment, context)
