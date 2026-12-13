"""Managed installation storage."""
import hashlib
import json
import os
import ctypes
import stat
import sys
import tempfile
from pathlib import Path

# Bound by the installer after it authenticates this module.
api = None


def write(path, raw, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, 'wb') as stream:
        os.fchmod(stream.fileno(), mode)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def save(path, value):
    fd, name = tempfile.mkstemp(prefix='.installation-', dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, sort_keys=True, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def sync_installation_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sync_prepared_state(state, home, lock_fd):
    def cannot_walk(error):
        raise error

    for directory, _, _ in os.walk(state / 'payload', topdown=False, onerror=cannot_walk):
        api.sync_installation_directory(Path(directory))
    # copy_resource already seals nested backup trees and all files are synced on write.
    for directory in (state / 'backups', state / 'publisher-backups', state):
        api.sync_installation_directory(directory)
    sync_lock_ancestors(state, home, lock_fd)


def sync_lock_ancestors(state, home, lock_fd):
    # Check opens the lock read-only. Flush its entry and ancestors even
    # when the plan lives elsewhere, including after interrupted preparation.
    os.fsync(lock_fd)
    lock_directory = Path('.local/state/dots')
    parents = (*state.relative_to(home).parents, lock_directory, *lock_directory.parents)
    for parent in sorted(set(parents), key=lambda path: (-len(path.parts), path)):
        api.sync_installation_directory(home / parent)


def seal_copy_directory(path, mode):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchmod(fd, mode)
        os.fsync(fd)
    finally:
        os.close(fd)


def read_json(path):
    return json.loads(api.SCOPE.read_regular(path, 2 * 1024 * 1024), object_pairs_hook=api.SCOPE.unique)


def describe(path, *, read_file=None):
    """Read only a managed leaf, never the contents behind an old link."""
    api.SCOPE.physical(path.parent)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {'kind': 'absent'}
    if info.st_uid != os.getuid():
        raise ValueError('Managed target has another owner')
    if stat.S_ISDIR(info.st_mode):
        return describe_directory(path, info)
    return describe_leaf(path, info, read_file)


def describe_directory(path, info):
    if path.name not in api.COPY_DIRECTORIES:
        return {'kind': 'directory'}
    return {'kind': 'directory', 'mode': stat.S_IMODE(info.st_mode), 'files': api.SCOPE.fingerprint(path),
            'directories': api.SCOPE.directory_modes(path)}


def describe_leaf(path, info, read_file):
    details = {'mode': stat.S_IMODE(info.st_mode), 'inode': info.st_ino,
               'device': info.st_dev, 'mtime_ns': info.st_mtime_ns}
    if stat.S_ISLNK(info.st_mode):
        return details | {'kind': 'symlink', 'link': os.readlink(path)}
    raw = (read_file or api.SCOPE.read_regular)(path)
    if file_generation(path) != (info.st_dev, info.st_ino, info.st_mode,
                                 info.st_size, info.st_mtime_ns, info.st_ctime_ns):
        raise ValueError(f'Managed file changed during read: {path}')
    return details | {'kind': 'file', 'sha256': hashlib.sha256(raw).hexdigest(), 'size': len(raw)}


def same(actual, expected):
    return all(actual.get(key) == value for key, value in expected.items())


def semantic(record):
    return {key: value for key, value in record.items() if key not in {'inode', 'device', 'mtime_ns'}}


def copy_directory(source, target, before):
    target.mkdir(mode=0o700)
    for row in before['directories']:
        (target / row['path']).mkdir(mode=0o700, parents=True, exist_ok=True)
    for row in before['files']:
        destination = target / row['path']
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        api.write(destination, api.SCOPE.read_regular(source / row['path']), row['mode'])
    # Preserve sealed code directories: imports must not create bytecode
    # inside the managed tree and turn the next hook into drift.
    for row in reversed(before['directories']):
        api.seal_copy_directory(target / row['path'], row['mode'])
    api.seal_copy_directory(target, before['mode'])


def copy_resource(source, target):
    """Copy an inventoried regular file/tree, never dereference source aliases."""
    before = api.describe(source)
    if before['kind'] == 'file':
        api.write(target, api.SCOPE.read_regular(source), before['mode'])
    elif before['kind'] == 'directory' and 'files' in before:
        copy_directory(source, target, before)
    else:
        raise ValueError('Only managed regular resources may be copied')
    if api.semantic(api.describe(source)) != api.semantic(before) or api.semantic(api.describe(target)) != api.semantic(before):
        raise ValueError('Resource changed during copy')
    api.sync_installation_directory(target.parent)


def packaged_braid(payload):
    """Read a historical Braid binding for recovery and older updater callers."""
    store = payload / 'codex/hooks'
    candidates = list(store.glob(api.BRAID_STORE_PREFIX + '*/braid'))
    if not candidates and b'@BRAID_COMMAND@' not in api.SCOPE.read_regular(payload / 'codex/templates/hooks.json'):
        return None
    if len(candidates) != 1:
        raise ValueError('The package must contain exactly one managed Braid executable')
    candidate = candidates[0]
    digest = candidate.parent.name.removeprefix(api.BRAID_STORE_PREFIX)
    if (candidate.parent.parent != store or len(digest) != 64
            or any(char not in '0123456789abcdef' for char in digest)
            or hashlib.sha256(api.SCOPE.read_regular(candidate)).hexdigest() != digest):
        raise ValueError('The managed Braid executable does not match its content address')
    return candidate


def recover_rename_permissions(state, runtime, *, verified_devices=None, verify=None):
    api.SCOPE._load_sibling('installation_rename').recover_rename_permissions(
        state, runtime, api.COPY_DIRECTORIES, api.SCOPE.physical, api.read_json, api.sync_installation_directory,
        verified_devices=verified_devices, verify=verify)


def renameable_directories(state, *paths):
    return api.SCOPE._load_sibling('installation_rename').renameable_directories(state, paths, api.save, api.sync_installation_directory)


def retirement_identity(target, identity, expected):
    original = api.copy_identity(target)
    if (original is None or identity is not None and original != identity
            or api.describe(target) != expected or api.copy_identity(target) != original):
        raise ValueError('Target changed before retirement')
    return original


def retire_created_target(target, state, expected, *, identity=None, before_move=None, recovery_slot=None):
    """Retain newly installed resources rather than recursively delete in place."""
    name = target.name
    original = retirement_identity(target, identity, expected)
    displaced = recovery_slot
    if displaced is None:
        displaced = Path(tempfile.mkdtemp(prefix='.restore-created-', dir=state)) / name
    if before_move is not None:
        before_move(displaced)
    record_copied_publication(state, displaced.parent, name, original, None, rollback=True)
    with api.renameable_directories(state, target, displaced):
        api.rename_absent(target, displaced)
    api.recover_copied_publication(state, target.parent, {name: expected}, {name: {'kind': 'absent'}},
                              rollback=True)
    return displaced


def rename_absent(staged, target):
    """Atomically move a staged path without replacing the destination."""
    if exclusive_rename(staged, target):
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number), target)


def exclusive_rename(staged, target):
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == 'darwin':
        rename = libc.renamex_np
        rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        result = rename(os.fsencode(staged), os.fsencode(target), 4)  # RENAME_EXCL
    elif sys.platform.startswith('linux'):
        rename = libc.renameat2
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        result = rename(-100, os.fsencode(staged), -100, os.fsencode(target), 1)  # RENAME_NOREPLACE
    else:
        raise ValueError('Atomic publication is unavailable on this OS')
    return result


def copy_identity(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return [info.st_dev, info.st_ino]


def file_generation(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def capture_copy_generations(path, record, generations):
    if generations is None:
        return
    paths = [path, *(path / row['path'] for row in record.get('files', ())),
            *(path / row['path'] for row in record.get('directories', ()))]
    for leaf in paths:
        generation = file_generation(leaf)
        if (generation is None) != (leaf == path and record['kind'] == 'absent'):
            raise ValueError(f'Managed copy generation changed at {leaf}')
        generations[leaf] = generation



def copy_journal(state, rollback):
    return state / ('rollback-copy-publication.json' if rollback else 'copy-publication.json')


def completed_copy_journal(state, name, *, rollback=False):
    direction = 'rollback-' if rollback else ''
    return state / f'{direction}copy-publication-{name}.json'


def record_copied_publication(state, staging, name, original, replacement, *, rollback=False, config_slot=None):
    journal = api.copy_journal(state, rollback)
    if os.path.lexists(journal):
        raise ValueError('Recover the previous managed copy before continuing')
    record = {'name': name, 'staging': str(staging),
              'before_identity': original, 'staged_identity': replacement}
    if config_slot is not None:
        record['config_slot'] = config_slot
    api.save(journal, record)
    api.sync_installation_directory(state)


def copy_journal_exists(journal, retained_path, required):
    if os.path.lexists(journal):
        return True
    if retained_path is not None:
        raise ValueError(f'Missing config rollback journal for {retained_path}')
    if required:
        raise ValueError(f'Missing managed copy journal: {journal}')
    return False


def recover_copy_exchange(locations, copy, verify, completed_name, generations, journal):
    capture_copy_generations(copy.displaced, copy.before, generations)
    for directory in (copy.displaced.parent, locations.runtime, locations.state):
        api.sync_installation_directory(directory)
    exchanged, result = verify.exchange(copy, completed_name)
    if completed_name is None:
        if exchanged:
            completed = api.completed_copy_journal(locations.state, copy.target.name, rollback=locations.rollback)
            api.rename_absent(journal, completed)
        else:
            journal.unlink()
        api.sync_installation_directory(locations.state)
    return result


def recover_copied_publication(state, runtime, before, expected, *, rollback=False, completed_name=None,
                               parked_only=False, generations=None, completed_rollback=False, retained_path=None,
                               require_journal=False):
    journal = (api.copy_journal(state, rollback) if completed_name is None
               else api.completed_copy_journal(state, completed_name, rollback=rollback))
    if not copy_journal_exists(journal, retained_path, require_journal):
        return
    recovery = api.SCOPE._load_sibling('installation_copy')
    locations = recovery.Locations(state, runtime, rollback)
    copy = recovery.read_copy(locations, api.read_json(journal), before, expected, completed_name, retained_path, api.SCOPE.physical)
    verify = recovery.Verification(api.copy_identity, api.describe, same)
    if parked_only:
        return verify.parked(copy, completed_name, rollback, completed_rollback)
    return recover_copy_exchange(locations, copy, verify, completed_name, generations, journal)


def parked_records(plan, name, rollback, completed_rollback):
    original = plan['expected'][name] if rollback else plan['before'][name]
    if completed_rollback and name == 'config.toml':
        original = {'mode': 0o600, **original}
    replacement = api.semantic(plan['before'][name]) if rollback else plan['expected'][name]
    return original, replacement


def verify_parked_copies(state, runtime, plan, names, *, rollback=False, completed_rollback=False,
                         retained_config=None, require_forward_journals=False, inverse_copies=(), required_forward_copies=()):
    changed_config = None
    for name in names:
        original, replacement = parked_records(plan, name, rollback, completed_rollback)
        changed = api.recover_copied_publication(state, runtime, {name: original}, {name: replacement},
            rollback=rollback, completed_name=name, parked_only=True, completed_rollback=completed_rollback,
            retained_path=retained_config if name == 'config.toml' else None,
            require_journal=(name in inverse_copies if rollback else name in required_forward_copies
                             or require_forward_journals and not same(original, replacement)))
        if changed is not None:
            changed_config = changed
    return changed_config


def verify_copy_generation(state, target, before, expected, *, prepared_identity=None, generations=None):
    name = target.name
    capture_copy_generations(target, expected, generations)
    completed = api.recover_copied_publication(state, target.parent, {name: before}, {name: expected},
                                          completed_name=name, generations=generations)
    if completed is not None:
        return completed
    identity, observed = api.copy_identity(target), api.describe(target)
    if (observed != before or api.copy_identity(target) != identity
            or prepared_identity is not None and identity != prepared_identity):
        raise ValueError(f'Managed target changed after preparation: {name}')
    return identity, observed


def stage_copy(state, row, target, expected, original, before):
    name = row['name']
    staging = Path(tempfile.mkdtemp(prefix='.copy-', dir=state))
    staged = staging / name
    api.copy_resource(api.ROOT / row['source'], staged)
    replacement = api.copy_identity(staged)
    if (not same(api.describe(staged), expected) or api.describe(target) != before
            or api.copy_identity(target) != original):
        raise ValueError('Managed copy changed before publication')
    record_copied_publication(state, staging, name, original, replacement)
    return staged


def publish_copy(state, row, expected, prepared_before, repair, *, admitted=None):
    name = row['name']
    target = Path(api.SCOPE.context()['home']) / '.codex' / name
    original, before = verify_copy_generation(state, target, prepared_before, expected)
    if admitted is not None and (original, before) != admitted:
        raise ValueError(f'Managed copy changed after preflight: {name}')
    if same(before, expected):
        return original, before
    staged = stage_copy(state, row, target, expected, original, before)
    with api.renameable_directories(state, staged, target):
        if before['kind'] == 'absent':
            api.rename_absent(staged, target)
        else:
            repair._exchange_paths(staged, target)
    return api.recover_copied_publication(state, target.parent, {name: before}, {name: expected})


def managed_copy_rows(admission):
    return {row['name']: row for row in admission.expected_map(deployed=True)['codex_projection']
            if row.get('strategy') == 'copy-managed'}


def check_copy(name):
    admission = api.module('installation_copy_map', api.ROOT / 'codex/scripts/admit-policy-fixture.py')
    rows = managed_copy_rows(admission)
    if name not in rows:
        raise ValueError('Unknown managed copy')
    target = Path(api.SCOPE.context()['home']) / '.codex' / name
    expected = api.semantic(api.describe(api.ROOT / rows[name]['source']))
    if not same(api.describe(target), expected):
        raise ValueError('Installed copy differs from the sealed package')
    return {'status': 'copied', 'name': name}
