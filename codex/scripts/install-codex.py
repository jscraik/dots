"""Prepare, apply, check or restore one validated Codex installation."""
import argparse
import ast
import contextlib
import copy
import fcntl
import functools
import hashlib
import importlib.util
import json
import math
import os
import re
import ctypes
import stat
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PUBLIC_CONFIG = 'codex/config.toml'
PACKAGED_PUBLIC_CONFIG = 'codex/templates/desktop-source.toml'
COPY_DIRECTORIES = frozenset({'hooks', 'scripts', 'instructions', 'schemas', 'model-catalogs', 'rules'})
HOOK_RELEASE_PLAN = 'hook-plan.json'
SYSTEM_PATH = '/usr/bin:/bin:/usr/sbin:/sbin'
SYSTEM_EXECUTABLES = {'bash': Path('/bin/bash'), 'git': Path('/usr/bin/git')}


def system_executable(name):
    """Resolve a fixed executable whose complete path is root-controlled."""
    try:
        resolved = SYSTEM_EXECUTABLES[name].resolve(strict=True)
    except (KeyError, OSError) as error:
        raise ValueError(f'Required system executable is unavailable: {name}') from error
    info = resolved.stat()
    if (not stat.S_ISREG(info.st_mode) or not os.access(resolved, os.X_OK)
            or any(path.stat().st_uid != 0 or path.stat().st_mode & 0o022
                   for path in (resolved, *resolved.parents))):
        raise ValueError('Required system executable is not root-controlled: ' + name)
    return str(resolved)


def child_environment():
    environment = {name: value for name, value in os.environ.items()
                   if name in {'LANG', 'LC_ALL', 'LC_CTYPE'}}
    environment['PATH'] = SYSTEM_PATH
    return environment


def protected_python_executable(toolchain=None):
    selected = hook_toolchain_snapshot()
    if toolchain is not None and selected != toolchain:
        raise ValueError('Prepared hook toolchain changed; refuse child execution')
    return selected['bin_dir'] + '/python3'


def protected_python_command(script, *arguments, toolchain=None):
    return [protected_python_executable(toolchain), '-I', '-B', str(script), *map(str, arguments)]


BRAID_STORE_PREFIX = 'braid-'
# Exact source-only differences in the reviewed 21ff7a3 installation. These
# exceptions never change the package, normal dispatch or runtime policy.
FORMATTING_REVIEW_BASELINE = {
    'codex/scripts/install-codex.py': 'd24b350b23fbb1e4dbfc3a3bcd6f16fdcccf4d3cb5397ab19f9ae1123eca4485',
    'codex/templates/projection-provenance.json': '9745b0c16d0a66b47516c44c58af1d6d3b71f05ab84c6d178a2d6065a0d8bd61',
    'tests/test_installation_route.py': '8483d068de8e37693549ef3e04256ccdce141ad7faa58e98ef67ee8fe926c9d5',
}


# Full legacy inventories accepted by the pre-PR tree at 99ae9fe, with and
# without the exact 21ff7a3 overrides above. These apply only to formatting review.
FORMATTING_REVIEW_INVENTORY_DIGESTS = frozenset({
    '9c011a1d6a36d8c1835e4ac655d73d7238f4ed5858f5c8c35480240e9e5d2def',
    '449970f09f5db141ba0c1a38a13e8d5ca3cfaa2106f7c0ad477b0fe586db17b4',
})


def module(name, path):
    path = Path(path)
    previous_scope = sys.modules.get('migration_scope')
    needs_scope = path.name in {'admit-policy-fixture.py', 'repair-runtime-config-drift.py', 'project-codex-hooks.py'}
    replace_scope = needs_scope and (previous_scope is None or
        Path(getattr(previous_scope, '__file__', '')).resolve() != path.with_name('migration_scope.py').resolve())
    if replace_scope:
        # Isolated children have no script-directory lookup. Import only the
        # authenticated sibling, preserving an explicitly bound matching scope.
        sys.modules['migration_scope'] = module('installation_migration_scope', path.with_name('migration_scope.py'))
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    previous_module = sys.modules.get(name)
    sys.modules[name] = result
    try:
        spec.loader.exec_module(result)
    finally:
        if previous_module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = previous_module
        if replace_scope:
            if previous_scope is None:
                sys.modules.pop('migration_scope', None)
            else:
                sys.modules['migration_scope'] = previous_scope
    return result


SCOPE = module('installation_scope', ROOT / 'codex/scripts/deployment_scope.py')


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
        sync_installation_directory(Path(directory))
    # copy_resource already seals nested backup trees and all files are synced on write.
    for directory in (state / 'backups', state / 'publisher-backups', state):
        sync_installation_directory(directory)
    # Check opens the lock read-only. Flush its entry and ancestors even
    # when the plan lives elsewhere, including after interrupted preparation.
    os.fsync(lock_fd)
    lock_directory = Path('.local/state/dots')
    parents = (*state.relative_to(home).parents, lock_directory, *lock_directory.parents)
    for parent in sorted(set(parents), key=lambda path: (-len(path.parts), path)):
        sync_installation_directory(home / parent)


def seal_copy_directory(path, mode):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchmod(fd, mode)
        os.fsync(fd)
    finally:
        os.close(fd)


def read_json(path):
    return json.loads(SCOPE.read_regular(path, 2 * 1024 * 1024), object_pairs_hook=SCOPE.unique)


def describe(path, *, read_file=None):
    """Read only a managed leaf, never the contents behind an old link."""
    SCOPE.physical(path.parent)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {'kind': 'absent'}
    if info.st_uid != os.getuid():
        raise ValueError('Managed target has another owner')
    if stat.S_ISDIR(info.st_mode):
        if path.name in COPY_DIRECTORIES:
            return {'kind': 'directory', 'mode': stat.S_IMODE(info.st_mode), 'files': SCOPE.fingerprint(path),
                    'directories': SCOPE.directory_modes(path)}
        return {'kind': 'directory'}
    details = {'mode': stat.S_IMODE(info.st_mode), 'inode': info.st_ino,
               'device': info.st_dev, 'mtime_ns': info.st_mtime_ns}
    if stat.S_ISLNK(info.st_mode):
        return details | {'kind': 'symlink', 'link': os.readlink(path)}
    raw = (read_file or SCOPE.read_regular)(path)
    if file_generation(path) != (info.st_dev, info.st_ino, info.st_mode,
                                 info.st_size, info.st_mtime_ns, info.st_ctime_ns):
        raise ValueError(f'Managed file changed during read: {path}')
    return details | {'kind': 'file', 'sha256': hashlib.sha256(raw).hexdigest(), 'size': len(raw)}


def same(actual, expected):
    return all(actual.get(key) == value for key, value in expected.items())


def semantic(record):
    return {key: value for key, value in record.items() if key not in {'inode', 'device', 'mtime_ns'}}


def copy_resource(source, target):
    """Copy an inventoried regular file/tree, never dereference source aliases."""
    before = describe(source)
    if before['kind'] == 'file':
        write(target, SCOPE.read_regular(source), before['mode'])
    elif before['kind'] == 'directory' and 'files' in before:
        target.mkdir(mode=0o700)
        for row in before['directories']:
            (target / row['path']).mkdir(mode=0o700, parents=True, exist_ok=True)
        for row in before['files']:
            destination = target / row['path']
            destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            write(destination, SCOPE.read_regular(source / row['path']), row['mode'])
        # Preserve sealed code directories: imports must not create bytecode
        # inside the managed tree and turn the next hook into drift.
        for row in reversed(before['directories']):
            seal_copy_directory(target / row['path'], row['mode'])
        seal_copy_directory(target, before['mode'])
    else:
        raise ValueError('Only managed regular resources may be copied')
    if semantic(describe(source)) != semantic(before) or semantic(describe(target)) != semantic(before):
        raise ValueError('Resource changed during copy')
    sync_installation_directory(target.parent)


def packaged_braid(payload):
    """Read a historical Braid binding for recovery and older updater callers."""
    store = payload / 'codex/hooks'
    candidates = list(store.glob(BRAID_STORE_PREFIX + '*/braid'))
    if not candidates and b'@BRAID_COMMAND@' not in SCOPE.read_regular(payload / 'codex/templates/hooks.json'):
        return None
    if len(candidates) != 1:
        raise ValueError('The package must contain exactly one managed Braid executable')
    candidate = candidates[0]
    digest = candidate.parent.name.removeprefix(BRAID_STORE_PREFIX)
    if (candidate.parent.parent != store or len(digest) != 64
            or any(char not in '0123456789abcdef' for char in digest)
            or hashlib.sha256(SCOPE.read_regular(candidate)).hexdigest() != digest):
        raise ValueError('The managed Braid executable does not match its content address')
    return candidate


def journal_device(state, data, verified_devices):
    """Bind a device change to the original state directory or a verified release."""
    if not isinstance(data, dict) or data.get('schema_version') != 2:
        return verified_devices
    recorded = data.pop('state_identity', None)
    current = copy_identity(state)
    if (not isinstance(recorded, list) or len(recorded) != 2 or current is None
            or any(type(n) is not int or n < 0 for n in recorded) or recorded[1] != current[1]):
        raise ValueError('Directory rename state changed')
    data['schema_version'] = 1
    devices = (recorded[0], current[0])
    # The journal can be newer than the original plan after a second remount.
    # Its source device is bound to the saved state identity and each entry.
    if verified_devices is not None and current[0] != verified_devices[1]:
        raise ValueError('Directory rename device differs from reviewed recovery')
    return devices


def recover_rename_permissions(state, runtime, *, verified_devices=None, verify=None):
    """Recover only inode-bound temporary modes from an interrupted rename."""
    journal = state / 'rename-modes.json'
    if not os.path.lexists(journal):
        return
    data = read_json(journal)
    legacy = isinstance(data, dict) and data.get('schema_version') == 1
    devices = journal_device(state, data, verified_devices)
    if (not isinstance(data, dict) or set(data) != {'schema_version', 'entries'}
            or data['schema_version'] != 1 or not isinstance(data['entries'], list)
            or not 1 <= len(data['entries']) <= 2):
        raise ValueError('Invalid directory rename journal')
    opened, parents = [], []
    try:
        for entry in data['entries']:
            if (not isinstance(entry, dict) or set(entry) != {'device', 'inode', 'mode', 'paths'}
                    or any(type(entry[key]) is not int or entry[key] < 0 for key in ('device', 'inode', 'mode'))
                    or entry['mode'] > 0o777 or entry['mode'] & 0o022
                    or not isinstance(entry['paths'], list) or not 1 <= len(entry['paths']) <= 2):
                raise ValueError('Invalid directory rename record')
            # A legacy journal may already have been written on the verified current device.
            if legacy and devices and not opened and entry['device'] == devices[1]:
                devices = (devices[1], devices[1])
            if devices and entry['device'] != devices[0]:
                raise ValueError('Directory recovery device changed')
            device = devices[1] if devices else entry['device']
            matched = []
            for value in entry['paths']:
                path = Path(value)
                allowed = path.parent == runtime or (path.parent.parent == state and
                    path.parent.name.startswith(('.copy-', '.restore-', '.restore-created-')))
                if not allowed or path.name not in COPY_DIRECTORIES:
                    raise ValueError('Directory recovery path is not managed')
                SCOPE.physical(path.parent)
                if path.parent not in parents:
                    parents.append(path.parent)
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    continue
                if stat.S_ISDIR(info.st_mode) and (info.st_dev, info.st_ino) == (device, entry['inode']):
                    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                    current = os.fstat(fd)
                    if ((current.st_dev, current.st_ino) != (info.st_dev, info.st_ino)
                            or current.st_uid != os.getuid()
                            or stat.S_IMODE(current.st_mode) not in {entry['mode'], entry['mode'] | 0o200}):
                        os.close(fd)
                        raise ValueError('Directory recovery target changed')
                    matched.append(fd)
            if len(matched) != 1:
                for fd in matched:
                    os.close(fd)
                raise ValueError('Directory recovery inode is missing or ambiguous')
            opened.append((matched[0], entry['mode']))
        if verify is not None:
            verify(data['entries'])
        for fd, mode in opened:
            os.fchmod(fd, mode)
            os.fsync(fd)
        for parent in parents:
            sync_installation_directory(parent)
        journal.unlink()
        sync_installation_directory(state)
    finally:
        for fd, _ in opened:
            os.close(fd)


@contextlib.contextmanager
def renameable_directories(state, *paths):
    """Journal temporary rename modes and restore them by open inode."""
    opened, entries = [], []
    journal = state / 'rename-modes.json'
    if os.path.lexists(journal):
        raise ValueError('Recover the previous directory rename before continuing')
    saved = False
    exchange_error = None
    try:
        if sys.platform == 'darwin' or sys.platform.startswith('linux'):
            for path in paths:
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                    current = os.fstat(fd)
                    if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
                        os.close(fd)
                        raise ValueError('Managed directory changed before rename')
                    mode = stat.S_IMODE(current.st_mode)
                    opened.append((fd, mode))
                    entries.append({'device': current.st_dev, 'inode': current.st_ino,
                                    'mode': mode, 'paths': [str(p) for p in paths]})
            if entries:
                save(journal, {'schema_version': 2, 'state_identity': list(copy_identity(state)), 'entries': entries})
                saved = True
                sync_installation_directory(state)
                for fd, mode in opened:
                    os.fchmod(fd, mode | 0o200)
        yield
    except Exception as error:
        exchange_error = error
        raise
    finally:
        try:
            restored = True
            error = None
            for fd, mode in reversed(opened):
                try:
                    os.fchmod(fd, mode)
                    os.fsync(fd)
                except OSError as caught:
                    restored, error = False, caught
                finally:
                    os.close(fd)
            if saved and restored:
                for parent in dict.fromkeys(path.parent for path in paths):
                    sync_installation_directory(parent)
                journal.unlink()
                sync_installation_directory(state)
            if error is not None:
                raise error
        except OSError as cleanup_error:
            if exchange_error is not None:
                raise ValueError(f'{exchange_error}; directory rename cleanup failed: {cleanup_error}') from exchange_error
            raise


def retire_created_target(target, state, expected, *, identity=None, before_move=None, recovery_slot=None):
    """Retain newly installed resources rather than recursively delete in place."""
    name = target.name
    original = copy_identity(target)
    if (original is None or identity is not None and original != identity
            or describe(target) != expected or copy_identity(target) != original):
        raise ValueError('Target changed before retirement')
    if recovery_slot is None:
        recovery = Path(tempfile.mkdtemp(prefix='.restore-created-', dir=state))
        displaced = recovery / name
    else:
        displaced = recovery_slot
        recovery = displaced.parent
    if before_move is not None:
        before_move(displaced)
    record_copied_publication(state, recovery, name, original, None, rollback=True)
    with renameable_directories(state, target, displaced):
        rename_absent(target, displaced)
    recover_copied_publication(state, target.parent, {name: expected}, {name: {'kind': 'absent'}},
                              rollback=True)
    return displaced


def rename_absent(staged, target):
    """Atomically move a staged path without replacing the destination."""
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
    if result:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number), target)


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
    journal = copy_journal(state, rollback)
    if os.path.lexists(journal):
        raise ValueError('Recover the previous managed copy before continuing')
    record = {'name': name, 'staging': str(staging),
              'before_identity': original, 'staged_identity': replacement}
    if config_slot is not None:
        record['config_slot'] = config_slot
    save(journal, record)
    sync_installation_directory(state)


def recover_copied_publication(state, runtime, before, expected, *, rollback=False, completed_name=None,
                               parked_only=False, generations=None, completed_rollback=False, retained_path=None,
                               require_journal=False):
    journal = (copy_journal(state, rollback) if completed_name is None
               else completed_copy_journal(state, completed_name, rollback=rollback))
    if not os.path.lexists(journal):
        if retained_path is not None:
            raise ValueError(f'Missing config rollback journal for {retained_path}')
        if require_journal:
            raise ValueError(f'Missing managed copy journal: {journal}')
        return
    record = read_json(journal)
    fields = {'name', 'staging', 'before_identity', 'staged_identity'}
    if (not isinstance(record, dict) or set(record) not in (fields, fields | {'config_slot'})
            or type(record['name']) is not str or type(record['staging']) is not str):
        raise ValueError('Invalid managed copy journal')
    name = record['name']
    staging = Path(record['staging'])
    if (Path(name).name != name or name not in before or name not in expected
            or completed_name is not None and name != completed_name):
        raise ValueError('Invalid managed copy recovery target')
    has_original = before[name]['kind'] != 'absent'
    has_replacement = expected[name]['kind'] != 'absent'
    if rollback and not has_replacement:
        prefix = 'restore-created'
    else:
        prefix = 'restore' if rollback else 'copy'
        allowed_kinds = {'file', 'directory', 'symlink'} if rollback else {'file', 'directory'}
        if expected[name]['kind'] not in allowed_kinds or type(expected[name].get('mode')) is not int:
            raise ValueError('Invalid managed copy replacement')
    hook_exchange = (rollback and name == 'hooks.json' and staging == state / 'publisher-backups'
                     and before[name]['kind'] == 'file' and expected[name]['kind'] in {'file', 'absent'})
    config_slot = record.get('config_slot')
    if 'config_slot' in record:
        if (not rollback or name != 'config.toml' or staging.parent != runtime
                or not re.fullmatch(r'\.config\.toml\.recovery-[A-Za-z0-9_-]+', staging.name)
                or type(config_slot) is not str or not re.fullmatch(r'generation-[A-Za-z0-9_-]+\.toml', config_slot)
                or before[name]['kind'] != 'file' or expected[name]['kind'] != 'file'):
            raise ValueError('Invalid config rollback recovery slot')
    elif not hook_exchange and (
            staging.parent != state or not re.fullmatch(rf'\.{prefix}-[A-Za-z0-9_-]+', staging.name)):
        raise ValueError('Invalid managed copy recovery path')
    original, replacement = record['before_identity'], record['staged_identity']
    for identity, required in ((original, has_original), (replacement, has_replacement)):
        if required != (identity is not None) or (required and (
                not isinstance(identity, list) or len(identity) != 2
                or any(type(number) is not int or number < 0 for number in identity))):
            raise ValueError('Invalid managed copy generation')
    SCOPE.physical(staging)
    target = runtime / name
    displaced = staging / (config_slot or ('hooks-generation.json' if hook_exchange else name))

    if retained_path is not None and str(displaced) != retained_path:
        raise ValueError(f'Config rollback journal differs from recorded path: {retained_path}')

    if parked_only:
        if completed_name is None:
            raise ValueError('Displaced copy validation requires a completed journal')
        if ((rollback and not completed_rollback and (copy_identity(target) != replacement
                           or not same(describe(target), expected[name])
                           or copy_identity(target) != replacement))
                or copy_identity(displaced) != original):
            raise ValueError(f'Managed copy conflict preserved in {staging}')
        parked = describe(displaced)
        if copy_identity(displaced) != original:
            raise ValueError(f'Managed copy conflict preserved in {staging}')
        if not same(parked, before[name]):
            metadata = {key: value for key, value in before[name].items() if key not in {'sha256', 'size'}}
            if (completed_rollback and name == 'config.toml' and parked['kind'] == 'file'
                    and same(parked, metadata)):
                return displaced
            raise ValueError(f'Managed copy conflict preserved in {staging}')
        return
    capture_copy_generations(displaced, before[name], generations)

    def snapshot():
        observed = (copy_identity(target), copy_identity(displaced))
        return observed, describe(target), describe(displaced)

    sync_installation_directory(staging)
    sync_installation_directory(runtime)
    sync_installation_directory(state)
    observed, current, parked = snapshot()
    awaiting_exchange = (observed == (original, replacement)
                         and current == before[name] and same(parked, expected[name]))
    exchanged = (observed == (replacement, original)
                 and same(current, expected[name]) and parked == before[name])
    # Open writers can change a parked file or tree during or after verification.
    # Keep private staging even after verified journal removal.
    if (not (exchanged or awaiting_exchange and completed_name is None)
            or snapshot() != (observed, current, parked)):
        raise ValueError(f'Managed copy conflict preserved in {staging}')
    if completed_name is None:
        if exchanged:
            rename_absent(journal, completed_copy_journal(state, name, rollback=rollback))
        else:
            journal.unlink()
        sync_installation_directory(state)
    return observed[0], current


def verify_parked_copies(state, runtime, plan, names, *, rollback=False, completed_rollback=False,
                         retained_config=None, require_forward_journals=False, inverse_copies=(), required_forward_copies=()):
    changed_config = None
    for name in names:
        original = plan['expected'][name] if rollback else plan['before'][name]
        if completed_rollback and name == 'config.toml':
            original = {'mode': 0o600, **original}
        replacement = semantic(plan['before'][name]) if rollback else plan['expected'][name]
        changed = recover_copied_publication(state, runtime, {name: original}, {name: replacement},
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
    completed = recover_copied_publication(state, target.parent, {name: before}, {name: expected},
                                          completed_name=name, generations=generations)
    if completed is not None:
        return completed
    identity, observed = copy_identity(target), describe(target)
    if (observed != before or copy_identity(target) != identity
            or prepared_identity is not None and identity != prepared_identity):
        raise ValueError(f'Managed target changed after preparation: {name}')
    return identity, observed


def publish_copy(state, row, expected, prepared_before, repair, *, admitted=None):
    name = row['name']
    target = Path(SCOPE.context()['home']) / '.codex' / name
    original, before = verify_copy_generation(state, target, prepared_before, expected)
    if admitted is not None and (original, before) != admitted:
        raise ValueError(f'Managed copy changed after preflight: {name}')
    if same(before, expected):
        return original, before
    staging = Path(tempfile.mkdtemp(prefix='.copy-', dir=state))
    staged = staging / name
    copy_resource(ROOT / row['source'], staged)
    replacement = copy_identity(staged)
    if (not same(describe(staged), expected) or describe(target) != before
            or copy_identity(target) != original):
        raise ValueError('Managed copy changed before publication')
    record_copied_publication(state, staging, name, original, replacement)
    with renameable_directories(state, staged, target):
        if before['kind'] == 'absent':
            rename_absent(staged, target)
        else:
            repair._exchange_paths(staged, target)
    return recover_copied_publication(state, target.parent, {name: before}, {name: expected})


def managed_copy_rows(admission):
    return {row['name']: row for row in admission.expected_map(deployed=True)['codex_projection']
            if row.get('strategy') == 'copy-managed'}


def check_copy(name):
    admission = module('installation_copy_map', ROOT / 'codex/scripts/admit-policy-fixture.py')
    rows = managed_copy_rows(admission)
    if name not in rows:
        raise ValueError('Unknown managed copy')
    target = Path(SCOPE.context()['home']) / '.codex' / name
    expected = semantic(describe(ROOT / rows[name]['source']))
    if not same(describe(target), expected):
        raise ValueError('Installed copy differs from the sealed package')
    return {'status': 'copied', 'name': name}


def load_previous_review(descriptor, home):
    if (not isinstance(descriptor, dict) or set(descriptor) !=
            {'state_dir', 'plan_digest', 'review_sha256', 'home'} or descriptor['home'] != str(home)):
        raise ValueError('Invalid previous Desktop review descriptor')
    previous = SCOPE.physical(Path(descriptor['state_dir']))
    if not previous.is_relative_to(home) or previous.is_relative_to(home / '.codex'):
        raise ValueError('Previous Desktop review leaves private state')
    raw = SCOPE.read_regular(previous / 'plan.json')
    if hashlib.sha256(raw).hexdigest() != descriptor['plan_digest']:
        raise ValueError('Previous installation plan changed')
    plan = json.loads(raw, object_pairs_hook=SCOPE.unique)
    result = load_result(previous, plan)
    if plan.get('home') != str(home) or result['status'] != 'applied':
        raise ValueError('Previous installation is not applied')
    compat = module('previous_desktop', ROOT / 'codex/scripts/desktop_compatibility.py')
    review = compat.load(previous / 'desktop-review.json', descriptor['review_sha256'],
                         state=previous, plan_digest=descriptor['plan_digest'], plan=plan)
    return review, plan, result


def packaged_previous_review():
    path = ROOT / 'codex/.previous-desktop-review.json'
    if not path.exists():
        return None
    context = SCOPE.context()
    descriptor = read_json(path)
    review, plan, _ = load_previous_review(descriptor, Path(context['home']))
    previous_payload = Path(descriptor['state_dir']) / 'payload'
    marker = read_json(previous_payload / 'codex/.deployment.json')
    if not isinstance(marker, dict):
        raise ValueError('Previous Desktop package marker is invalid')
    files = marker.get('files')
    if (not isinstance(files, list) or marker.get('package_digest') != plan['package_digest']
            or SCOPE.identity(files) != plan['package_digest']):
        raise ValueError('Previous Desktop package inventory changed')
    selected = [row for row in files if row.get('path') == 'codex/config.toml']
    canonical = SCOPE.read_regular(previous_payload / 'codex/config.toml')
    if len(selected) != 1 or hashlib.sha256(canonical).hexdigest() != selected[0].get('sha256'):
        raise ValueError('Previous Desktop canonical input changed')
    return dict(review, canonical=canonical.decode())


THEME_PATHS = {('desktop', 'appearanceDarkChromeTheme'), ('desktop', 'appearanceDarkCodeThemeId')}
TRANSITION_PRESERVED_PATHS = {('desktop', 'git-commit-instructions'), ('desktop', 'git-pr-instructions'),
                               ('model',), ('model_reasoning_effort',), ('desktop', 'daybreak-enabled')}


def policy_transition():
    path = ROOT / 'codex/.policy-transition.json'
    if not path.exists():
        return None
    proof = read_json(path)
    if (not isinstance(proof, dict) or set(proof) - {'usage_directory_repair'} != {'schema_version', 'previous',
            'canonical_sha256', 'bindings_sha256', 'source_inventory_sha256',
            'approved_projects', 'observed_config', 'next_state_dir'} or type(proof['schema_version']) is not int
            or proof['schema_version'] != 1):
        raise ValueError('Invalid canonical policy transition')
    if proof['next_state_dir'] != str(ROOT.parent):
        raise ValueError('Canonical transition belongs to another package')
    if hashlib.sha256(SCOPE.read_regular(ROOT / 'codex/config.toml')).hexdigest() != proof['canonical_sha256']:
        raise ValueError('Canonical transition configuration changed')
    if SCOPE.identity(read_json(ROOT / 'codex/.public-source.json')) != proof['source_inventory_sha256']:
        raise ValueError('Canonical transition source inventory changed')
    return proof


def rebase_hook_identity(key, old_prefix, new_prefix):
    scope = 'user:' if key.startswith('user:') else ''
    bare = key[len(scope):]
    return scope + new_prefix + bare[len(old_prefix):] if bare.startswith(old_prefix) else key


def rebase_reviewed_hook_keys(text, review):
    """Rebase package-local historical keys only; never change hook trust values."""
    compat = module('rebase_hook_keys', ROOT / 'codex/scripts/desktop_compatibility.py')
    data = tomllib.loads(text)
    states = data.get('hooks', {}).get('state', {})
    old_prefix = str(Path(review['state_dir']) / 'payload') + '/'
    new_prefix = str(ROOT) + '/'
    rebased = {}
    for key, value in states.items():
        target = rebase_hook_identity(key, old_prefix, new_prefix)
        if target in rebased:
            raise ValueError('Hook identity rebase is ambiguous')
        rebased[target] = value
    if states == rebased:
        return text
    return compat.overlay(text, [{'path': ['hooks', 'state'],
                                 'after': {'present': True, 'value': rebased}}])


HELPER_ADOPTION = 'codex/.helper-adoption.json'
MACHINE_POLICY = 'codex/.machine-policy.json'
FIRST_ADOPTION = 'codex/.first-install-adoption.json'
HELPER_SCHEMA = 'dots-helper-update/v1'
LOCAL_POLICY_TABLES = ('mcp_servers', 'projects')
LOCAL_DESKTOP_PLUGINS = {'computer-use@openai-bundled', 'unified-computer-use@openai-bundled'}
LOCAL_DESKTOP_PATHS = (
    ('mcp_servers', 'node_repl'), ('desktop', 'codex-micro-layout'),
    ('plugins', 'computer-history@openai-bundled'), ('plugins', 'codex-app-tools@openai-bundled'),
    *(('plugins', plugin) for plugin in sorted(LOCAL_DESKTOP_PLUGINS)),
)
STUDIO_MODEL_PATHS = (('model',), ('model_reasoning_effort',))
STUDIO_SHARED_PATHS = (('review_model',), ('project_doc_fallback_filenames',))
STUDIO_INSTRUCTION_PATHS = (
    ('desktop', 'git-commit-instructions'),
    ('desktop', 'git-pr-instructions'),
    ('desktop', 'code-review-local-instructions'),
)
STUDIO_PREFERENCE_PATHS = (
    ('desktop', 'autoInstallUpdatesWhenIdle'), ('desktop', 'toys-audio-visualizer-enabled'),
    ('desktop', 'git-pull-request-merge-method'),
    ('desktop', 'worktree-upstream-refresh-mode'),
)
STUDIO_DESKTOP_PATHS = STUDIO_MODEL_PATHS + (
    ('mcp_servers', 'node_repl'), ('plugins', 'computer-history@openai-bundled'),
) + STUDIO_INSTRUCTION_PATHS + STUDIO_PREFERENCE_PATHS
STUDIO_CATALOGS = ('openai-bundled', 'openai-primary-runtime')
STUDIO_NODE_ENV = {'BROWSER_USE_CODEX_APP_VERSION', 'NODE_REPL_TRUSTED_SERVICES'}
SIGNED_BUNDLED_CATALOG = Path('/Applications/ChatGPT.app/Contents/Resources/plugins/openai-bundled')
NATIVE_BUNDLED_CATALOG = Path('.codex/.tmp/bundled-marketplaces/openai-bundled')



def studio_baseline_preferences(compat):
    return tuple(path for path in dict.fromkeys((*compat.PATHS, *STUDIO_INSTRUCTION_PATHS, *STUDIO_PREFERENCE_PATHS))
                 if path in STUDIO_MODEL_PATHS or (path[0] == 'desktop' and path not in LOCAL_DESKTOP_PATHS))


def installation_projection(mapping):
    for row in mapping['codex_projection']:
        strategy = row.get('strategy', 'symlink')
        if strategy == 'runtime-directory':
            row['strategy'] = 'preserve'
        elif strategy == 'symlink':
            row['strategy'] = 'copy-managed'
    mapping['codex_projection'].append({'name': '.dots-package.json',
        'source': 'codex/.runtime-source.json', 'target': '{CODEX_HOME}/.dots-package.json',
        'strategy': 'copy-managed'})
    return mapping


def sealed_state(state, home, *, package_digest=None, marker_digest=None):
    """Authenticate an existing data package using current code only."""
    if state == home or not state.is_relative_to(home) or state.is_relative_to(home / '.codex'):
        raise ValueError('Installation state leaves its private boundary')
    payload = state / 'payload'
    raw = SCOPE.read_regular(payload / 'codex/.deployment.json')
    marker = json.loads(raw, object_pairs_hook=SCOPE.unique)
    SCOPE.validate_marker_shape(marker)
    files = SCOPE.fingerprint(payload)
    if (marker_digest is not None and hashlib.sha256(raw).hexdigest() != marker_digest
            or package_digest is not None and marker['package_digest'] != package_digest
            or marker['home'] != str(home) or marker['state_dir'] != str(state)
            or files != marker['files'] or SCOPE.identity(files) != marker['package_digest']
            or payload.stat().st_mode & 0o222 or any(row['mode'] & 0o222 for row in files)
            or any(row['mode'] & 0o222 for row in SCOPE.directory_modes(payload))):
        raise ValueError('Existing installation package changed or is not sealed')
    return marker



def helper_record_matches(path, expected, devices):
    description = describe(path)
    identity = None
    if description['kind'] != 'absent':
        info = path.lstat()
        identity = [info.st_dev, info.st_ino, stat.S_IMODE(info.st_mode)]
    old = expected['description']
    old_identity = expected['identity']
    if old_identity is not None:
        if old_identity[0] != devices['recorded']:
            return False
        old_identity = [devices['observed'], *old_identity[1:]]
    if 'device' in old:
        if old['device'] != devices['recorded']:
            return False
        old = dict(old, device=devices['observed'])
    return identity == old_identity and description == old


def verify_helper_rollback(home, mode, pins, reference, helper_targets, config):
    """Authenticate the specific restoration of the same helper baseline."""
    proof = pins['rollback']
    if (type(proof) is not dict or set(proof) != {'state_dir', 'plan_sha256', 'result_sha256'}
            or not all(type(proof[key]) is str and re.fullmatch('[0-9a-f]{64}', proof[key])
                       for key in ('plan_sha256', 'result_sha256'))):
        raise ValueError('Helper retry requires exact rollback plan and result pins')
    state = SCOPE.physical(Path(proof['state_dir']))
    marker = sealed_state(state, home)
    if marker['mode'] != mode:
        raise ValueError('Helper retry rollback is for a different installation mode')
    payload = state / 'payload'
    previous = read_json(payload / HELPER_ADOPTION)
    if any(previous[key] != pins[key] for key in
           ('plan_sha256', 'result_sha256', 'devices', 'retire_legacy_notifier')):
        raise ValueError('Rollback did not restore the selected helper baseline')
    plan = load_plan(state, proof['plan_sha256'], verified_context=marker, package_root=payload)
    if (set(plan['before']) != set(helper_targets)
            or SCOPE.read_regular(state / 'backups/.dots-package.json') != reference
            or plan['before']['.dots-package.json']['sha256'] != hashlib.sha256(reference).hexdigest()
            or plan['before']['config.toml']['sha256'] != previous['config_sha256']):
        raise ValueError('Rollback baseline does not match the helper reference and configuration')
    for name, record in helper_targets.items():
        if name != 'config.toml' and semantic(plan['before'][name]) != semantic(record['description']):
            raise ValueError('Rollback baseline differs from the original helper target: ' + name)
    result = load_result(state, plan, expected_digest=proof['result_sha256'])
    if result['status'] != 'rolled_back':
        raise ValueError('Helper retry needs a completed rollback')
    runtime = home / '.codex'
    native_only = set(read_json(payload / MACHINE_POLICY).get('native_only_projects', []))
    for name, restored in result['after'].items():
        if Path(name).name != name or name in {'.', '..'}:
            raise ValueError('Invalid target in the pinned rollback receipt')
        current = describe(runtime / name)
        if name == 'config.toml' and current.get('sha256') != hashlib.sha256(config).hexdigest():
            raise ValueError('Pinned live configuration changed during rollback verification')
        if current == restored:
            continue
        if (name != 'config.toml' or current['kind'] != 'file'
                or current['mode'] != restored['mode'] or current['device'] != restored['device']):
            raise ValueError('Live target differs from the pinned rollback receipt: ' + name)
        baseline = SCOPE.read_regular(state / 'backups/config.toml')
        if hashlib.sha256(baseline).hexdigest() != plan['before'][name]['sha256']:
            raise ValueError('Pinned rollback configuration backup changed')
        old = tomllib.loads(baseline.decode())
        live = tomllib.loads(config.decode())
        old_projects = old.pop('projects', {})
        live_projects = live.pop('projects', {})
        compat = module('retry_project_trust', ROOT / 'codex/scripts/desktop_compatibility.py')
        if (not compat.equal(old, live) or type(old_projects) is not dict or type(live_projects) is not dict
                or any(not compat.equal(value, live_projects.get(key)) for key, value in old_projects.items())):
            raise ValueError('Only new project trust records may follow helper rollback')
        new_projects = live_projects.keys() - old_projects.keys()
        if not new_projects:
            raise ValueError('Config identity changed without new project trust records')
        for key in new_projects:
            path = Path(key)
            if (not path.is_absolute() or '..' in path.parts or path.as_posix() != key
                    or live_projects[key] not in ({'trust_level': 'trusted'}, {'trust_level': 'untrusted'})):
                raise ValueError('Invalid project trust record added after helper rollback')
            if live_projects[key] == {'trust_level': 'trusted'}:
                native_only.add(key)
    return native_only


def verify_preserved_aikido(config, home, toolchain):
    servers = config.get('mcp_servers', {})
    aikido = servers.get('aikido') if isinstance(servers, dict) else None
    command = aikido.get('command') if isinstance(aikido, dict) else None
    if not isinstance(command, str) or not Path(command).is_absolute():
        return
    path = Path(command).resolve()
    if not path.is_relative_to(home) or path.parts[-4:] != ('payload', 'codex', 'scripts', 'aikido-mcp.sh'):
        return
    if not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError('Preserved helper Aikido launcher must be executable')
    if read_json(path.with_name('.hook-toolchain.json')) != toolchain:
        raise ValueError('Preserved helper Aikido launcher requires its selected hook toolchain')


def checked_helper_overlay(home, mode, pins, *, backed_up_reference=None):
    keys = {'plan_sha256', 'result_sha256', 'config_sha256', 'bindings_sha256'}
    if (type(pins) is not dict or set(pins) - {'rollback'} != keys | {'devices', 'retire_legacy_notifier'}
            or any(type(pins[key]) is not str or not re.fullmatch('[0-9a-f]{64}', pins[key])
                   for key in keys)):
        raise ValueError('Helper adoption requires four exact SHA-256 pins')
    devices = pins['devices']
    if (type(devices) is not dict or set(devices) != {'recorded', 'observed'}
            or any(type(value) is not int or value <= 0 for value in devices.values())):
        raise ValueError('Helper adoption requires the reviewed device identities')
    runtime = home / '.codex'
    if (runtime / 'hooks.json').is_symlink():
        raise ValueError('Helper adoption requires a regular or absent runtime hooks.json')
    reference = (SCOPE.read_regular(runtime / '.dots-package.json')
                 if backed_up_reference is None else backed_up_reference)
    selected = json.loads(reference, object_pairs_hook=SCOPE.unique)
    if (type(selected) is not dict or set(selected) != {'schema_version', 'state_dir'}
            or type(selected['schema_version']) is not int or selected['schema_version'] != 1):
        raise ValueError('Invalid helper package reference')
    state = SCOPE.physical(Path(selected['state_dir']))
    if state == home or not state.is_relative_to(home) or state.is_relative_to(runtime):
        raise ValueError('Helper state leaves its private boundary')
    evidence = {}
    for kind in ('plan', 'result'):
        raw = SCOPE.read_regular(state / f'helper-{kind}.json')
        if hashlib.sha256(raw).hexdigest() != pins[kind + '_sha256']:
            raise ValueError('Pinned helper evidence changed')
        evidence[kind] = json.loads(raw, object_pairs_hook=SCOPE.unique)
    plan = evidence['plan']
    if (plan['schema_version'] != HELPER_SCHEMA or plan['mode'] != mode
            or plan['home'] != str(home) or plan['state_dir'] != str(state)
            or os.path.lexists(state / 'rename-modes.json')
            or (state / 'helper-plan.json').stat().st_mode & 0o222
            or evidence['result'] != {'schema_version': HELPER_SCHEMA, 'status': 'helper_updated',
                'normal_installation_lifecycle': 'blocked_helper_overlay',
                'full_runtime_acceptance': False, 'policy_drift': 'not_accepted'}):
        raise ValueError('A completed helper overlay is required')
    marker = sealed_state(state, home, package_digest=plan['package_sha256'], marker_digest=plan['marker_sha256'])
    if marker['mode'] != mode or reference != SCOPE.read_regular(state / 'payload/codex/.runtime-source.json'):
        raise ValueError('Helper runtime reference differs from its sealed package')
    capsule = state / 'recovery/source'
    inventory = SCOPE.fingerprint(capsule)
    if (not inventory or inventory != plan['capsule_files']
            or capsule.stat().st_mode & 0o222 or any(row['mode'] & 0o222 for row in inventory)
            or any(row['mode'] & 0o222 for row in SCOPE.directory_modes(capsule))):
        raise ValueError('Helper recovery capsule changed or is not sealed')
    if set(plan['pairs']) != {'scripts', 'reference'}:
        raise ValueError('Invalid helper publication inventory')
    targets = plan['other_targets']
    if set(targets) != set(marker['before']) - {'scripts', '.dots-package.json'}:
        raise ValueError('Helper managed inventory differs from its sealed package')
    check_helper_inodes = backed_up_reference is None and 'rollback' not in pins
    raw = None
    if backed_up_reference is None:
        raw = SCOPE.read_regular(runtime / 'config.toml')
        if (hashlib.sha256(raw).hexdigest() != pins['config_sha256']
                or (runtime / 'config.toml').lstat().st_dev != devices['observed']):
            raise ValueError('Pinned live configuration changed')
    native_only = []
    if backed_up_reference is None and 'rollback' in pins:
        helper_targets = targets | {'scripts': plan['pairs']['scripts']['new'],
                                    '.dots-package.json': plan['pairs']['reference']['new']}
        native_only = verify_helper_rollback(home, mode, pins, reference, helper_targets, raw)
    for name, leaf in (('scripts', 'scripts'), ('reference', '.dots-package.json')):
        pair = plan['pairs'][name]
        if (set(pair) != {'new', 'old'}
                or (check_helper_inodes and not helper_record_matches(runtime / leaf, pair['new'], devices))
                or not helper_record_matches(state / '.copy-helper' / name, pair['old'], devices)):
            raise ValueError('Helper publication or parked original changed: ' + name)
    for name, record in targets.items():
        if Path(name).name != name or name in {'.', '..'}:
            raise ValueError('Invalid helper managed target')
        if (check_helper_inodes and name != 'config.toml'
                and not helper_record_matches(runtime / name, record, devices)):
            raise ValueError('Helper managed target changed: ' + name)
    if marker['retained'] != plan['retained']:
        raise ValueError('Helper retained inventory differs from its sealed package')
    for name, record in marker['retained'].items():
        if name not in {'automations', 'usage-data', 'browser', 'pets'}:
            raise ValueError('Invalid retained helper target')
        path = runtime / name
        current = ({'type': 'symlink', 'target': os.readlink(path)} if path.is_symlink() else
                   {'type': 'directory' if path.is_dir() else 'absent' if not path.exists() else 'conflict'})
        if current != record:
            raise ValueError('Retained resource changed: ' + name)
    if backed_up_reference is not None:
        return None
    if os.path.lexists(runtime / 'AGENTS.override.md'):
        raise ValueError('Global instruction override needs review before adoption')
    observed = tomllib.loads(raw.decode())
    if 'rollback' not in pins:
        baseline = tomllib.loads(SCOPE.read_regular(state / 'payload/codex/config.toml').decode())
        old_projects = baseline.get('projects', {})
        projects = observed.get('projects', {})
        if any(not isinstance(table, dict) or any(not isinstance(row, dict) for row in table.values())
               for table in (projects, old_projects)):
            raise ValueError('Invalid helper project trust table')
        native_only = [name for name, record in projects.items()
                       if record.get('trust_level') == 'trusted'
                       and old_projects.get(name, {}).get('trust_level') != 'trusted']
    verify_preserved_aikido(observed, home, hook_toolchain_snapshot())
    notifier = observed.get('notify')
    retired = (type(notifier) is list and len(notifier) == 2
               and all(type(part) is str for part in notifier)
               and Path(notifier[0]).is_absolute() and Path(notifier[0]).name == 'SkyComputerUseClient')
    if (type(pins['retire_legacy_notifier']) is not bool or pins['retire_legacy_notifier'] != retired
            or 'notify' in observed and not retired):
        raise ValueError('Notifier needs an explicitly reviewed retirement or separate preservation route')
    if 'state' in observed.get('hooks', {}):
        raise ValueError('Helper adoption requires separate native hook consent evidence')
    return observed, native_only


LOCAL_PACKAGE_BINDINGS = {
    'value_0002': 'instructions/compact-prompt.md',
    'value_0070': 'scripts/aikido-mcp.sh',
    'value_0134': 'model-catalogs/oss-local-qwen35.json',
    'value_0137': 'model-catalogs/oss-security-h4rithd-coder.json',
    'value_0142': 'model-catalogs/oss-inspect-gemma4-12b-mlx.json',
}


def installed_machine_policy(home, *, verified_reference=None):
    reference = home / '.codex/.dots-package.json'
    if not os.path.lexists(reference):
        if verified_reference is not None:
            raise ValueError('Previous installation reference disappeared during preparation')
        return None
    raw = SCOPE.read_regular(reference)
    if verified_reference is not None and raw != verified_reference:
        raise ValueError('Previous installation reference changed during preparation')
    state = SCOPE.physical(Path(json.loads(raw, object_pairs_hook=SCOPE.unique)['state_dir']))
    if state == home or not state.is_relative_to(home) or state.is_relative_to(home / '.codex'):
        raise ValueError('Installation-local policy state leaves its private boundary')
    plan_raw = SCOPE.read_regular(state / 'plan.json')
    previous = json.loads(plan_raw, object_pairs_hook=SCOPE.unique)
    marker = sealed_state(state, home, package_digest=previous['package_digest'])
    files = {row['path']: row['sha256'] for row in marker['files']}
    if MACHINE_POLICY not in files:
        return None

    def read_pinned(name, limit=None):
        raw = SCOPE.read_regular(state / 'payload' / name, limit)
        if hashlib.sha256(raw).hexdigest() != files[name]:
            raise ValueError(f'Predecessor package changed during policy read: {name}')
        return raw

    predecessor = {'reference_sha256': hashlib.sha256(raw).hexdigest(),
                   'plan_sha256': hashlib.sha256(plan_raw).hexdigest()}
    policy = json.loads(read_pinned(MACHINE_POLICY, 2 * 1024 * 1024), object_pairs_hook=SCOPE.unique) | {'predecessor': predecessor}
    return policy, tomllib.loads(read_pinned('codex/config.toml').decode())


def verify_machine_predecessor(home, context, *, backed_up_reference=None):
    path = ROOT / MACHINE_POLICY
    if not path.exists():
        return
    predecessor = read_json(path)['predecessor']
    if predecessor is None:
        if not (ROOT / HELPER_ADOPTION).exists():
            raise ValueError('Installation-local policy lacks a predecessor')
        return
    reference = (SCOPE.read_regular(home / '.codex/.dots-package.json')
                 if backed_up_reference is None else backed_up_reference)
    if (hashlib.sha256(reference).hexdigest() != predecessor['reference_sha256']
            or context['before']['.dots-package.json']['sha256'] != predecessor['reference_sha256']):
        raise ValueError('Installation-local policy predecessor reference changed')
    state = SCOPE.physical(Path(json.loads(reference, object_pairs_hook=SCOPE.unique)['state_dir']))
    if state == home or not state.is_relative_to(home) or state.is_relative_to(home / '.codex'):
        raise ValueError('Installation-local policy predecessor leaves its private boundary')
    raw = SCOPE.read_regular(state / 'plan.json')
    if hashlib.sha256(raw).hexdigest() != predecessor['plan_sha256']:
        raise ValueError('Installation-local policy predecessor plan changed')
    sealed_state(state, home, package_digest=json.loads(raw, object_pairs_hook=SCOPE.unique)['package_digest'])


def verify_managed_backup(state, name, before):
    if before['kind'] == 'file' or before['kind'] == 'directory' and 'files' in before:
        if semantic(describe(state / 'backups' / name)) != semantic(before):
            raise ValueError('Managed rollback backup changed: ' + name)


def validate_rollback_predecessor(state, plan):
    adoption_path = ROOT / FIRST_ADOPTION
    adoption = read_json(adoption_path)['proof'] if adoption_path.exists() else {}
    managed = 'previous_plan_sha256' in adoption
    if not managed and not (ROOT / MACHINE_POLICY).exists():
        return
    raw = SCOPE.read_regular(state / 'backups/.dots-package.json')
    if hashlib.sha256(raw).hexdigest() != plan['before']['.dots-package.json']['sha256']:
        raise ValueError('Installation-local predecessor reference backup changed')
    home = Path(plan['home'])
    context = SCOPE.context()
    if managed:
        managed_adoption_predecessor(home, adoption, backed_up_reference=raw)
    elif (ROOT / HELPER_ADOPTION).exists():
        checked_helper_overlay(home, context['mode'], read_json(ROOT / HELPER_ADOPTION),
                               backed_up_reference=raw)
    else:
        verify_machine_predecessor(home, context, backed_up_reference=raw)


def relocate_package_bindings(bindings, home, payload):
    for key, name in LOCAL_PACKAGE_BINDINGS.items():
        current = Path(bindings[key])
        suffix = Path('payload/codex') / name
        if (not current.is_relative_to(home) or '..' in current.parts
                or current.parts[-len(suffix.parts):] != suffix.parts
                or not (payload / 'codex' / name).is_file()):
            raise ValueError('Reviewed package resource binding differs: ' + key)
        bindings[key] = str(payload / 'codex' / name)


def preserve_existing_helper_projects(policy, previous_projects, additions):
    # Native trust for a parent must not revoke existing helper access below it.
    excluded = set(policy.get('native_only_projects', []))
    preserved = copy.deepcopy(policy.get('native_only_project_exceptions', {}))
    for name in additions:
        parent = Path(name)
        children = []
        for root in SCOPE.trusted_project_roots({'projects': previous_projects}):
            resolved = root.resolve()
            if root == parent or not SCOPE.path_under_native_only_root(root, resolved, (parent,)):
                continue
            exclusions = SCOPE.native_only_exclusions(excluded, preserved, requested=root, resolved=resolved)
            if SCOPE.path_under_native_only_root(root, resolved, exclusions):
                continue
            if root != resolved or not root.is_relative_to(parent):
                raise ValueError('Reviewed parent trust would change helper access through an existing project alias')
            children.append(str(root))
        if children:
            preserved[name] = sorted(children)
    if preserved:
        policy['native_only_project_exceptions'] = preserved


def add_reviewed_native_projects(policy, previous_projects, additions):
    preserve_existing_helper_projects(policy, previous_projects, additions)
    policy['native_only_projects'] = sorted(set(policy.get('native_only_projects', [])) | set(additions))


def case_variant_of_trusted_project(path, existing, projects):
    return (path != existing and str(path).casefold() == str(existing).casefold()
            and projects.get(str(existing)) == {'trust_level': 'trusted'}
            and SCOPE.physical(path).samefile(SCOPE.physical(existing)))


def newly_admitted_projects(review, previous_projects):
    additions = review['additional_projects']
    if not review.get('studio', {}).get('reconcile_shared_defaults'):
        return additions
    return [name for name in additions if not any(
        case_variant_of_trusted_project(Path(name), Path(existing), previous_projects)
        for existing in previous_projects)]


def selected_machine_policy(generated, template, observed, previous, approved,
                            project_review=None, native_only=(), *, desktop_review=None, aikido_launcher=None):
    compat = module('local_installation_policy', ROOT / 'codex/scripts/desktop_compatibility.py')
    upstream = {key: hashlib.sha256(json.dumps(template[key], sort_keys=True).encode()).hexdigest()
                for key in LOCAL_POLICY_TABLES}
    if observed is not None:
        desktop = []
        for path in LOCAL_DESKTOP_PATHS:
            value = compat.get(observed, path)
            if value['present']:
                compat.validate_desktop_change(path, value)
                desktop.append({'path': list(path), 'after': value})
        policy = {'schema_version': 1, 'upstream': upstream, 'desktop': desktop, 'predecessor': None}
        expected = {name: observed.get(name, {}) for name in LOCAL_POLICY_TABLES}
    else:
        policy, old = previous
        if policy['upstream'] != upstream:
            raise ValueError('Reviewed source changed controls for preserved MCP or project trust policy')
        expected = {name: copy.deepcopy(old.get(name, {})) for name in LOCAL_POLICY_TABLES}
        desktop = {tuple(row['path']): row for row in policy['desktop']}
        if desktop_review:
            studio = project_review is not None and 'studio' in project_review
            paths = LOCAL_DESKTOP_PATHS + (STUDIO_DESKTOP_PATHS if studio else ())
            baseline_paths = studio_baseline_preferences(compat)
            for row in desktop_review['changes']:
                path = tuple(row['path'])
                if (path in paths or (path in baseline_paths and path in desktop)
                        or (studio and path in baseline_paths and 'before' in row)):
                    prior_row = desktop.get(path, {})
                    desktop[path] = {'path': row['path'], 'after': row['after']}
                    if path in baseline_paths:
                        # A prior approval can become canonical before the next review.
                        anchor = compat.get(old, path)
                        if not compat.equal(anchor, prior_row.get('after')):
                            anchor = prior_row.get('before', row.get('before', anchor))
                        desktop[path]['before'] = anchor
            policy['desktop'] = list(desktop.values())
        node_repl = desktop.get(('mcp_servers', 'node_repl'))
        if node_repl:
            if node_repl['after']['present']:
                expected['mcp_servers']['node_repl'] = node_repl['after']['value']
            else:
                expected['mcp_servers'].pop('node_repl', None)
    policy.pop('project_review', None)
    if 'braid_retirement' in policy and desktop_review and 'observed' in desktop_review:
        policy['braid_retirement'] = reviewed_retirement_state(policy['braid_retirement'], desktop_review, compat)
    if native_only:
        policy['native_only_projects'] = sorted(native_only)
    if project_review is not None:
        additions = project_review['additional_projects']
        newly_admitted = newly_admitted_projects(project_review, expected['projects'])
        add_reviewed_native_projects(policy, expected['projects'], newly_admitted)
        expected['projects'].update({name: {'trust_level': 'trusted'} for name in additions})
        policy['project_review'] = project_review
        for key in ('create_readiness_project', 'body_repair_project', 'hosted_readiness_project', 'hook_event_directory'):
            if key in project_review:
                policy[key] = project_review[key]
        retirement = project_review.get('studio', {}).get('braid_retirement')
        if desktop_review and 'retained_hook_state' in desktop_review:
            policy['braid_retirement']['hooks_state'] = desktop_review['retained_hook_state']
        if retirement is not None:
            policy['braid_retirement'] = retirement
    if (type(approved) is not dict or set(approved) != set(LOCAL_POLICY_TABLES)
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


def machine_desktop_review():
    path = ROOT / MACHINE_POLICY
    if not path.exists():
        return None
    policy = read_json(path)
    if (type(policy) is not dict or set(policy) - {'instruction_update', 'project_review', 'native_only_projects',
                                      'native_only_project_exceptions', 'braid_retirement',
                                      'create_readiness_project', 'body_repair_project',
                                      'hosted_readiness_project', 'hook_event_directory'} != {'schema_version', 'upstream', 'desktop', 'predecessor'}
            or type(policy['schema_version']) is not int or policy['schema_version'] != 1
            or type(policy['desktop']) is not list):
        raise ValueError('Invalid installation-local policy')
    compat = module('local_desktop_validation', ROOT / 'codex/scripts/desktop_compatibility.py')
    canonical = tomllib.loads(SCOPE.read_regular(ROOT / 'codex/config.toml').decode())
    rows = {}
    baseline_paths = studio_baseline_preferences(compat)
    for row in policy['desktop']:
        key = tuple(row['path'])
        fields = {'path', 'after', 'before'} if key in baseline_paths else {'path', 'after'}
        if set(row) != fields or key not in LOCAL_DESKTOP_PATHS + baseline_paths or key in rows:
            raise ValueError('Unexpected preserved Desktop setting')
        compat.validate_desktop_change(key, row['after'])
        before = row.get('before', compat.get(canonical, key))
        if key in baseline_paths:
            if (type(before) is not dict or type(before.get('present')) is not bool
                    or set(before) != ({'present', 'value'} if before['present'] else {'present'})):
                raise ValueError('Invalid Studio Desktop policy baseline')
            compat.validate_desktop_change(key, before)
        if key[0] == 'plugins' and key[1] in LOCAL_DESKTOP_PLUGINS and row['after']['present']:
            value = row['after']['value']
            if type(value) is not dict or type(value.get('enabled')) is not bool:
                raise ValueError('Desktop-owned plugin registration needs an explicit enabled boolean')
        rows[key] = dict(row, before=before)
    return {'state_dir': str(ROOT.parent), 'changes': list(rows.values())}


def reviewed_native_hook_changes(previous, observed, changes, compat, home):
    old_states = previous.get('hooks', {}).get('state', {})
    new_states = observed.get('hooks', {}).get('state', {})
    if not old_states and (compat.get(observed, ('hooks', 'state'))['present']
                           or ('hooks', 'state') in changes):
        compat.validate_native_consent(new_states, str(Path(home) / '.codex/hooks.json'))
        changes = {path: row for path, row in changes.items() if path[:2] != ('hooks', 'state')}
        changes[('hooks', 'state')] = {'path': ['hooks', 'state'],
            'before': compat.get(previous, ('hooks', 'state')),
            'after': compat.get(observed, ('hooks', 'state'))}
    elif (compat.consent_removals(old_states, new_states) and ('hooks', 'state') in changes):
        return changes
    elif old_states.keys() != new_states.keys():
        raise ValueError('Reviewed hook identities changed')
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


def first_adoption_review():
    path = ROOT / FIRST_ADOPTION
    return read_json(path)['review'] if path.exists() else None


def effective_previous_review():
    review = packaged_previous_review()
    if review:
        compat = module('effective_desktop', ROOT / 'codex/scripts/desktop_compatibility.py')
        old_prefix = str(Path(review['state_dir']) / 'payload') + '/'
        new_prefix = str(ROOT) + '/'
        rows = copy.deepcopy(review['changes'])
        for row in rows:
            path = row['path']
            if path[:2] == ['hooks', 'state'] and len(path) >= 3:
                path[2] = rebase_hook_identity(path[2], old_prefix, new_prefix)
        review = dict(review, canonical=rebase_reviewed_hook_keys(review['canonical'], review),
                      observed=rebase_reviewed_hook_keys(review['observed'], review), changes=rows)
        previous = tomllib.loads(review['canonical'])
        observed = tomllib.loads(review['observed'])
        changes = {tuple(row['path']): row for row in review['changes']}
        # A follow-up review can have no new delta even though earlier
        # generations already carried independently approved registrations.
        # Preserve their accepted effective values AND absences, using only
        # the existing finite Desktop slot contract. Themes/archive remain
        # canonical choices handled by their existing transition rules.
        for path in compat.PATHS:
            if path in THEME_PATHS or path == ('desktop', 'autoArchiveAfterDays'):
                continue
            value = compat.get(observed, path)
            compat.validate_desktop_change(path, value)
            changes[path] = {'path': list(path), 'before': compat.get(previous, path), 'after': value}
        retirement_rows = retired_studio_rows()
        if retirement_rows:
            # The retirement state is already bound by the sealed policy and
            # any accepted revocation. Do not feed the plugin row into native
            # user-hook admission or restore it through an earlier review.
            if not compat.equal(compat.get(observed, ('hooks', 'state')), retirement_rows[0]['after']):
                raise ValueError('Desktop review differs from pinned Studio hook consent')
            changes = {path: row for path, row in changes.items() if path[:2] != ('hooks', 'state')}
        else:
            changes = reviewed_native_hook_changes(previous, observed, changes, compat, review['home'])
        review = dict(review, changes=list(changes.values()))
    if review and policy_transition():
        review = dict(review, changes=[row for row in review['changes'] if tuple(row['path']) not in THEME_PATHS | TRANSITION_PRESERVED_PATHS | {('desktop', 'autoArchiveAfterDays')}])
    local = machine_desktop_review()
    if review and local and read_json(ROOT / MACHINE_POLICY).get('instruction_update') is True:
        compat = module('instruction_prompt_review', ROOT / 'codex/scripts/desktop_compatibility.py')
        review = dict(review, changes=[
            row for row in review['changes']
            if not (tuple(row['path']) in INSTRUCTION_PROMPTS and compat.equal(row['before'], row['after']))])

    if local and review:
        compat = module('merge_desktop_reviews', ROOT / 'codex/scripts/desktop_compatibility.py')
        changes = {tuple(row['path']): row for row in review['changes']}
        for row in local['changes']:
            path = tuple(row['path'])
            if path in changes and not compat.equal(changes[path]['after'], row['after']):
                raise ValueError('Desktop review differs from preserved installation-local policy')
            changes[path] = row
        return dict(review, changes=list(changes.values()))
    return review or local or first_adoption_review()


def reviewed_plugin_validation_text(text, review):
    """Exclude only exact pinned Desktop plugin tables from automatic policy."""
    if not review:
        return text
    compat = module('reviewed_plugin_values', ROOT / 'codex/scripts/desktop_compatibility.py')
    parsed = tomllib.loads(text)
    changes = []
    for row in review['changes']:
        path = tuple(row['path'])
        if len(path) != 2 or path[0] != 'plugins' or path[1] not in LOCAL_DESKTOP_PLUGINS:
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
    path = ROOT / MACHINE_POLICY
    proof = read_json(path).get('braid_retirement') if path.exists() else None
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


def update_desktop_text(canonical, original):
    import tomllib
    repair = module('update_policy', ROOT / 'codex/scripts/repair-runtime-config-drift.py')
    review = effective_previous_review()
    validation_original = reviewed_plugin_validation_text(original, review)
    retirement_rows = retired_studio_rows()
    if retirement_rows:
        compat = module('retired_studio_config', ROOT / 'codex/scripts/desktop_compatibility.py')
        validation_original = normalize_retired_studio(validation_original, retirement_rows, compat)
    state_path = ('hooks', 'state')
    if review and any(tuple(row['path'][:2]) == state_path for row in review['changes']):
        compat = module('native_consent_update', ROOT / 'codex/scripts/desktop_compatibility.py')
        approved = tomllib.loads(review['observed'])
        observed = tomllib.loads(rebase_reviewed_hook_keys(original, review))
        actual = compat.get(observed, state_path)
        if ((not actual['present'] and compat.get(approved, state_path)['present'])
                or actual['present'] and type(actual['value']) is not dict):
            raise ValueError('Native hook consent disappeared after its pinned review')
        preserved = preserve_hook_disables(approved, observed)
        if not compat.equal(compat.get(preserved, state_path), actual):
            raise ValueError('Native hook consent changed after its pinned review')
        # The canonical renderer rejects all runtime consent. Pass it a copy
        # without verified state, then restore the reviewed rows below.
        validation_original = compat.overlay(validation_original,
            [{'path': list(state_path), 'after': {'present': False}}])
    merged, error = repair._canonical_with_desktop_plugins(canonical, validation_original)
    if merged is None:
        raise ValueError('Unsupported Desktop state: ' + str(error))
    if review:
        compat = module('update_desktop', ROOT / 'codex/scripts/desktop_compatibility.py')
        parsed = tomllib.loads(canonical)
        for row in review['changes']:
            path = tuple(row['path'])
            if len(path) == 2 and path[0] == 'plugins' and path[1] in LOCAL_DESKTOP_PLUGINS:
                continue
            if path[:2] == ('hooks', 'state') and len(path) >= 3:
                previous = tomllib.loads(review['canonical'])
                old = previous.get('hooks', {}).get('state', {}).get(path[2])
                new = parsed.get('hooks', {}).get('state', {}).get(path[2])
                if (not isinstance(old, dict) or not isinstance(new, dict)
                        or not compat.equal({k: v for k, v in old.items() if k != 'enabled'},
                                            {k: v for k, v in new.items() if k != 'enabled'})):
                    raise ValueError('New canonical hook trust differs from reviewed identity')
            value = compat.get(parsed, path)
            if not compat.equal(value, row['before']) and not compat.equal(value, row['after']):
                raise ValueError('New canonical policy conflicts with approved Desktop state')
        merged = compat.overlay(merged, review['changes'])
    transition = policy_transition()
    if transition:
        compat = module('transition_preferences', ROOT / 'codex/scripts/desktop_compatibility.py')
        observed_preferences = tomllib.loads(transition['observed_config'])
        selected = []
        for path in TRANSITION_PRESERVED_PATHS:
            value = compat.get(observed_preferences, path)
            compat.validate_desktop_change(path, value)
            selected.append({'path': list(path), 'after': value})
        merged = compat.overlay(merged, selected)
    if retirement_rows:
        merged = compat.overlay(merged, retirement_rows)
    active = {'state_dir': transition['previous']['state_dir']} if transition else review
    observed = tomllib.loads(rebase_reviewed_hook_keys(original, active) if active else original)
    disabled = {key: value for key, value in observed.get('hooks', {}).get('state', {}).items()
                if isinstance(value, dict) and value.get('enabled') is False}
    if disabled:
        compat = module('disabled_hook_values', ROOT / 'codex/scripts/desktop_compatibility.py')
        parsed = tomllib.loads(merged)
        observed_states = observed['hooks']['state']
        if len(disabled) == len(observed_states):
            # A generation may add or relocate hook identities. An operator
            # who disabled every hook must not acquire enabled replacements.
            preserved = copy.deepcopy(parsed)
            for value in preserved.get('hooks', {}).get('state', {}).values():
                value['enabled'] = False
            disabled = preserved.get('hooks', {}).get('state', {})
        else:
            preserved = preserve_hook_disables(parsed, observed)
        if not compat.equal(parsed, preserved):
            merged = compat.overlay(merged, [
                {'path': ['hooks', 'state', key, 'enabled'], 'after': {'present': True, 'value': False}}
                for key in disabled])
    return merged


def normalized_desktop_update(original, canonical):
    review = effective_previous_review()
    if not review:
        context = SCOPE.context()
        before = context['before']['config.toml']
        if before['kind'] != 'file':
            return original, None
        state = Path(context['state_dir'])
        backup = SCOPE.read_regular(state / 'backups/config.toml')
        if hashlib.sha256(backup).hexdigest() != before['sha256']:
            raise ValueError('Initial configuration backup changed')
        prepared = update_desktop_text(canonical, backup.decode())
        expected_states = tomllib.loads(prepared).get('hooks', {}).get('state', {})
        canonical_states = tomllib.loads(canonical).get('hooks', {}).get('state', {})
        paths = [('hooks', 'state', key, 'enabled') for key, value in expected_states.items()
                 if value.get('enabled') is False and canonical_states[key].get('enabled') is not False]
        if not paths:
            return original, None
        compat = module('initial_hook_preferences', ROOT / 'codex/scripts/desktop_compatibility.py')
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
    compat = module('normalize_desktop', ROOT / 'codex/scripts/desktop_compatibility.py')
    observed, policy = tomllib.loads(original), tomllib.loads(canonical)
    normalizers = []
    changes = [*review['changes'], *retired_studio_rows()]
    transition = policy_transition()
    if transition:
        # Repair must preserve the same pinned revocations as installation.
        # Derive them from the transition, never from mutable runtime flags.
        selected = tomllib.loads(update_desktop_text(canonical, transition['observed_config']))
        changes = [dict(row, after=compat.get(selected, ('hooks', 'state')))
                   if row['path'] == ['hooks', 'state'] else row for row in changes]
        for path in TRANSITION_PRESERVED_PATHS:
            changes.append({'path': list(path), 'after': compat.get(selected, path)})
        for identity, value in selected.get('hooks', {}).get('state', {}).items():
            path = ('hooks', 'state', identity, 'enabled')
            if value.get('enabled') is False:
                changes = [row for row in changes if tuple(row['path']) != path]
                changes.append({'path': ['hooks', 'state', identity, 'enabled'],
                                'after': {'present': True, 'value': False}})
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


def bundled_plugin_names(document):
    entries = document.get('plugins')
    if not isinstance(entries, list) or any(type(row) is not dict or type(row.get('name')) is not str
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', row['name']) for row in entries):
        raise ValueError('Invalid bundled catalog plugin inventory')
    names = {row['name'] for row in entries}
    if len(names) != len(entries):
        raise ValueError('Duplicate bundled catalog plugin')
    return names


def bundled_catalog_entries(root):
    entries = {}
    for path in (root, *root.rglob('*')):
        info = path.lstat()
        relative = path.relative_to(root).as_posix()
        entry = {'mode': stat.S_IMODE(info.st_mode)}
        if stat.S_ISREG(info.st_mode):
            entry['sha256'] = hashlib.sha256(SCOPE.read_regular(path)).hexdigest()
        elif not stat.S_ISDIR(info.st_mode):
            raise ValueError('Desktop marketplace contains a link or special file')
        entries[relative] = entry
    return entries


def verify_bundled_projection(signed, cache):
    manifest = '.agents/plugins/marketplace.json'
    before, after = (read_json(root / manifest) for root in (signed, cache))
    allowed, selected = bundled_plugin_names(before), bundled_plugin_names(after)
    omitted = allowed - selected
    if omitted - {'deep-research', 'plan'}:
        raise ValueError('Desktop cache omits an unreviewed signed plugin')
    filtered = [row for row in before['plugins'] if row['name'] in selected]
    if json.dumps(after, sort_keys=True) != json.dumps(before | {'plugins': filtered}, sort_keys=True):
        raise ValueError('Desktop cache changes signed marketplace plugin declarations')
    removed = {f'plugins/{name}' for name in omitted}
    expected, actual = (bundled_catalog_entries(root) for root in (signed, cache))
    prefixes = tuple(path + '/' for path in removed)
    expected = {path: row for path, row in expected.items() if path not in removed and not path.startswith(prefixes)}
    ignore_bundled_metadata(expected, actual, signed, cache, manifest)
    if actual != expected:
        raise ValueError('Desktop cache changes signed marketplace files or modes')


def ignore_bundled_metadata(expected, actual, signed, cache, manifest):
    if '.bundle-id' not in actual:
        expected.pop('.bundle-id', None)
    generated = actual.pop('.materialization-key', None)
    if generated is not None and ('sha256' not in generated or generated['mode'] & 0o111):
        raise ValueError('Desktop materialization metadata must be non-executable')
    if actual[manifest]['mode'] != expected[manifest]['mode']:
        raise ValueError('Desktop marketplace manifest mode differs from signed source')
    actual[manifest] = expected[manifest]
    visualize = 'plugins/visualize/.codex-plugin/plugin.json'
    if visualize in expected and visualize in actual and expected[visualize] != actual[visualize]:
        original, projected = (read_json(root / visualize) for root in (signed, cache))
        allowed = original | {'bundledContentVariant': 'live-disabled'}
        if (actual[visualize]['mode'] == expected[visualize]['mode']
                and json.dumps(projected, sort_keys=True) == json.dumps(allowed, sort_keys=True)):
            actual[visualize] = expected[visualize]


def verify_studio_bundled_catalog(home, revision):
    """Verify the pinned cache against the signed app or its filtered projection."""
    identity = module('studio_bundled_catalog', ROOT / 'codex/scripts/marketplace_identity.py')
    cache = home / NATIVE_BUNDLED_CATALOG
    before = identity.marketplace_tree_revision(SIGNED_BUNDLED_CATALOG)
    result = subprocess.run([
        '/usr/bin/codesign', '--verify', '--strict',
        '-R=anchor apple generic and certificate leaf[subject.OU] = "2DC432GLL2" and identifier "com.openai.codex"',
        SIGNED_BUNDLED_CATALOG.parents[3],
    ], capture_output=True, check=False, timeout=30)
    if result.returncode:
        raise ValueError('Studio bundled marketplace requires a verified signed ChatGPT app')
    cached = identity.verify_marketplace_revision(cache, revision)
    if before != revision:
        verify_bundled_projection(SIGNED_BUNDLED_CATALOG, cache)
    if identity.marketplace_tree_revision(SIGNED_BUNDLED_CATALOG) != before:
        raise ValueError('Signed Studio bundled catalog changed during verification')
    if identity.verify_marketplace_revision(cache, revision) != cached:
        raise ValueError('Desktop bundled marketplace changed during verification')


def manifest_identities(manifest):
    return {
        (re.sub(r'(?<!^)(?=[A-Z])', '_', event).lower(), group_index, hook_index):
        (group.get('matcher'), hook)
        for event, groups in manifest['hooks'].items() for group_index, group in enumerate(groups)
        for hook_index, hook in enumerate(group['hooks'])
    }


def validate_braid_retirement(home, sealed_manifest, proof, observed, compat):
    if type(proof) is not dict or set(proof) != {'hooks_state', 'notify'}:
        raise ValueError('Braid retirement requires exact hook state and notifier selections')
    active_source = str(home / '.codex/hooks.json')
    old = read_json(sealed_manifest)
    new = read_json(ROOT / 'codex/templates/hooks.json')
    publisher = module('retired_braid_contract', ROOT / 'codex/scripts/project-codex-hooks.py')
    old_ids, new_ids = manifest_identities(old), manifest_identities(new)
    if (len(old_ids) - len(new_ids) != 15 or publisher.without_braid(old, home=home) != new
            or any(old_ids.get(key) != value for key, value in new_ids.items())):
        raise ValueError('Retirement must remove only Braid and keep every core hook identity')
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
    if plugin_key in states:
        plugin = states[plugin_key]
        if (type(plugin) is not dict or set(plugin) != {'trusted_hash', 'trusted_content_hash'}
                or any(type(value) is not str or not re.fullmatch('sha256:[0-9a-f]{64}', value)
                       for value in plugin.values())):
            raise ValueError('Invalid existing Studio plugin hook consent')
    notifier = proof['notify']
    if (not compat.equal(observed.get('notify'), notifier)
            or type(notifier) is not list or len(notifier) != 2
            or type(notifier[0]) is not str or not Path(notifier[0]).is_absolute()
            or '..' in Path(notifier[0]).parts or Path(notifier[0]).name != 'SkyComputerUseClient'
            or notifier[1] != 'turn-ended'):
        raise ValueError('Studio retirement must retain the exact existing notifier')


def studio_reviewed_hook_toggles(home, installed, observed, retirement, compat, predecessor):
    path = ('hooks', 'state')
    before = compat.get(installed, path)
    after = compat.get(observed, path)
    if not compat.equal(before, retirement_state_value(retirement)):
        raise ValueError('Studio trust review must start from the pinned hook consent')
    if compat.equal(before, after):
        return after
    old, new = before.get('value'), after.get('value')
    if compat.consent_removals(old, new):
        return after
    if type(old) is not dict or type(new) is not dict or old.keys() != new.keys():
        raise ValueError('Studio trust review cannot add or remove hook consent')
    previous_hooks = manifest_identities(predecessor)
    candidate_hooks = manifest_identities(read_json(ROOT / 'codex/templates/hooks.json'))
    source = str(home / '.codex/hooks.json')
    active = {f'{prefix}{source}:{identity[0]}:{identity[1]}:{identity[2]}'
              for identity, definition in previous_hooks.items() if candidate_hooks.get(identity) == definition
              for prefix in ('', 'user:')}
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
    return after


def studio_shared_defaults(root):
    packaged = root / PACKAGED_PUBLIC_CONFIG
    return tomllib.loads(SCOPE.read_regular(packaged if packaged.is_file() else root / PUBLIC_CONFIG).decode())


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
    for path in STUDIO_SHARED_PATHS:
        compat.put(observed, path, compat.get(expected, path))


def studio_config_delta(expected, observed, studio, home, *, mode, retired=False):
    """Validate the exact, bounded Desktop half of a combined trust review."""
    if (type(studio) is not dict or set(studio) - {'braid_retirement', 'reconcile_shared_defaults'} != {
            'desktop_paths', 'catalogs', 'retire_legacy_notifier'}
            or type(studio['retire_legacy_notifier']) is not bool
            or type(studio.get('reconcile_shared_defaults', False)) is not bool
            or type(studio['desktop_paths']) is not list):
        raise ValueError('Invalid Studio combined review selection')
    compat = module('studio_desktop_delta', ROOT / 'codex/scripts/desktop_compatibility.py')
    normalized = copy.deepcopy(observed)
    if studio.get('reconcile_shared_defaults'):
        reconcile_studio_shared(expected, normalized, studio_shared_defaults(ROOT), compat)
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
        if ('notify' in expected or type(notifier) is not list or len(notifier) != 2
                or type(notifier[0]) is not str or not Path(notifier[0]).is_absolute()
                or '..' in Path(notifier[0]).parts or Path(notifier[0]).name != 'SkyComputerUseClient'
                or notifier[1] != 'turn-ended'):
            raise ValueError('Studio notifier does not match the reviewed retirement')
        del normalized['notify']
    catalogs = studio['catalogs']
    if type(catalogs) is not dict or set(catalogs) != set(STUDIO_CATALOGS):
        raise ValueError('Studio review requires both marketplace pins')
    for name, selection in catalogs.items():
        if (type(selection) is not dict or set(selection) != {'source', 'last_revision'}
                or type(selection['source']) is not str or type(selection['last_revision']) is not str):
            raise ValueError('Invalid Studio marketplace selection')
        source = Path(selection['source'])
        before = expected.get('marketplaces', {}).get(name)
        live = observed.get('marketplaces', {}).get(name)
        if (not source.is_absolute() or str(source) != selection['source'] or '..' in source.parts
                or type(before) is not dict or type(live) is not dict
                or not compat.equal({k: v for k, v in before.items() if k not in {'last_revision', 'last_updated'}},
                                    {k: v for k, v in live.items() if k not in {'last_revision', 'last_updated'}})
                or live.get('source_type') != 'local'):
            raise ValueError('Studio marketplace drift exceeds revision and timestamp metadata')
        if (name == 'openai-primary-runtime' and selection['source'] != live.get('source')
                or name == 'openai-bundled' and source != home / NATIVE_BUNDLED_CATALOG
                or mode == 'rehearsal' and not source.is_relative_to(home)):
            raise ValueError('Studio marketplace source differs from its admitted location')
        # Canonical preflight rehashes both selected trees before publication.
        if not re.fullmatch(r'sha256:[0-9a-f]{64}', selection['last_revision']):
            raise ValueError('Studio marketplace selection requires a SHA-256 content pin')
        normalized['marketplaces'][name] = before

    changes = []
    for path in STUDIO_DESKTOP_PATHS:
        before, live = compat.get(expected, path), compat.get(normalized, path)
        if compat.equal(before, live):
            continue
        if not live['present']:
            raise ValueError('Studio review cannot remove a preserved Desktop setting')
        compat.validate_desktop_change(path, live)
        if path == ('mcp_servers', 'node_repl'):
            old_repl, new_repl = before.get('value'), live['value']
            if (type(old_repl) is not dict or type(new_repl) is not dict
                    or not compat.equal({k: v for k, v in old_repl.items() if k != 'env'},
                                        {k: v for k, v in new_repl.items() if k != 'env'})):
                raise ValueError('Studio node_repl review admits only the existing launcher environment')
            old_env, new_env = old_repl.get('env'), new_repl.get('env')
            if (type(old_env) is not dict or type(new_env) is not dict or old_env.keys() != new_env.keys()
                    or any(type(value) is not str or k not in STUDIO_NODE_ENV and value != old_env[k]
                           for k, value in new_env.items())):
                raise ValueError('Studio node_repl review admits only the known Desktop environment values')
        if path[0] == 'plugins' and (type(live['value']) is not dict
                or set(live['value']) != {'enabled'} or type(live['value']['enabled']) is not bool):
            raise ValueError('Studio Computer History preference needs an explicit enabled boolean')
        changes.append({'path': list(path), 'after': live})
        compat.put(normalized, path, before)
    if ([row['path'] for row in changes] != studio['desktop_paths']
            or not compat.equal(expected, normalized)):
        raise ValueError('Studio config differs from the exact selected Desktop and trust changes')
    return changes


def validate_exact_readiness_project(home, value, projects, policy, *, label):
    if (type(value) is not dict or set(value) != {'path', 'repository'}
            or type(value['path']) is not str or type(value['repository']) is not str
            or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', value['repository'])
            or any(part in {'.', '..'} for part in value['repository'].split('/'))):
        raise ValueError(f'{label} requires one checkout path and GitHub repository')
    path = Path(value['path'])
    if (not path.is_absolute() or path == home or not path.is_relative_to(home)
            or path.is_relative_to(home / '.codex') or not path.is_dir()
            or str(SCOPE.physical(path)) != value['path'] or not SCOPE.physical(path / '.git').is_dir()):
        raise ValueError(f'{label} requires one canonical home Git checkout')
    trusted = SCOPE.trusted_project_roots({'projects': projects})
    excluded = SCOPE.native_only_exclusions(policy.get('native_only_projects', []),
        policy.get('native_only_project_exceptions', {}), requested=path, resolved=path)
    if (not any(path.is_relative_to(root) and path.is_relative_to(root.resolve()) and root != home
                for root in trusted) or not SCOPE.path_under_native_only_root(path, path, excluded)):
        raise ValueError(f'{label} requires an existing native-only trusted checkout')


def validate_hook_event_directory(data, value, projects, policy):
    home = Path(data['home'])
    if type(value) is not str:
        raise ValueError('Hook event review must name one canonical checkout')
    path = Path(value)
    if (not path.is_absolute() or path == home or not path.is_relative_to(home)
            or str(SCOPE.physical(path)) != value or not SCOPE.physical(path / '.git').is_dir()):
        raise ValueError('Hook event review must name one canonical checkout')
    SCOPE.require_workspace_event_path(path, data)
    SCOPE.trusted_project_event_stat(path)
    excluded = SCOPE.native_only_exclusions(policy.get('native_only_projects', []),
        policy.get('native_only_project_exceptions', {}), requested=path, resolved=path)
    if (path not in SCOPE.trusted_project_roots({'projects': projects})
            or not SCOPE.path_under_native_only_root(path, path, excluded)):
        raise ValueError('Hook event review requires an existing exact native-only trust entry')


def validate_aikido_migration(home, proof, plan, observed):
    migration = proof['aikido_launcher']
    keys = {'legacy_command', 'previous_toolchain_sha256', 'toolchain_sha256'}
    if (type(migration) is not dict or set(migration) != keys
            or any(type(value) is not str for value in migration.values())
            or proof['additional_projects'] or 'reviewed_source_tree' not in proof
            or {'studio', 'create_readiness_project', 'body_repair_project',
                'hosted_readiness_project', 'hook_event_directory'} & proof.keys()):
        raise ValueError('Aikido requires an isolated reviewed launcher migration')
    if migration['previous_toolchain_sha256'] != plan['hook_toolchain']['payload_sha256']:
        raise ValueError('Aikido migration predecessor toolchain changed')
    validate_legacy_aikido(home, observed.get('mcp_servers', {}).get('aikido'), migration['legacy_command'])


def validate_legacy_aikido(home, registration, command):
    if type(registration) is not dict or registration.get('command') != command:
        raise ValueError('Aikido migration requires the exact installed legacy command')
    canonical = home / 'Dev/configs/codex/scripts/aikido-mcp.sh'
    if (str(canonical).casefold() != command.casefold()
            or set(registration) - {'command', 'args', 'enabled', 'required', 'startup_timeout_sec'}
            or registration.get('args', []) != [] or registration.get('enabled', True) is not True):
        raise ValueError('Aikido registration is outside the supported legacy shape')


def verify_aikido_toolchain(review, toolchain, *, rollback=False):
    if review['toolchain_sha256'] != toolchain['payload_sha256']:
        raise ValueError('Aikido migration does not bind the selected toolchain')
    validator = ROOT / 'codex/scripts/validate-hook-toolchain.py'
    operation = '--aikido-rollback' if rollback else '--aikido-transition'
    result = subprocess.run(['/usr/bin/python3', '-I', '-S', '-B', str(validator), operation,
                             review['previous_toolchain_sha256'], review['toolchain_sha256']],
                            env=child_environment(), capture_output=True, timeout=90, check=False)
    if result.returncode:
        raise ValueError('Protected toolchain failed the Aikido-only inventory and provider checks')


def reviewed_project_config(home, state, reference, proof):
    pins = {'reference_sha256', 'plan_sha256', 'observed_config_sha256', 'bindings_sha256'}
    if (type(proof) is not dict
            or set(proof) - {'reviewed_source_tree', 'studio', 'create_readiness_project',
                             'body_repair_project', 'hosted_readiness_project', 'hook_event_directory',
                             'aikido_launcher'} != pins | {'baseline_config', 'additional_projects', 'source_revision'}
            or any(type(proof[key]) is not str or not re.fullmatch('[0-9a-f]{64}', proof[key]) for key in pins)
            or not git_object_id(proof['source_revision'])
            or 'reviewed_source_tree' in proof and not git_object_id(proof['reviewed_source_tree'])
            or 'studio' in proof and type(proof['studio']) is not dict
            or type(proof['baseline_config']) is not str
            or hashlib.sha256(reference).hexdigest() != proof['reference_sha256']):
        raise ValueError('Invalid reviewed project trust proof or changed package reference')
    additions = proof['additional_projects']
    if (type(additions) is not list
            or (not additions and not {'studio', 'create_readiness_project', 'body_repair_project',
                                       'hosted_readiness_project', 'hook_event_directory',
                                       'aikido_launcher'} & proof.keys())
            or any(type(name) is not str for name in additions)
            or len(additions) != len(set(additions))):
        raise ValueError('Reviewed project additions must be explicit and unique')
    private_runtime = home / '.codex'
    workspace_paths = []
    for name in additions:
        path = SCOPE.physical(Path(name))
        if (str(path) != name or not path.is_dir() or not path.is_relative_to(home)
                or path.samefile(home) or any(part.samefile(private_runtime) for part in (path, *path.parents))):
            raise ValueError('Reviewed project trust must name an existing canonical home workspace')
        workspace_paths.append(path)
    package = state / 'payload'
    marker = sealed_state(state, home)
    if not (package / MACHINE_POLICY).is_file():
        raise ValueError('Reviewed project trust requires an installation-local predecessor')
    plan = load_plan(state, proof['plan_sha256'], verified_context=marker, package_root=package)
    result = load_result(state, plan)
    baseline = proof['baseline_config'].encode()
    if hashlib.sha256(baseline).hexdigest() != plan['expected']['config.toml']['sha256']:
        raise ValueError('Reviewed project trust baseline differs from the sealed predecessor')
    observed = SCOPE.read_regular(home / '.codex/config.toml', 2 * 1024 * 1024)
    if hashlib.sha256(observed).hexdigest() != proof['observed_config_sha256']:
        raise ValueError('Reviewed project trust config changed')
    expected = tomllib.loads(baseline.decode())
    projects = expected.setdefault('projects', {})
    if not isinstance(projects, dict) or any(name in projects for name in additions):
        raise ValueError('Reviewed project trust cannot replace an existing entry')
    for key, label in (('create_readiness_project', 'Create readiness'), ('body_repair_project', 'Body repair'),
                       ('hosted_readiness_project', 'Hosted readiness')):
        if key in proof:
            validate_exact_readiness_project(home, proof[key], projects,
                                             read_json(package / MACHINE_POLICY), label=label)
    old_workspaces = [Path(name) for name in projects if Path(name).is_absolute() and Path(name).is_dir()]
    for path in workspace_paths:
        aliases = [existing for existing in old_workspaces if path.samefile(existing)]
        if aliases and not (proof.get('studio', {}).get('reconcile_shared_defaults') is True
                and all(case_variant_of_trusted_project(path, existing, projects) for existing in aliases)):
            raise ValueError('Reviewed project trust cannot replace or alias an existing entry')
        old_workspaces.append(path)
    if 'hook_event_directory' in proof:
        policy = read_json(package / MACHINE_POLICY)
        add_reviewed_native_projects(policy, projects, newly_admitted_projects(proof, projects))
        selected_projects = projects | {name: {'trust_level': 'trusted'} for name in additions}
        validate_hook_event_directory(marker, proof['hook_event_directory'], selected_projects, policy)
    projects.update({name: {'trust_level': 'trusted'} for name in additions})
    compat = module('reviewed_project_comparison', ROOT / 'codex/scripts/desktop_compatibility.py')
    observed_config = tomllib.loads(observed.decode())
    if 'aikido_launcher' in proof:
        validate_aikido_migration(home, proof, plan, observed_config)
    changes = []
    retained_hook_state = None
    if 'studio' in proof:
        studio = proof['studio']
        pinned = installed_machine_policy(home, verified_reference=reference)
        if pinned is None:
            raise ValueError('Studio trust review requires pinned installation-local policy')
        retirement = pinned[0].get('braid_retirement')
        if isinstance(studio, dict) and 'braid_retirement' in studio:
            if 'reviewed_source_tree' not in proof:
                raise ValueError('Braid retirement requires a separately reviewed replacement tree')
            validate_braid_retirement(home, package / 'codex/hooks/hooks.json',
                                      studio['braid_retirement'], observed_config, compat)
        elif retirement is not None:
            predecessor = read_json(package / 'codex/templates/hooks.json')
            retained_hook_state = studio_reviewed_hook_toggles(
                home, expected, observed_config, retirement, compat, predecessor)
        changes = studio_config_delta(expected, observed_config, studio, home, mode=marker['mode'],
                                      retired=retained_hook_state is not None)
    elif not compat.equal(expected, observed_config):
        raise ValueError('Runtime changes exceed the reviewed project additions')
    return plan, result, {'sha256': proof['observed_config_sha256'], 'size': len(observed)}, changes, retained_hook_state


def verify_previous(home, descriptor=None, *, project_review=None, include_config=False):
    """Refuse automatic promotion of changed runtime bytes into an update."""
    reference = home / '.codex/.dots-package.json'
    if not os.path.lexists(reference):
        if descriptor or project_review is not None:
            raise ValueError('Previous installation reference disappeared')
        return
    reference_bytes = SCOPE.read_regular(reference)
    data = json.loads(reference_bytes, object_pairs_hook=SCOPE.unique)
    if not isinstance(data, dict) or set(data) != {'schema_version', 'state_dir'} or data['schema_version'] != 1:
        raise ValueError('Invalid previous installation reference')
    previous = SCOPE.physical(Path(data['state_dir']))
    review = None
    if descriptor:
        if descriptor['state_dir'] != str(previous):
            raise ValueError('Previous installation reference changed')
        review, plan, result = load_previous_review(descriptor, home)
    if previous == home or not previous.is_relative_to(home) or previous.is_relative_to(home / '.codex'):
        raise ValueError('Previous installation state leaves its private boundary')
    if os.path.lexists(previous / HOOK_RELEASE_PLAN):
        raise ValueError('Roll back the active hook release with its plan digest before a full installation update')
    if project_review is not None:
        plan, result, reviewed_config, _, _ = reviewed_project_config(home, previous, reference_bytes, project_review)
    elif not descriptor:
        plan = read_json(previous / 'plan.json')
        result = read_json(previous / 'result.json')
    if (plan.get('home') != str(home) or result.get('status') != 'applied'
            or set(result.get('after', {})) != set(plan.get('expected', {}))):
        raise ValueError('Previous installation is incomplete')
    config_snapshot = None

    def read_config(path):
        nonlocal config_snapshot
        config_snapshot = SCOPE.read_regular(path)
        return config_snapshot

    for name, record in result['after'].items():
        if Path(name).name != name or name in {'.', '..'}:
            raise ValueError('Invalid previous managed path')
        expected = record
        if project_review is not None and name == 'config.toml':
            expected = record | reviewed_config
        elif review and name == 'config.toml':
            expected = dict(record, sha256=hashlib.sha256(review['observed'].encode()).hexdigest(),
                            size=len(review['observed'].encode()))
        path = home / '.codex' / name
        actual = (describe(path, read_file=read_config) if name == 'config.toml' and include_config
                  else describe(path))
        if not same(record, plan['expected'][name]) or semantic(actual) != semantic(expected):
            raise ValueError('Runtime drift must be reviewed before update')
    return (reference_bytes, config_snapshot) if include_config else reference_bytes


def git_output(root, *arguments, text=True, stdin=None):
    environment = child_environment()
    environment.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
                       GIT_NO_REPLACE_OBJECTS='1')
    return subprocess.run([system_executable('git'), '--no-replace-objects', '--no-optional-locks',
        '-c', 'core.fsmonitor=false', *arguments],
        cwd=root, env=environment, input=stdin, capture_output=True,
        text=text, check=True, timeout=15).stdout


def git_object_id(value):
    return (isinstance(value, str) and len(value) in {40, 64}
            and value == value.lower() and all(character in '0123456789abcdef' for character in value))


def source_blobs(root, rows):
    request = b''.join((row['git_object'] + '\n').encode('ascii') for row in rows)
    details = git_output(root, 'cat-file', '--batch-check', text=False, stdin=request).splitlines()
    if len(details) != len(rows):
        raise ValueError('Reviewed Git object inventory is incomplete')
    for row, detail in zip(rows, details):
        try:
            object_id, kind, encoded_size = detail.decode('ascii').split(' ')
            size = int(encoded_size)
        except (UnicodeDecodeError, ValueError) as error:
            raise ValueError('Reviewed Git object metadata is invalid') from error
        if (object_id != row['git_object'] or kind != 'blob'
                or size < 0 or size > 16 * 1024 * 1024):
            raise ValueError('Reviewed Git object changed or exceeds the source limit')
    output = git_output(root, 'cat-file', '--batch', text=False, stdin=request)
    blobs = []
    offset = 0
    for row in rows:
        header_end = output.find(b'\n', offset)
        if header_end < offset:
            raise ValueError('Reviewed Git object response is incomplete')
        try:
            object_id, kind, encoded_size = output[offset:header_end].decode('ascii').split(' ')
            size = int(encoded_size)
        except (UnicodeDecodeError, ValueError) as error:
            raise ValueError('Reviewed Git object response is invalid') from error
        content_end = header_end + 1 + size
        raw = output[header_end + 1:content_end]
        if (object_id != row['git_object'] or kind != 'blob'
                or size < 0 or size > 16 * 1024 * 1024 or len(raw) != size
                or output[content_end:content_end + 1] != b'\n'
                or ('sha256' in row and hashlib.sha256(raw).hexdigest() != row['sha256'])):
            raise ValueError('Reviewed Git object content changed')
        blobs.append(raw)
        offset = content_end + 1
    if offset != len(output):
        raise ValueError('Reviewed Git object response has trailing data')
    return blobs


def source_blob(root, row):
    return source_blobs(root, [row])[0]


def source_candidate(root, revision):
    """Bind preparation to one clean checkout and its immutable commit tree."""
    root = root.resolve()
    top = Path(git_output(root, 'rev-parse', '--show-toplevel').strip()).resolve()
    if top != root:
        raise ValueError('Installation source must be the Git worktree root')
    if not git_object_id(revision):
        raise ValueError('Source revision must be an exact full commit ID')
    commit = git_output(root, 'rev-parse', '--verify', f'{revision}^{{commit}}').strip()
    if commit != revision:
        raise ValueError('Source revision does not resolve to itself as a commit')
    head = git_output(root, 'rev-parse', '--verify', 'HEAD').strip()
    if head != commit:
        raise ValueError('Source revision must equal the checked-out HEAD')
    if git_output(root, 'status', '--porcelain=v1', '-z', '--untracked-files=all', text=False):
        raise ValueError('Source checkout must have no tracked or untracked changes')
    tree = git_output(root, 'rev-parse', '--verify', f'{commit}^{{tree}}').strip()
    if not git_object_id(tree) or len(tree) != len(commit):
        raise ValueError('Source tree did not resolve to a full object ID')
    output = git_output(root, 'ls-tree', '-rz', '--full-tree', tree, text=False)
    rows = []
    paths = set()
    for record in output.split(b'\0'):
        if not record:
            continue
        try:
            metadata, encoded = record.split(b'\t', 1)
            mode, kind, object_id = metadata.decode('ascii').split(' ')
            name = encoded.decode('utf-8')
        except (UnicodeDecodeError, ValueError) as error:
            raise ValueError('Source tree contains an invalid entry') from error
        if (mode not in {'100644', '100755'} or kind != 'blob' or not git_object_id(object_id)
                or len(object_id) != len(commit)
                or name.startswith('/') or any(part in {'', '.', '..'} for part in name.split('/'))
                or name in paths):
            raise ValueError('Source tree must contain unique regular repository paths')
        paths.add(name)
        row = {'path': name, 'git_object': object_id,
               'mode': 0o755 if mode == '100755' else 0o644}
        rows.append(row)
    rows.sort(key=lambda row: row['path'])
    if 'scripts/install-codex.py' not in paths:
        raise ValueError('Installation source is not in the reviewed public allowlist')
    rows = [row | {'sha256': hashlib.sha256(raw).hexdigest()}
            for row, raw in zip(rows, source_blobs(root, rows))]
    return {'root': str(root), 'revision': commit, 'tree': tree, 'files': rows}


@contextlib.contextmanager
def transition_inspector(state, package_digest, marker_digest, usage_repair=None):
    """Inspect an exactly pinned old package using the trusted current installer."""
    payload = state / 'payload'
    raw = SCOPE.read_regular(payload / 'codex/.deployment.json')
    marker = json.loads(raw, object_pairs_hook=SCOPE.unique)
    files = SCOPE.fingerprint(payload)
    if (hashlib.sha256(raw).hexdigest() != marker_digest or files != marker['files']
            or SCOPE.identity(files) != package_digest or marker['package_digest'] != package_digest
            or any(row['mode'] & 0o222 for row in files)):
        raise ValueError('Previous policy package or marker changed')
    inspector = module('policy_transition_source', ROOT / 'codex/scripts/install-codex.py')
    inspector.ROOT = payload
    inspector.SCOPE.ROOT = payload
    inspector.SCOPE.MARKER = payload / 'codex/.deployment.json'
    if usage_repair is not None:
        # Only this pinned historical inspection gets the explicit repair proof.
        # Running hooks keep normal context validation with no override.
        inspector.SCOPE.context = functools.partial(inspector.SCOPE.context,
                                                    retained_usage_repair=usage_repair)
    inspector.SCOPE.context()
    previous_scope = sys.modules.get('migration_scope')
    try:
        migration = module('policy_transition_scope', payload / 'codex/scripts/migration_scope.py')
        # Helper imports must use the same pinned, proof-bound inspection scope.
        # Loading an unbound second scope would reject the selected retained repair.
        migration._DEPLOYMENT_MODULE = inspector.SCOPE
        sys.modules['migration_scope'] = migration
        yield inspector
    finally:
        if previous_scope is None:
            sys.modules.pop('migration_scope', None)
        else:
            sys.modules['migration_scope'] = previous_scope


def preserve_hook_disables(expected, observed):
    """Carry operator revocation forward without granting new hook consent."""
    result = copy.deepcopy(expected)
    before = expected.get('hooks', {}).get('state', {})
    after = observed.get('hooks', {}).get('state', {})
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise ValueError('Hook identities changed during transition')
    for identity, value in after.items():
        original = before.get(identity)
        if identity not in before and isinstance(value, dict) and value.get('enabled') is not False:
            continue
        if value == original:
            continue
        if (not isinstance(value, dict) or not isinstance(original, dict)
                or value.get('enabled') is not False
                or {k: v for k, v in value.items() if k != 'enabled'}
                != {k: v for k, v in original.items() if k != 'enabled'}):
            raise ValueError('Only existing hook disable flags may change during transition')
        result['hooks']['state'][identity]['enabled'] = False
    return result


def validate_policy_transition(home, proof, canonical, *, check_runtime=True):
    """Accept only source-derived preference changes, never arbitrary runtime policy."""
    fields = {'schema_version', 'previous', 'canonical_sha256', 'bindings_sha256',
              'source_inventory_sha256', 'approved_projects', 'observed_config', 'next_state_dir'}
    previous_fields = {'state_dir', 'plan_digest', 'package_digest', 'marker_sha256',
                       'result_sha256', 'expected_config_sha256', 'observed_config_sha256', 'overlay'}
    if (not isinstance(proof, dict) or set(proof) - {'usage_directory_repair'} != fields or type(proof['schema_version']) is not int
            or proof['schema_version'] != 1 or not isinstance(proof['previous'], dict)
            or set(proof['previous']) != previous_fields or not isinstance(proof['observed_config'], str)
            or not isinstance(proof['approved_projects'], list) or len(proof['approved_projects']) < 4
            or any(not isinstance(path, str) or Path(path).anchor != '/' or '..' in Path(path).parts
                   or str(Path(path)) != path or Path(path).parent == Path(path)
                   for path in proof['approved_projects'])
            or len(set(proof['approved_projects'])) != len(proof['approved_projects'])):
        raise ValueError('Invalid canonical policy transition proof')
    previous = proof['previous']
    hashes = [proof[name] for name in ('canonical_sha256', 'bindings_sha256', 'source_inventory_sha256')]
    hashes.extend(previous[name] for name in ('plan_digest', 'package_digest', 'marker_sha256',
                                             'result_sha256', 'expected_config_sha256', 'observed_config_sha256'))
    if any(not isinstance(value, str) or len(value) != 64 or
           any(char not in '0123456789abcdef' for char in value) for value in hashes):
        raise ValueError('Canonical policy transition pins must be SHA-256 values')
    if (hashlib.sha256(canonical.encode()).hexdigest() != proof['canonical_sha256']
            or hashlib.sha256(proof['observed_config'].encode()).hexdigest() != previous['observed_config_sha256']):
        raise ValueError('Canonical policy transition configuration pin mismatch')
    inventory = (read_json(ROOT / 'codex/.public-source.json')
                 if (ROOT / 'codex/.deployment.json').exists() else public_files(ROOT))
    if SCOPE.identity(inventory) != proof['source_inventory_sha256']:
        raise ValueError('Canonical policy transition source changed')
    state = SCOPE.physical(Path(previous['state_dir']))
    if not state.is_relative_to(home) or state == home or state.is_relative_to(home / '.codex'):
        raise ValueError('Previous policy state leaves the target home')
    next_state = SCOPE.physical(Path(proof['next_state_dir']))
    if (next_state == state or not next_state.is_relative_to(home) or next_state == home
            or next_state.is_relative_to(home / '.codex')):
        raise ValueError('Next policy state leaves its private boundary')
    usage_repair = proof.get('usage_directory_repair')
    if usage_repair is not None and (
            usage_repair['previous_state'] != str(state)
            or usage_repair['previous_package_digest'] != previous['package_digest']
            or usage_repair['previous_plan_digest'] != previous['plan_digest']
            or usage_repair['previous_marker_sha256'] != previous['marker_sha256']
            or usage_repair['observed_config_sha256'] not in {
                previous['observed_config_sha256'], previous['expected_config_sha256']}
            or SCOPE.usage_directory_pair(home, usage_repair) != 'migrated'):
        raise ValueError('Usage repair differs from the selected previous generation')
    with transition_inspector(state, previous['package_digest'], previous['marker_sha256'], usage_repair) as old:
        plan = old.load_plan(state, previous['plan_digest'])
        result_raw = old.SCOPE.read_regular(state / 'result.json')
        if hashlib.sha256(result_raw).hexdigest() != previous['result_sha256']:
            raise ValueError('Previous policy result changed')
        result = old.load_result(state, plan)
        if (plan['home'] != str(home) or result['status'] != 'applied'
                or plan['expected']['config.toml']['sha256'] != previous['expected_config_sha256']):
            raise ValueError('Previous policy generation is not the pinned applied state')
        overlay = old.read_json(old.ROOT / 'codex/.previous-desktop-review.json')
        compat = old.module('transition_typed_values', old.ROOT / 'codex/scripts/desktop_compatibility.py')
        if not compat.equal(overlay, previous['overlay']):
            raise ValueError('Previous Desktop overlay identity changed')
        old.load_previous_review(overlay, home)
        original = old.SCOPE.read_regular(state / 'backups/config.toml').decode()
        if hashlib.sha256(original.encode()).hexdigest() != plan['before']['config.toml']['sha256']:
            raise ValueError('Previous policy backup changed')
        baseline = old.update_desktop_text(old.SCOPE.read_regular(old.ROOT / 'codex/config.toml').decode(), original)
        if hasattr(old, 'prepared_desktop_text'):
            baseline = old.prepared_desktop_text(state, baseline)
        if hashlib.sha256(baseline.encode()).hexdigest() != previous['expected_config_sha256']:
            raise ValueError('Previous policy baseline changed')
        desired, target = tomllib.loads(baseline), tomllib.loads(canonical)
        def old_address(value):
            if isinstance(value, str):
                prefix = str(next_state / 'payload') + '/'
                if value == str(next_state / 'payload'):
                    return str(old.ROOT)
                scope = 'user:' if value.startswith('user:') else ''
                bare = value[len(scope):]
                return scope + str(old.ROOT) + '/' + bare[len(prefix):] if bare.startswith(prefix) else value
            if isinstance(value, list):
                return [old_address(item) for item in value]
            if isinstance(value, dict):
                rebased = {old_address(key): old_address(item) for key, item in value.items()}
                if len(rebased) != len(value):
                    raise ValueError('Canonical package paths collide')
                return rebased
            return value
        old_policy = tomllib.loads(old.SCOPE.read_regular(old.ROOT / 'codex/config.toml').decode())
        new_policy = old_address(target)
        old_shell = old_policy.get('shell_environment_policy', {})
        new_shell = new_policy.get('shell_environment_policy', {})
        if isinstance(old_shell.get('set', {}).get('PATH'), str) and isinstance(new_shell.get('set', {}).get('PATH'), str):
            new_shell['set']['PATH'] = ':'.join(old_address(part) for part in
                                               target['shell_environment_policy']['set']['PATH'].split(':'))
        dotenv = target.get('shell_environment_policy', {}).get('set', {}).get('DOTENV_CONFIG_FILES')
        if isinstance(dotenv, str):
            new_shell['set']['DOTENV_CONFIG_FILES'] = ','.join(old_address(part) for part in dotenv.split(','))
        selected_paths = THEME_PATHS | TRANSITION_PRESERVED_PATHS | {
            ('projects',), ('desktop', 'autoArchiveAfterDays'),
            ('marketplaces', 'openai-primary-runtime', 'last_updated')}
        for path in selected_paths:
            compat.put(new_policy, path, compat.get(old_policy, path))
        if not compat.equal(old_policy, new_policy):
            changed = sorted(key for key in old_policy.keys() | new_policy.keys()
                             if not compat.equal(old_policy.get(key), new_policy.get(key)))
            if changed == ['shell_environment_policy']:
                changed = ['shell_environment_policy.' + key for key in old_shell.keys() | new_shell.keys()
                           if not compat.equal(old_shell.get(key), new_shell.get(key))]
            raise ValueError('Canonical transition changes unselected policy: ' + ', '.join(changed))
        old_projects = desired.get('projects', {})
        target_projects = target.get('projects', {})
        if not isinstance(old_projects, dict) or not isinstance(target_projects, dict):
            raise ValueError('Canonical transition project trust must be a table')
        # Package-local policy references move with every normal generation.
        # Compare the source-derived trust table in the old address space;
        # user-selected project bindings remain literal and must still match.
        new_projects = {}
        for path, value in target_projects.items():
            candidate = Path(path)
            name = str(old.ROOT / candidate.relative_to(next_state / 'payload')) if candidate.is_relative_to(
                next_state / 'payload') else path
            if name in new_projects:
                raise ValueError('Canonical transition project references collide')
            new_projects[name] = value
        if (not isinstance(old_projects, dict) or not isinstance(new_projects, dict)
                or not set(old_projects).issubset(new_projects)
                or any(not compat.equal(value, new_projects[path]) for path, value in old_projects.items())
                or not (set(new_projects) - set(old_projects)).issubset(proof['approved_projects'])
                or any(not compat.equal(new_projects.get(path), {'trust_level': 'trusted'})
                       for path in proof['approved_projects'])):
            raise ValueError('Canonical transition changes unselected project trust')
        for key in ('model', 'model_reasoning_effort'):
            desired[key] = copy.deepcopy(target[key])
        desired['projects'] = copy.deepcopy(new_projects)
        for path in THEME_PATHS | {('desktop', 'autoArchiveAfterDays'),
                                  ('marketplaces', 'openai-primary-runtime', 'last_updated')}:
            compat.put(desired, path, compat.get(target, path))
        observed = tomllib.loads(proof['observed_config'])
        desired = preserve_hook_disables(desired, observed)
        current_compat = module('transition_preferences', ROOT / 'codex/scripts/desktop_compatibility.py')
        desired_text = current_compat.overlay('', [
            {'path': [key], 'after': {'present': True, 'value': value}}
            for key, value in desired.items()])
        repaired = current_compat.repair_candidate(desired_text, proof['observed_config'])
        if any(tuple(row['path']) not in TRANSITION_PRESERVED_PATHS for row in repaired['desktop_changes']):
            raise ValueError('Runtime differs from the exact source-selected preference transition')

        if check_runtime:
            runtime = home / '.codex'
            if old.SCOPE.read_regular(runtime / '.dots-package.json') != old.SCOPE.read_regular(
                    old.ROOT / 'codex/.runtime-source.json'):
                raise ValueError('Previous policy reference changed')
            for name, record in result['after'].items():
                expected = dict(record)
                if name == 'config.toml':
                    expected.update(sha256=previous['observed_config_sha256'],
                                    size=len(proof['observed_config'].encode()))
                if name == 'usage-data' and usage_repair is not None:
                    if record != usage_repair['old_link']:
                        raise ValueError('Usage repair does not preserve the recorded original link')
                    expected = {'kind': 'directory'}
                if old.semantic(old.describe(runtime / name)) != old.semantic(expected):
                    raise ValueError('Managed runtime changed during the canonical transition')
        if old.SCOPE.read_regular(state / 'result.json') != result_raw:
            raise ValueError('Previous policy result changed during validation')


def build_policy_transition(args, home, generated, bindings_raw):
    state = SCOPE.physical(Path(read_json(home / '.codex/.dots-package.json')['state_dir']))
    raw = SCOPE.read_regular(home / '.codex/config.toml')
    bindings = json.loads(bindings_raw, object_pairs_hook=SCOPE.unique)
    approved_slots = ('value_0174', 'value_0175', 'value_0176', 'value_0177')
    if set(bindings.get('omitted_trusted_project_bindings', ())).intersection(approved_slots):
        raise ValueError('Policy transitions require all four reviewed project bindings')
    previous = {'state_dir': str(state), 'plan_digest': args.previous_plan_digest,
        'package_digest': args.previous_package_digest, 'marker_sha256': args.previous_marker_sha256,
        'expected_config_sha256': args.previous_expected_config_sha256,
        'observed_config_sha256': args.previous_observed_config_sha256,
        'result_sha256': hashlib.sha256(SCOPE.read_regular(state / 'result.json')).hexdigest(),
        'overlay': read_json(state / 'payload/codex/.previous-desktop-review.json')}
    proof = {'schema_version': 1, 'previous': previous,
        'canonical_sha256': hashlib.sha256(generated['config'].encode()).hexdigest(),
        'bindings_sha256': hashlib.sha256(bindings_raw).hexdigest(),
        'source_inventory_sha256': SCOPE.identity(public_files(ROOT)),
        'approved_projects': [*(bindings[slot] for slot in approved_slots),
                              *bindings.get('additional_trusted_projects', [])],
        'observed_config': raw.decode(), 'next_state_dir': str(args.state_dir)}
    if getattr(args, 'usage_directory_repair', None):
        proof['usage_directory_repair'] = read_json(args.usage_directory_repair)
    if proof['bindings_sha256'] != args.bindings_sha256:
        raise ValueError('Private policy binding pin mismatch')
    validate_policy_transition(home, proof, generated['config'])
    return proof


def public_files(root):
    revision = git_output(root, 'rev-parse', '--verify', 'HEAD').strip()
    return source_candidate(root, revision)['files']


def packaged_source_files(files):
    return [row for row in files if SCOPE.package_source_path(row['path'])]


def clean_environment(home, payload, *, toolchain=None):
    env = child_environment()
    python = protected_python_executable(toolchain)
    env['PATH'] = str(Path(python).parent) + os.pathsep + SYSTEM_PATH
    env.update(HOME=str(home), CODEX_HOME=str(home / '.codex'), TMPDIR=str(home / 'tmp'),
        XDG_CONFIG_HOME=str(home / '.config'), XDG_DATA_HOME=str(home / '.local/share'),
        XDG_CACHE_HOME=str(home / '.cache'), PYTHONDONTWRITEBYTECODE='1', UV_OFFLINE='1',
        CODEX_SESSION_REPAIR_MODE='check', CODEX_CONFIG_SOURCE_ROOT=str(payload / 'codex'),
        CODEX_VALIDATION_PYTHON=python, CODEX_VALIDATION_UV_PYTHON=python,
        PYTHONNOUSERSITE='1')
    return env


@contextlib.contextmanager
def installation_lock(home, *, inherited_fd=None, existing_only=False):
    directory = SCOPE.physical(home / '.local/state/dots')
    if not existing_only:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = SCOPE.physical(directory / 'installation.lock')
    if inherited_fd is None:
        flags = os.O_RDONLY | os.O_NONBLOCK if existing_only else os.O_RDWR | os.O_CREAT
        fd = os.open(path, flags | os.O_NOFOLLOW, 0o600)
    else:
        if type(inherited_fd) is not int or inherited_fd < 3:
            raise ValueError('Invalid inherited installation lock')
        fd = os.dup(inherited_fd)
    try:
        opened, current = os.fstat(fd), path.lstat()
        if (not stat.S_ISREG(opened.st_mode) or not stat.S_ISREG(current.st_mode)
                or opened.st_nlink != 1 or opened.st_uid != os.getuid()
                or opened.st_mode & 0o077
                or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)):
            raise ValueError('Unsafe installation lock')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def projector(state, *args, lock_fd=None):
    context = SCOPE.context()
    env = clean_environment(Path(context['home']), ROOT)
    if lock_fd is not None:
        env['DOTS_INSTALLATION_LOCK_FD'] = str(lock_fd)
    for name in ('DOTS_DESKTOP_REVIEW_STATE', 'DOTS_DESKTOP_REVIEW_SHA256'):
        if name in os.environ:
            env[name] = os.environ[name]
    command = [system_executable('bash'), '-p', str(ROOT / 'scripts/link-configs.sh'), *args,
               '--scope', 'codex', '--codex-home', str(Path(context['home']) / '.codex')]
    result = subprocess.run(command, env=env, cwd=ROOT, capture_output=True, text=True,
        timeout=120, check=False, pass_fds=() if lock_fd is None else (lock_fd,))
    if result.returncode:
        try:
            save(state / 'projector-diagnostic.json', {'exit_code': result.returncode,
                'stdout': result.stdout, 'stderr': result.stderr})
        except OSError as exc:
            raise ValueError(f'Projector exited with status {result.returncode}; private diagnostic could not be saved') from exc
        raise ValueError('Projector refused; see the private diagnostic')


def hook_toolchain_snapshot():
    """Inspect the external admin selection without executing its binaries."""
    trusted_tools = subprocess.run(
        ['/usr/bin/python3', '-I', '-S', '-B', str(ROOT / 'codex/scripts/validate-hook-toolchain.py'), '--identity'],
        env={'PATH': '/usr/bin:/bin:/usr/sbin:/sbin'},
        capture_output=True, text=True, timeout=30, check=False,
    )
    if trusted_tools.returncode:
        raise ValueError('Provision and select the protected hook toolchain before preparation: '
                         + trusted_tools.stderr.strip())
    snapshot = json.loads(trusted_tools.stdout, object_pairs_hook=SCOPE.unique)
    if (not isinstance(snapshot, dict) or set(snapshot) != {'schema_version', 'bin_dir', 'payload_sha256'}
            or type(snapshot['schema_version']) is not int or snapshot['schema_version'] != 1
            or not isinstance(snapshot['payload_sha256'], str) or len(snapshot['payload_sha256']) != 64
            or any(char not in '0123456789abcdef' for char in snapshot['payload_sha256'])
            or snapshot['bin_dir'] != '/opt/dots-hook-tools/' + snapshot['payload_sha256'] + '/bin'):
        raise ValueError('Invalid protected hook toolchain identity')
    return snapshot


def verify_hook_toolchain(plan):
    expected = plan.get('hook_toolchain')
    if expected is None or hook_toolchain_snapshot() != expected:
        raise ValueError('Prepared hook toolchain changed or was not bound; prepare a new plan')


def previous_desktop_descriptor(home, review_sha):
    if not review_sha:
        return None
    reference = read_json(home / '.codex/.dots-package.json')
    previous = SCOPE.physical(Path(reference['state_dir']))
    if previous == home or not previous.is_relative_to(home) or previous.is_relative_to(home / '.codex'):
        raise ValueError('Previous Desktop review leaves private state')
    return {'state_dir': str(previous), 'home': str(home),
            'plan_digest': hashlib.sha256(SCOPE.read_regular(previous / 'plan.json')).hexdigest(),
            'review_sha256': review_sha}


def native_project_overlap(boundary, root):
    if boundary.is_relative_to(root) or root.is_relative_to(boundary):
        return True
    for ancestor, child in ((root, boundary), (boundary, root)):
        if ancestor.exists() and any(path.exists() and path.samefile(ancestor) for path in (child, *child.parents)):
            return True
    return False


def validate_adoption_rule_inventory(snapshot, pins):
    files = snapshot.get('files', [])
    if (snapshot['kind'] not in {'absent', 'directory'} or snapshot.get('directories')
            or snapshot.get('mode', 0) & 0o022):
        raise ValueError('First adoption requires a flat owned rules directory')
    if (type(pins) is not dict or any(not re.fullmatch(r'[A-Za-z0-9_-]+[.]rules', name)
            for name in pins) or {row['path']: row['sha256'] for row in files} != pins):
        raise ValueError('Local rules differ from the reviewed first-adoption inventory')


def adoption_rule_sources(runtime, pins):
    rules = runtime / 'rules'
    validate_adoption_rule_inventory(describe(rules), pins)
    sources = {}
    for name, digest in pins.items():
        raw = SCOPE.read_regular(rules / name)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError('Local rule changed while preparing adoption')
        try:
            expressions = ast.parse(raw.decode()).body
        except SyntaxError as error:
            raise ValueError('First adoption requires syntactically valid local rules') from error
        for expression in expressions:
            call = expression.value if isinstance(expression, ast.Expr) else None
            if (not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name)
                    or call.func.id != 'prefix_rule' or call.args
                    or any(keyword.arg is None for keyword in call.keywords)):
                raise ValueError('First adoption supports only declarative local prefix rules')
            for keyword in call.keywords:
                ast.literal_eval(keyword.value)
        sources[f'local-adopted-{name}'] = raw
    return sources


def validate_adopted_rule_set(payload, mode):
    if mode == 'machine':
        cli = Path('/Applications/ChatGPT.app/Contents/Resources/codex-cli/'
                   'CodexCLI.app/Contents/MacOS/codex')
        verify_desktop_signature(cli)
    else:
        cli = Path(os.environ.get('DOTS_CODEX_BIN', ''))
        if not cli.is_absolute() or not cli.is_file() or not os.access(cli, os.X_OK):
            raise ValueError('Rule adoption rehearsal requires an absolute native DOTS_CODEX_BIN')
    command = [str(cli), 'execpolicy', 'check']
    for rule in sorted((payload / 'codex/rules').glob('*.rules')):
        command.extend(('--rules', str(rule)))
    # The native checker parses the whole set without executing the probe.
    command.extend(('--', '/usr/bin/true'))
    with tempfile.TemporaryDirectory(prefix='dots-adoption-rules-') as isolated:
        env = child_environment()
        env.update(HOME=isolated, CODEX_HOME=isolated, TMPDIR=isolated)
        result = subprocess.run(command, env=env, cwd=isolated, capture_output=True,
                                timeout=30, check=False)
    if result.returncode:
        raise ValueError('Native Codex execpolicy rejected the complete staged rule set')


def managed_adoption_predecessor(home, proof, *, backed_up_reference=None):
    """Verify the applied generation, preserving its original rollback evidence."""
    runtime = home / '.codex'
    reference = (SCOPE.read_regular(runtime / '.dots-package.json')
                 if backed_up_reference is None else backed_up_reference)
    previous = SCOPE.physical(Path(json.loads(reference, object_pairs_hook=SCOPE.unique)['state_dir']))
    marker = sealed_state(previous, home)
    pin = proof['previous_plan_sha256']
    if (not isinstance(pin, str) or not re.fullmatch('[0-9a-f]{64}', pin)
            or not isinstance(proof.get('previous_config'), str)):
        raise ValueError('Managed adoption requires a valid predecessor proof')
    plan = load_plan(previous, pin, verified_context=marker, package_root=previous / 'payload')
    result = load_result(previous, plan, require_config_evidence=True)
    baseline = proof['previous_config'].encode()
    if (result['status'] != 'applied'
            or hashlib.sha256(baseline).hexdigest() != plan['expected']['config.toml']['sha256']):
        raise ValueError('Managed adoption requires the exact applied configuration baseline')
    for name, record in result['after'].items():
        if (backed_up_reference is None and name != 'config.toml'
                and semantic(describe(runtime / name)) != semantic(record)):
            raise ValueError('Managed adoption predecessor changed: ' + name)
    for name, record in plan['before'].items():
        verify_managed_backup(previous, name, record)
    if 'staged_config_identity' in result:
        verify_reviewed_config_slot(result, plan)
    return reference


def verify_managed_adoption_config(proof, canonical, observed, changes, compat):
    """Limit the private transition to preserved registrations and existing trust."""
    baseline = tomllib.loads(proof['previous_config'])
    normalized = copy.deepcopy(observed)
    if compat.invalid_presentation(observed):
        raise ValueError('Managed adoption requires valid Desktop presentation preferences')
    for key in compat.DESKTOP_PRESENTATION_VALUES:
        compat.put(normalized, (key,), compat.get(baseline, (key,)))
    old_hooks = compat.get(baseline, ('hooks', 'state')).get('value', {})
    new_hooks = compat.get(observed, ('hooks', 'state')).get('value', {})
    if not isinstance(old_hooks, dict) or not isinstance(new_hooks, dict):
        raise ValueError('Managed adoption requires hook consent tables')
    existing = {identity.removeprefix('user:'): row for identity, row in old_hooks.items()}
    for identity, new in new_hooks.items():
        old = existing.get(identity.removeprefix('user:'))
        if old is not None and not (compat.equal(old, new)
                                    or isinstance(old, dict) and compat.equal(old | {'enabled': False}, new)):
            raise ValueError('Managed adoption cannot replace or enable existing hook consent')
    for row in changes:
        path = tuple(row['path'])
        compat.put(normalized, path, compat.get(baseline, path))
    if proof['retire_legacy_notifier']:
        compat.put(normalized, ('notify',), compat.get(baseline, ('notify',)))
    expected_projects = baseline.get('projects', {})
    actual_projects = normalized.get('projects', {})
    target_projects = tomllib.loads(canonical).get('projects', {})
    if not all(isinstance(projects, dict) for projects in (expected_projects, actual_projects, target_projects)):
        raise ValueError('Managed adoption requires project trust tables')
    additions = actual_projects.keys() - expected_projects.keys()
    if any(not compat.equal(actual_projects[name], {'trust_level': 'trusted'})
           or not compat.equal(target_projects.get(name), actual_projects[name]) for name in additions):
        raise ValueError('Managed adoption requires private bindings for existing local project trust')
    for name in additions:
        del actual_projects[name]
    for name in ('mcp_servers', 'plugins', 'desktop', 'projects', 'hooks'):
        if name not in baseline and normalized.get(name) == {}:
            normalized.pop(name)
    if not compat.equal(normalized, baseline):
        raise ValueError('Managed adoption found unrelated live policy drift')


def managed_adoption_rules(runtime, pins):
    records = describe(runtime / 'rules')['files']
    installed = {row['path']: row['sha256'] for row in records
                 if row['path'].startswith('local-adopted-')}
    if not installed or installed != pins:
        raise ValueError('Managed adoption requires the exact adopted rule inventory')
    sources = {}
    for name, digest in installed.items():
        raw = SCOPE.read_regular(runtime / 'rules' / name)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError('Adopted local rule changed during preparation')
        sources[name] = raw
    return sources


def first_adoption_payload(args, home, state, payload, canonical, manifest):
    proof = read_json(args.first_install_adoption)
    keys = {'source_revision', 'config_sha256', 'hook_manifest_sha256', 'rules',
            'retire_legacy_notifier'}
    managed = type(proof) is dict and 'previous_plan_sha256' in proof
    if managed:
        keys |= {'previous_plan_sha256', 'previous_config'}
    if (type(proof) is not dict or set(proof) != keys or proof['source_revision'] != args.source_revision
            or type(proof['retire_legacy_notifier']) is not bool):
        raise ValueError('First adoption requires an exact reviewed source and input inventory')
    runtime = home / '.codex'
    if managed:
        managed_adoption_predecessor(home, proof)
    elif os.path.lexists(runtime / '.dots-package.json'):
        raise ValueError('First adoption requires an unmanaged Codex home')
    raw = SCOPE.read_regular(runtime / 'config.toml')
    if hashlib.sha256(raw).hexdigest() != proof['config_sha256']:
        raise ValueError('Desktop config differs from the reviewed first-adoption snapshot')
    observed = tomllib.loads(raw.decode())
    notifier = observed.get('notify')
    if notifier is not None or proof['retire_legacy_notifier']:
        expected = home / ('.codex/computer-use/Codex Computer Use.app/Contents/SharedSupport/'
                           'SkyComputerUseClient.app/Contents/MacOS/SkyComputerUseClient')
        if not proof['retire_legacy_notifier'] or notifier != [str(expected), 'turn-ended']:
            raise ValueError('Only the reviewed legacy Desktop notifier may be retired')
    changes = first_adoption_desktop(args, observed, canonical, runtime, manifest, proof)
    compat = module('first_adoption_review_overlay', ROOT / 'codex/scripts/desktop_compatibility.py')
    if managed:
        verify_managed_adoption_config(proof, canonical, observed, changes, compat)
        sources = managed_adoption_rules(runtime, proof['rules'])
    else:
        sources = adoption_rule_sources(runtime, proof['rules'])
    for name, raw_rule in sources.items():
        target = payload / 'codex/rules' / name
        if target.exists():
            raise ValueError('Local rule target collides with shared policy')
        write(target, raw_rule)
    if sources:
        validate_adopted_rule_set(payload, args.mode)
    review = {'state_dir': str(state), 'changes': changes, 'canonical': canonical,
              'observed': compat.overlay(canonical, changes)}
    write(payload / FIRST_ADOPTION, json.dumps({'proof': proof, 'review': review,
          'rule_targets': sorted(sources)}, sort_keys=True).encode())


def first_adoption_desktop(args, observed, canonical, runtime, manifest, proof):
    compat = module('first_adoption_desktop', ROOT / 'codex/scripts/desktop_compatibility.py')
    baseline = tomllib.loads(canonical)
    changes = []
    for path in (*LOCAL_DESKTOP_PATHS, ('mcp_servers', 'cua_repl')):
        live = compat.get(observed, path)
        if not live['present']:
            continue
        compat.validate_desktop_change(path, live)
        if path[0] == 'plugins':
            value = live['value']
            if type(value) is not dict or type(value.get('enabled')) is not bool:
                raise ValueError('Desktop-owned plugin registration needs an explicit enabled boolean')
            if path[1] not in LOCAL_DESKTOP_PLUGINS and set(value) != {'enabled'}:
                raise ValueError('First adoption supports only an explicit Desktop plugin toggle')
        if path == ('mcp_servers', 'node_repl'):
            validate_first_adoption_launcher(live['value'], args.mode, runtime)
        if path == ('mcp_servers', 'cua_repl'):
            app = Path('/Applications/ChatGPT.app')
            launcher = app / 'Contents/MacOS/ChatGPT'
            expected = {'command': str(launcher), 'enabled': False}
            if not compat.equal(live['value'], expected):
                raise ValueError('First adoption requires the disabled Desktop cua_repl registration')
            if args.mode == 'machine':
                verify_desktop_signature(app)
        changes.append({'path': list(path), 'before': compat.get(baseline, path), 'after': live})
    hook = runtime / 'hooks.json'
    original = SCOPE.read_regular(hook) if os.path.lexists(hook) else None
    digest = hashlib.sha256(original).hexdigest() if original is not None else None
    if digest != proof['hook_manifest_sha256']:
        raise ValueError('Hook manifest changed since first-adoption review')
    path = ('hooks', 'state')
    consent = compat.get(observed, path)
    if consent['present']:
        if original != manifest:
            raise ValueError('Existing hook consent requires the identical reviewed hook manifest')
        compat.validate_native_consent(consent['value'], str(hook))
        changes.append({'path': list(path), 'before': compat.get(baseline, path), 'after': consent})
    return changes


def validate_first_adoption_launcher(value, mode, runtime):
    app = Path('/Applications/ChatGPT.app')
    binary = app / 'Contents/Resources/cua_node/bin/node_repl'
    if (type(value) is not dict or value.get('command') != str(binary) or value.get('args') != []
            or set(value) - {'command', 'args', 'env', 'env_vars', 'startup_timeout_sec'}):
        raise ValueError('First adoption supports only the standard Desktop node_repl launcher')
    if 'startup_timeout_sec' in value:
        timeout = value['startup_timeout_sec']
        if type(timeout) not in {int, float} or (type(timeout) is float and not math.isfinite(timeout)):
            raise ValueError('Desktop startup_timeout_sec must be a finite number')
    resources = app / 'Contents/Resources'
    cua_app = runtime / 'computer-use/Codex Computer Use.app'
    modules = resources / 'cua_node/lib/node_modules'
    local_paths = {'CODEX_HOME': str(runtime), 'SKY_CUA_SERVICE_PATH': str(cua_app),
        'CODEX_CLI_PATH': str(resources / 'codex-cli/CodexCLI.app/Contents/MacOS/codex'),
        'NODE_REPL_NODE_PATH': str(binary.with_name('node')), 'NODE_REPL_NODE_MODULE_DIRS': str(modules),
        'NODE_REPL_TRUSTED_CODE_PATHS': f'{runtime}:{modules}'}
    env_keys = {'NODE_REPL_NATIVE_PIPE_CONNECT_TIMEOUT_MS', 'BROWSER_USE_AVAILABLE_BACKENDS',
        'BROWSER_USE_TINYSKY_ENABLED', 'NODE_REPL_INSTRUCTIONS_USE_CASE_BROWSER',
        'NODE_REPL_INSTRUCTIONS_USE_CASE_CHROME', 'NODE_REPL_INSTRUCTIONS_USE_CASE_COMPUTER_USE',
        'BROWSER_USE_CODEX_APP_BUILD_FLAVOR', 'BROWSER_USE_CODEX_APP_VERSION',
        'NODE_REPL_TRUSTED_SERVICES', 'NODE_REPL_LAZY_TRUSTED_WORKER'}
    inherited = {'BROWSER_USE_ACCESS_EXECUTOR_ID', 'BROWSER_USE_ACCESS_PIPE_PATH',
        'BROWSER_USE_ACCESS_VERIFYING_IDENTITY', 'CODEX_APP_RUNTIME_CLI_PATH'}
    env, env_vars = value.get('env', {}), value.get('env_vars', [])
    if (type(env) is not dict or set(env) - env_keys - local_paths.keys()
            or any(type(item) is not str or key in local_paths and item != local_paths[key]
                   for key, item in env.items()) or type(env_vars) is not list
            or any(type(key) is not str or key not in inherited for key in env_vars)):
        raise ValueError('First adoption requires the supported local Desktop launcher environment')
    if mode == 'machine':
        targets = (app, binary, cua_app) if 'SKY_CUA_SERVICE_PATH' in env else (app, binary)
        for target in targets:
            verify_desktop_signature(target)


def verify_desktop_signature(target):
    result = subprocess.run(['/usr/bin/codesign', '--verify', '--strict',
        '-R=anchor apple generic and certificate leaf[subject.OU] = "2DC432GLL2"', str(target)],
        env=child_environment(), capture_output=True, check=False, timeout=30)
    if result.returncode:
        raise ValueError('First adoption requires a signed Desktop executable: ' + target.name)


def assemble(args, *, policy_update=False):
    toolchain = hook_toolchain_snapshot()
    home = SCOPE.target_home(args.home, args.mode)
    state = SCOPE.physical(args.state_dir)
    if (not state.is_relative_to(home) or state == home
            or state.is_relative_to(home / '.codex') or state.is_relative_to(ROOT)
            or ROOT.is_relative_to(state)):
        raise ValueError('Use a fresh private state directory outside Codex and the source')
    SCOPE.physical(home / '.codex')
    if not (home / '.codex').is_dir() or state.exists():
        raise ValueError('An existing Codex home and a fresh installation state are required')
    previous_descriptor = None
    transition = None
    adoption_path = getattr(args, 'helper_adoption', None)
    adoption = read_json(adoption_path) if adoption_path is not None else None
    if adoption_path is not None and adoption is None:
        raise ValueError('Helper adoption evidence must be a JSON object')
    project_path = getattr(args, 'reviewed_project_trust', None)
    project_review = read_json(project_path) if project_path is not None else None
    if project_path is not None and project_review is None:
        raise ValueError('Reviewed project trust evidence must be a JSON object')
    if project_review is not None and (not isinstance(project_review, dict)
            or project_review.get('source_revision') != args.source_revision):
        raise ValueError('Reviewed project trust must pin the exact source revision')
    observed, native_only = None, []
    if adoption is not None:
        with installation_lock(home):
            observed, native_only = checked_helper_overlay(home, args.mode, adoption)
    elif policy_update:
        if args.previous_desktop_review_sha256:
            raise ValueError('Policy transition cannot also select an ordinary Desktop review')
        generator = module('transition_generator', ROOT / 'scripts/generate-codex-policy.py')
        binding_bytes = SCOPE.read_regular(args.bindings)
        preview = generator.render(args.bindings)
        if SCOPE.read_regular(args.bindings) != binding_bytes:
            raise ValueError('Private policy bindings changed during generation')
        with installation_lock(home):
            transition = build_policy_transition(args, home, preview, binding_bytes)
        previous_descriptor = transition['previous']['overlay']
    elif args.previous_desktop_review_sha256:
        previous_descriptor = previous_desktop_descriptor(home, args.previous_desktop_review_sha256)
    verified_reference = None
    adoption_file = getattr(args, 'first_install_adoption', None)
    adoption_proof = read_json(adoption_file) if adoption_file else {}
    if isinstance(adoption_proof, dict) and 'previous_plan_sha256' in adoption_proof:
        verified_reference = managed_adoption_predecessor(home, adoption_proof)
    elif not transition and adoption is None:
        verified_reference = verify_previous(home, previous_descriptor, project_review=project_review)
    local_policy = (installed_machine_policy(home, verified_reference=verified_reference)
                    if adoption is None else None)
    required_predecessor = getattr(args, 'instruction_predecessor', None)
    if required_predecessor is not None and (
            local_policy is None or local_policy[0]['predecessor'] != required_predecessor):
        raise ValueError('Reviewed instruction update requires the pinned full machine installation')
    if project_review is not None and local_policy is None:
        raise ValueError('Reviewed project trust requires an installation-local predecessor')
    if local_policy and policy_update:
        raise ValueError('Installation-local MCP and trust changes need separate review')
    if local_policy:
        verify_preserved_aikido(local_policy[1], home, toolchain)
    source = source_candidate(ROOT, args.source_revision)
    files = source['files']
    if project_review is not None:
        previous = Path(json.loads(verified_reference, object_pairs_hook=SCOPE.unique)['state_dir'])
        previous_marker = sealed_state(previous, home)
        previous_files = read_json(previous / 'payload/codex/.public-source.json')
        source_tree = project_review.get('reviewed_source_tree')
        if source_tree != source['tree'] and (source_tree is not None or files != previous_files):
            raise ValueError('Project trust requires the predecessor source or an explicitly reviewed replacement tree')
    aikido_review = project_review.get('aikido_launcher') if project_review is not None else None
    if aikido_review is not None:
        verify_aikido_toolchain(aikido_review, toolchain)
    excluded = set(native_only)
    if local_policy:
        excluded.update(local_policy[0].get('native_only_projects', []))
    if project_review is not None:
        excluded.update(newly_admitted_projects(project_review, local_policy[1]['projects']))
    binding_bytes = SCOPE.read_regular(args.bindings)
    if adoption is not None and hashlib.sha256(binding_bytes).hexdigest() != adoption['bindings_sha256']:
        raise ValueError('Helper adoption bindings changed')
    if project_review is not None and hashlib.sha256(binding_bytes).hexdigest() != project_review['bindings_sha256']:
        raise ValueError('Reviewed project trust bindings changed')
    effective_bindings = json.loads(binding_bytes, object_pairs_hook=SCOPE.unique)
    session_root = effective_bindings['value_0006']
    if project_review is not None and session_root != previous_marker['session_evidence_root']:
        raise ValueError('Reviewed project trust cannot change the session evidence root')
    session_path = Path(session_root)
    if not session_path.is_absolute() or '..' in session_path.parts or session_path.name != 'sessions':
        raise ValueError('Invalid bound session-evidence root')
    session_paths = {session_path, session_path.resolve()}
    for name in SCOPE.validate_native_only_projects(list(excluded)):
        configured_root = Path(name)
        project_paths = {configured_root, configured_root.resolve()}
        if any(native_project_overlap(state, root) for root in project_paths):
            raise ValueError('Select an installation state outside every native-only project')
        if any(native_project_overlap(path, root) for path in session_paths for root in project_paths):
            raise ValueError('Bound session-evidence root overlaps a native-only project')
    desktop_review = (load_previous_review(previous_descriptor, home)[0]
                      if local_policy and previous_descriptor else None)
    if project_review is not None and 'studio' in project_review:
        _, _, _, changes, retained_hook_state = reviewed_project_config(
            home, previous, verified_reference, project_review)
        compat = module('studio_predecessor_preferences', ROOT / 'codex/scripts/desktop_compatibility.py')
        baseline = tomllib.loads(project_review['baseline_config'])
        selected = {tuple(row['path']) for row in changes}
        for path in studio_baseline_preferences(compat):
            if path in selected:
                continue
            before, after = compat.get(local_policy[1], path), compat.get(baseline, path)
            if not compat.equal(before, after):
                compat.validate_desktop_change(path, after)
                changes.append({'path': list(path), 'before': before, 'after': after})
        if args.mode == 'machine':
            verify_studio_bundled_catalog(home, project_review['studio']['catalogs']['openai-bundled']['last_revision'])
        desktop_review = {'changes': changes}
        if retained_hook_state is not None:
            desktop_review['retained_hook_state'] = retained_hook_state.get('value')
    state.mkdir(mode=0o700, parents=True)
    payload = state / 'payload'
    payload.mkdir(mode=0o700)
    aikido_launcher = payload / 'codex/scripts/aikido-mcp.sh' if aikido_review is not None else None
    packaged_files = packaged_source_files(files)
    if any(row['path'] == PACKAGED_PUBLIC_CONFIG for row in packaged_files):
        raise ValueError('Reserved packaged Desktop source path already exists in Git')
    for row, raw in zip(packaged_files, source_blobs(ROOT, packaged_files)):
        target = payload / (PACKAGED_PUBLIC_CONFIG if row['path'] == PUBLIC_CONFIG else row['path'])
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write(target, raw, 0o700 if row['mode'] & 0o111 else 0o600)
    if source != source_candidate(ROOT, args.source_revision):
        raise ValueError('Source candidate changed during package assembly')
    if previous_descriptor:
        write(payload / 'codex/.previous-desktop-review.json',
              json.dumps(previous_descriptor, sort_keys=True).encode())
    if transition:
        write(payload / 'codex/.policy-transition.json', json.dumps(transition, sort_keys=True).encode())
    generator = module('installation_generator', payload / 'scripts/generate-codex-policy.py')
    if adoption is not None:
        write(payload / HELPER_ADOPTION, json.dumps(adoption, sort_keys=True).encode())
    approved_machine_policy = effective_bindings.pop('reviewed_machine_policy', None)
    if approved_machine_policy is not None and adoption is None and not local_policy:
        raise ValueError('Reviewed machine policy requires helper adoption or an installation-local predecessor')
    # Seatbelt rejects symlink components in writable roots. Bind the existing
    # evidence directory's physical target; keep its user-facing alias intact.
    usage_root = Path(effective_bindings['value_0007'])
    if not usage_root.is_absolute() or '..' in usage_root.parts:
        raise ValueError('Usage evidence root must be absolute without traversal')
    # Policy updates must render their explicitly selected bindings unchanged
    # in both preflight and payload; resolving them here changes pinned policy.
    if not policy_update:
        effective_bindings['value_0007'] = str(usage_root.resolve())
    if adoption is not None or local_policy:
        relocate_package_bindings(effective_bindings, home, payload)
    effective_path = state / 'effective-bindings.json'
    write(effective_path, json.dumps(effective_bindings).encode())
    public_path = payload / PACKAGED_PUBLIC_CONFIG
    generated = generator.render(effective_path, public_path=public_path, target_home=home)
    if SCOPE.read_regular(args.bindings) != binding_bytes:
        raise ValueError('Private bindings changed during generation')
    if transition and hashlib.sha256(binding_bytes).hexdigest() != transition['bindings_sha256']:
        raise ValueError('Private policy binding identity changed after transition review')
    if adoption is not None or local_policy:
        template = generator.load_bundle(public_path=public_path)['config']
        generated['config'], machine = selected_machine_policy(
            generated['config'], template, observed, local_policy, approved_machine_policy,
            project_review, native_only, desktop_review=desktop_review, aikido_launcher=aikido_launcher)
        if required_predecessor is not None:
            machine['instruction_update'] = True
        else:
            machine.pop('instruction_update', None)
        write(payload / MACHINE_POLICY, json.dumps(machine, sort_keys=True).encode())
    if required_predecessor is not None:
        verify_instruction_policy(generated, args.instruction_state, payload)
    if project_review is not None:
        studio = project_review.get('studio', {})
        verify_instruction_policy(generated, previous, payload, project_additions=project_review['additional_projects'],
                                  studio_catalogs=studio.get('catalogs'),
                                  braid_retirement='braid_retirement' in studio, aikido_launcher=aikido_launcher,
                                  studio_shared=studio.get('reconcile_shared_defaults', False))
    for name, text in generated.items():
        filename = 'config.toml' if name == 'config' else name + '.config.toml'
        write(payload / 'codex' / filename, text.encode())
    controls = module('installation_controls', payload / 'scripts/generate-codex-controls.py')
    rules, requirements = controls.render_controls(tomllib.loads(generated['config']), payload / 'codex', home)
    for name, text in rules.items():
        target = payload / 'codex/rules' / name
        if target.exists():
            target.unlink()
        write(target, text.encode())
    write(payload / 'codex/requirements.toml', requirements.encode())
    manifest = SCOPE.read_regular(payload / 'codex/templates/hooks.json')
    if b'@BRAID_COMMAND@' in manifest:
        raise ValueError('Retired Braid hooks cannot be installed by this source')
    if required_predecessor is not None or project_review is not None:
        prior_state = args.instruction_state if required_predecessor is not None else previous
        prior_payload = prior_state / 'payload'
        if aikido_review is None and read_json(prior_payload / 'codex/scripts/.hook-toolchain.json') != toolchain:
            raise ValueError('Reviewed update cannot replace the protected toolchain')
        if ((required_predecessor is not None or aikido_review is not None)
                and SCOPE.read_regular(prior_payload / 'codex/hooks/hooks.json') != manifest):
            raise ValueError('Instruction update cannot change hook definitions')
    write(payload / 'codex/hooks/hooks.json', manifest)
    if getattr(args, 'first_install_adoption', None):
        first_adoption_payload(args, home, state, payload, generated['config'], manifest)
    mapping = installation_projection(read_json(payload / 'codex/templates/projection-map.json'))
    write(payload / 'codex/.runtime-source.json', json.dumps(
        {'schema_version': 1, 'state_dir': str(state)}, sort_keys=True).encode())
    write(payload / 'codex/projection-map.json', json.dumps(mapping, indent=2).encode())
    write(payload / 'codex/.public-source.json', json.dumps(files, indent=2).encode())
    before = {row['name']: describe(home / '.codex' / row['name']) for row in mapping['codex_projection']}
    retained = {}
    for name in ('automations', 'usage-data', 'browser', 'pets'):
        path = home / '.codex' / name
        retained[name] = {'type': 'symlink', 'target': os.readlink(path)} if path.is_symlink() else {
            'type': 'directory' if path.is_dir() else 'absent' if not path.exists() else 'conflict'}
    write(payload / 'codex/scripts/.hook-toolchain.json', json.dumps(toolchain, sort_keys=True).encode())
    for path in payload.rglob('*'):
        if path.is_file():
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                mode = os.fstat(fd).st_mode
                os.fchmod(fd, 0o500 if mode & 0o111 else 0o400)
                os.fsync(fd)
            finally:
                os.close(fd)
    frozen = SCOPE.fingerprint(payload)
    marker = {'schema_version': 2, 'mode': args.mode, 'home': str(home), 'state_dir': str(state),
              'files': frozen, 'package_digest': SCOPE.identity(frozen), 'retained': retained,
              'before': before, 'session_evidence_root': session_root}
    write(payload / 'codex/.deployment.json', json.dumps(marker, indent=2).encode(), 0o400)
    for path in sorted(payload.rglob('*'), reverse=True):
        if path.is_dir():
            path.chmod(0o500)
    payload.chmod(0o500)
    save(state / 'origin.json', source)
    env = clean_environment(home, payload, toolchain=toolchain)
    (home / 'tmp').mkdir(mode=0o700, exist_ok=True)
    result = subprocess.run(protected_python_command(payload / 'scripts/install-codex.py',
        'prepare', '--state-dir', state, toolchain=toolchain), env=env, cwd=payload, capture_output=True, text=True, timeout=120, check=False)
    if result.returncode:
        save(state / 'diagnostic.json', {'stdout': result.stdout, 'stderr': result.stderr})
        raise ValueError('Preparation refused; see the private diagnostic')
    return json.loads(result.stdout)


def allowed_staging_policy(public, merged, compat):
    source, effective = tomllib.loads(public.decode()), tomllib.loads(merged)
    if compat.invalid_presentation(effective):
        raise ValueError('Invalid Desktop presentation preferences')
    paths = {(key,) for key in compat.DESKTOP_PRESENTATION_VALUES}
    review = effective_previous_review()
    if review:
        paths.update(tuple(row['path']) for row in review['changes'])
    if policy_transition():
        paths.update(TRANSITION_PRESERVED_PATHS)
    for path in sorted(paths):
        if compat.get(source, path)['present']:
            compat.put(source, path, compat.get(effective, path))
    return source


def stage_desktop_config(state, home, effective):
    public = SCOPE.read_regular(ROOT / PACKAGED_PUBLIC_CONFIG)
    generator = module('desktop_policy_preparation', ROOT / 'scripts/generate-codex-policy.py')
    slots = read_json(ROOT / 'codex/templates/policy-provenance.json')['permission_path_slots']
    compat = module('desktop_staging_compat', ROOT / 'codex/scripts/desktop_compatibility.py')
    reviewed_public = allowed_staging_policy(public, effective, compat)
    edits, expected = generator.account_edits(public, effective, home, slots, absolute_paths=True,
                                             reviewed_public=reviewed_public)
    app = Path('/Applications/ChatGPT.app')
    binary = app / 'Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'
    verify_desktop_signature(app)
    verify_desktop_signature(binary)
    writer = module('desktop_account_settings', ROOT / 'scripts/desktop-account-settings.py')
    prepared = writer.materialize(binary, public, edits, expected)
    write(state / 'prepared-desktop-config.toml', prepared)
    return prepared.decode()


def prepared_desktop_text(state, effective):
    if not (ROOT / PACKAGED_PUBLIC_CONFIG).exists() or SCOPE.context()['mode'] != 'machine':
        return effective
    staged = SCOPE.read_regular(state / 'prepared-desktop-config.toml').decode()
    if not equal_config_text(staged, effective):
        raise ValueError('Prepared Desktop config disagrees with reviewed policy')
    return staged


def equal_config_text(left, right):
    return json.dumps(tomllib.loads(left), sort_keys=True) == json.dumps(tomllib.loads(right), sort_keys=True)


def finish_prepare(state):
    context = SCOPE.context()
    home = Path(context['home'])
    admission = module('installation_preflight', ROOT / 'codex/scripts/admit-policy-fixture.py')
    with installation_lock(home) as lock_fd:
        toolchain = read_json(ROOT / 'codex/scripts/.hook-toolchain.json')
        verify_hook_toolchain({'hook_toolchain': toolchain})
        descriptor_path = ROOT / 'codex/.previous-desktop-review.json'
        descriptor = read_json(descriptor_path) if descriptor_path.exists() else None
        transition = policy_transition()
        adoption_path = ROOT / HELPER_ADOPTION
        adoption = read_json(adoption_path) if adoption_path.exists() else None
        first_adoption = read_json(ROOT / FIRST_ADOPTION) if (ROOT / FIRST_ADOPTION).exists() else None
        managed_adoption = first_adoption and 'previous_plan_sha256' in first_adoption['proof']
        project_review = None
        if managed_adoption:
            managed_adoption_predecessor(home, first_adoption['proof'])
        elif transition:
            validate_policy_transition(home, transition, SCOPE.read_regular(ROOT / 'codex/config.toml').decode())
        elif adoption is not None:
            checked_helper_overlay(home, context['mode'], adoption)
        else:
            project_review = (read_json(ROOT / MACHINE_POLICY).get('project_review')
                              if (ROOT / MACHINE_POLICY).exists() else None)
            verify_previous(home, descriptor, project_review=project_review)
            if project_review is not None and context['before']['config.toml'].get('sha256') != project_review['observed_config_sha256']:
                raise ValueError('Prepared config differs from the reviewed project trust snapshot')
        verify_machine_predecessor(home, context)
        before = context['before']
        if not managed_adoption and before['.dots-package.json']['kind'] != 'absent' and any(
                row['path'].startswith('local-adopted-') for row in before['rules'].get('files', [])):
            raise ValueError('Adopted local rules require a reviewed update before replacement')
        admission.preflight(ROOT / 'codex/projection-map.json')
        canonical = SCOPE.read_regular(ROOT / 'codex/config.toml').decode()
        old = context['before']['config.toml']
        runtime = home / '.codex'
        original_bytes = SCOPE.read_regular(runtime / 'config.toml') if old['kind'] == 'file' else None
        if original_bytes is not None and hashlib.sha256(original_bytes).hexdigest() != old['sha256']:
            raise ValueError('Managed file changed before config merge: config.toml')
        if adoption is not None and (original_bytes is None or old['sha256'] != adoption['config_sha256']):
            raise ValueError('Prepared helper config differs from the adoption pin')
        original = original_bytes.decode() if original_bytes is not None else canonical
        import tomllib
        parsed_original = tomllib.loads(original)
        desktop = module('desktop_preparation_guard', ROOT / 'codex/scripts/desktop_compatibility.py')
        admission_view = copy.deepcopy(parsed_original)
        for row in retired_studio_rows():
            path = tuple(row['path'])
            if not desktop.equal(desktop.get(admission_view, path), row['after']):
                raise ValueError('Pinned Studio hook consent or notifier changed')
            desktop.put(admission_view, path, {'present': False})
        if ((adoption is not None and adoption['retire_legacy_notifier'])
                or (adoption is None and not transition and project_review is not None
                    and project_review.get('studio', {}).get('retire_legacy_notifier') is True)):
            admission_view.pop('notify')
        if first_adoption:
            proof = first_adoption['proof']
            hook_before = context['before']['hooks.json']
            hook_kind = 'absent' if proof['hook_manifest_sha256'] is None else 'file'
            if (old.get('sha256') != proof['config_sha256'] or hook_before['kind'] != hook_kind
                    or hook_before.get('sha256') != proof['hook_manifest_sha256']
                    or context['before']['.dots-package.json']['kind'] != ('file' if managed_adoption else 'absent')):
                raise ValueError('Prepared Desktop snapshot differs from adoption proof')
            if managed_adoption:
                managed_adoption_rules(runtime, proof['rules'])
            else:
                adoption_rule_sources(runtime, proof['rules'])
            if proof['retire_legacy_notifier']:
                admission_view.pop('notify')
        local_review = machine_desktop_review() or (first_adoption and first_adoption['review'])
        if local_review:
            for row in local_review['changes']:
                path = tuple(row['path'])
                if not desktop.equal(desktop.get(admission_view, path), row['after']):
                    raise ValueError('Preserved Desktop state changed before preparation')
                desktop.put(admission_view, path, {'present': False})
        if desktop.requires_preservation(admission_view) and not descriptor:
            raise ValueError('Desktop registration needs preservation review before preparation')
        merged = update_desktop_text(canonical, original)
        if (ROOT / PACKAGED_PUBLIC_CONFIG).exists() and context['mode'] == 'machine':
            merged = stage_desktop_config(state, home, merged)
        if (local_review and (ROOT / MACHINE_POLICY).exists()
                and read_json(ROOT / MACHINE_POLICY).get('instruction_update') is True):
            verify_instruction_prompts(tomllib.loads(canonical), tomllib.loads(merged), desktop,
                                       local_review['changes'])
        after, directory_identities = {}, {}
        backup = state / 'backups'
        backup.mkdir(mode=0o700)
        for row in admission.expected_map(deployed=True)['codex_projection']:
            name = row['name']
            before = context['before'][name]
            if describe(runtime / name) != before:
                raise ValueError('Target changed while preparing')
            strategy = row.get('strategy', 'symlink')
            if strategy == 'preserve':
                after[name] = before
            elif strategy == 'copy-managed':
                if (before['kind'] == 'directory' and not (runtime / '.dots-package.json').exists()
                        and not (first_adoption and name == 'rules')):
                    raise ValueError('An existing directory needs separate ownership review')
                after[name] = semantic(describe(ROOT / row['source']))
            else:
                raw = merged.encode() if name == 'config.toml' else SCOPE.read_regular(ROOT / row['source'])
                after[name] = {'kind': 'file', 'sha256': hashlib.sha256(raw).hexdigest(), 'size': len(raw)}
            if before['kind'] == 'file':
                raw = original_bytes if name == 'config.toml' else SCOPE.read_regular(runtime / name)
                if hashlib.sha256(raw).hexdigest() != before['sha256'] or describe(runtime / name) != before:
                    raise ValueError('Managed file changed during backup: ' + name)
                write(backup / name, raw, before['mode'])
            elif before['kind'] == 'directory' and 'files' in before:
                identity = copy_identity(runtime / name)
                copy_resource(runtime / name, backup / name)
                if (identity is None or copy_identity(runtime / name) != identity
                        or describe(backup / name) != before):
                    raise ValueError('Managed directory changed during backup')
                directory_identities[name] = identity
        (state / 'publisher-backups').mkdir(mode=0o700)
        plan = {'schema_version': 1, 'home': str(home), 'package_digest': context['package_digest'],
                'before': context['before'], 'expected': after, 'hook_toolchain': toolchain,
                'directory_identities': directory_identities}
        save(state / 'plan.json', plan)
        digest = hashlib.sha256(SCOPE.read_regular(state / 'plan.json')).hexdigest()
        sync_prepared_state(state, home, lock_fd)
        save(state / 'result.json', {'status': 'prepared', 'after': {}})
        sync_installation_directory(state)
    return {'schema_version': 1, 'status': 'prepared', 'plan_digest': digest, 'targets': len(after)}


def load_plan(state, digest, *, verified_context=None, package_root=None):
    context = SCOPE.context() if verified_context is None else verified_context
    if state != Path(context['state_dir']):
        raise ValueError('State directory does not belong to this package')
    raw = SCOPE.read_regular(state / 'plan.json')
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError('Plan digest mismatch')
    plan = json.loads(raw, object_pairs_hook=SCOPE.unique)
    fields = {'schema_version', 'home', 'package_digest', 'before', 'expected'}
    if (not isinstance(plan, dict) or not fields <= set(plan)
            or set(plan) - fields - {'hook_toolchain', 'directory_identities'}
            or type(plan['schema_version']) is not int or plan['schema_version'] != 1
            or plan['package_digest'] != context['package_digest'] or plan['home'] != context['home']
            or plan['before'] != context['before'] or set(plan['expected']) != set(plan['before'])):
        raise ValueError('Plan and package disagree')
    if 'directory_identities' in plan:
        pins = plan['directory_identities']
        managed = {name for name in COPY_DIRECTORIES if plan['before'].get(name, {}).get('kind') == 'directory'}
        if (type(pins) is not dict or set(pins) != managed
                or any(not isinstance(pin, list) or len(pin) != 2
                       or any(type(value) is not int or value < 0 for value in pin) for pin in pins.values())):
            raise ValueError('Invalid prepared directory identities')
    package_root = ROOT if package_root is None else package_root
    if 'hook_toolchain' in plan and plan['hook_toolchain'] != read_json(package_root / 'codex/scripts/.hook-toolchain.json'):
        raise ValueError('Plan and packaged hook toolchain identity disagree')
    return plan


def validate_recovery_metadata(result, state, plan):
    """Validate output-only recovery locations; never select an action from them."""
    if result['status'] == 'restoring' and 'inverse_copies' not in result:
        raise ValueError('Interrupted rollback lacks its copy inventory')
    if 'inverse_copies' in result:
        names = result['inverse_copies']
        if (result['status'] not in {'restoring', 'rolled_back'} or not isinstance(names, list)
                or any(type(name) is not str or name not in plan['before'] for name in names)
                or names != sorted(set(names))):
            raise ValueError('Invalid rollback copy inventory')
    for field, parent, directory_pattern, file_pattern in (
        ('retained_generation_path', Path(plan['home']) / '.codex',
         r'\.config\.toml\.recovery-[A-Za-z0-9_-]+', r'generation-[A-Za-z0-9_-]+\.toml'),
        ('rollback_retained_generation_path', state, r'\.restore-[A-Za-z0-9_-]+', r'config\.toml'),
    ):
        if field not in result:
            continue
        raw = result[field]
        if (field == 'rollback_retained_generation_path' and isinstance(raw, str)
                and raw == result.get('retained_generation_path')):
            continue  # Already validated against the forward slot boundary above.
        if not isinstance(raw, str):
            raise ValueError('Invalid retained generation path')
        path = Path(raw)
        if (not path.is_absolute() or '..' in path.parts or path.parent.parent != parent
                or not re.fullmatch(directory_pattern, path.parent.name)
                or not re.fullmatch(file_pattern, path.name)):
            raise ValueError('Invalid retained generation path')
    staged = result.get('staged_config_identity')
    if 'staged_config_identity' in result and ('retained_generation_path' not in result
            or not isinstance(staged, list) or len(staged) != 2
            or any(type(value) is not int or value < 0 for value in staged)):
        raise ValueError('Invalid staged configuration identity')


def load_result(state, plan, *, expected_digest=None, require_config_evidence=False):
    raw = SCOPE.read_regular(state / 'result.json')
    if expected_digest is not None and hashlib.sha256(raw).hexdigest() != expected_digest:
        raise ValueError('Rollback result digest mismatch')
    result = json.loads(raw, object_pairs_hook=SCOPE.unique)
    fields = {'status', 'after'}
    optional = {'retained_generation_path', 'rollback_retained_generation_path',
                'staged_config_identity', 'recovering_partial_copies', 'inverse_copies'}
    if (not isinstance(result, dict) or not fields <= set(result) or set(result) - fields - optional
            or not isinstance(result['after'], dict)
            or result['status'] not in {'prepared', 'applying', 'failed', 'applied', 'restoring', 'rolled_back'}):
        raise ValueError('Invalid installation result')
    validate_recovery_metadata(result, state, plan)
    if (require_config_evidence and result['status'] == 'applied'
            and not same(plan['before']['config.toml'], plan['expected']['config.toml'])
            and not {'retained_generation_path', 'staged_config_identity'} <= result.keys()):
        raise ValueError('Applied config exchange lacks its recovery evidence')
    if 'recovering_partial_copies' in result and (
            result['status'] not in {'restoring', 'rolled_back'} or result['recovering_partial_copies'] is not True):
        raise ValueError('Invalid partial copy recovery marker')
    complete = result['status'] in {'applied', 'restoring', 'rolled_back'}
    if set(result['after']) != (set(plan['before']) if complete else set()):
        raise ValueError('Incomplete installation result')
    expected = {name: semantic(record) for name, record in plan['before'].items()} if result['status'] == 'rolled_back' else plan['expected']
    if complete and any(not same(record, expected[name]) and not (
            result['status'] == 'restoring' and semantic(record) == semantic(plan['before'][name]))
            for name, record in result['after'].items()):
        raise ValueError('Recorded result disagrees with the prepared plan')
    return result


def publish_desktop_review(path, raw):
    """Publish a complete proposal with no temporary hard link for readers to see."""
    with tempfile.TemporaryDirectory(prefix='.desktop-review-', dir=path.parent) as directory:
        staged = Path(directory) / path.name
        write(staged, raw)
        with contextlib.suppress(FileExistsError):
            rename_absent(staged, path)


def prepare_desktop_review(state, digest, *, before_write=None):
    """Write a private proposal only; printing its digest is not acceptance."""
    plan = load_plan(state, digest)
    result = load_result(state, plan)
    runtime = Path(plan['home']) / '.codex'
    original_record = plan['before']['config.toml']
    if result['status'] != 'applied' or original_record['kind'] not in {'file', 'absent'}:
        raise ValueError('Desktop review requires an applied installation with a file or absent baseline')
    current = {name: describe(runtime / name) for name in plan['before']}
    if (any(semantic(current[name]) != semantic(record) for name, record in result['after'].items()
            if name != 'config.toml') or current['config.toml']['kind'] != 'file'
            or current['config.toml']['mode'] != result['after']['config.toml']['mode']):
        raise ValueError('Desktop review cannot accept other managed changes')
    backup = state / 'backups/config.toml'
    if original_record['kind'] == 'absent':
        if os.path.lexists(backup):
            raise ValueError('Absent config baseline must not have a backup')
        original = ''
    else:
        original = SCOPE.read_regular(backup).decode()
    installed = update_desktop_text(
        SCOPE.read_regular(ROOT / 'codex/config.toml').decode(),
        original if original_record['kind'] == 'file' else SCOPE.read_regular(ROOT / 'codex/config.toml').decode())
    installed = prepared_desktop_text(state, installed)
    compat = module('desktop_review', ROOT / 'codex/scripts/desktop_compatibility.py')
    if (compat.sha(installed.encode()) != plan['expected']['config.toml']['sha256']
            or original_record['kind'] == 'file' and compat.sha(original.encode()) != original_record['sha256']):
        raise ValueError('Desktop review baseline or backup changed')
    observed = SCOPE.read_regular(runtime / 'config.toml').decode()
    changes = compat.delta(installed, observed, hook_source=str(runtime / 'hooks.json'))
    proposal = {'schema_version': 1, 'state_dir': str(state), 'home': plan['home'],
        'package_digest': plan['package_digest'], 'plan_digest': digest,
        'installed': installed, 'observed': observed, 'original': original,
        'rollback': compat.reviewed_rollback(original, installed, changes,
                                             baseline_kind=original_record['kind']), 'changes': changes}
    raw = (json.dumps(proposal, sort_keys=True, indent=2) + '\n').encode()
    if len(raw) > compat.MAX_REVIEW_BYTES:
        raise ValueError('Desktop review exceeds the private review size limit')
    if {name: describe(runtime / name) for name in plan['before']} != current:
        raise ValueError('Managed state changed while proposing Desktop compatibility')
    if before_write is not None:
        before_write(proposal)
    review_digest = compat.sha(raw)
    legacy = state / 'desktop-review.json'
    if compat.review_path(state, review_digest) == legacy:
        if not os.path.lexists(legacy):
            publish_desktop_review(legacy, raw)
        try:
            legacy_matches = compat.sha(SCOPE.read_regular(legacy, compat.MAX_REVIEW_BYTES)) == review_digest
        except (FileNotFoundError, ValueError):
            legacy_matches = False
        if not legacy_matches:
            addressed = state / f'desktop-review-{review_digest}.json'
            if not os.path.lexists(addressed):
                publish_desktop_review(addressed, raw)
    compat.load(legacy, review_digest, state=state, plan_digest=digest, plan=plan)
    return {'schema_version': 1, 'status': 'proposal_only', 'review_sha256': review_digest,
            'changed_paths': [row['path'] for row in changes]}


def reviewed_desktop(state, digest, plan, review_digest):
    if not review_digest:
        return None
    compat = module('desktop_review', ROOT / 'codex/scripts/desktop_compatibility.py')
    return compat.load(state / 'desktop-review.json', review_digest,
                       state=state, plan_digest=digest, plan=plan)


def verify_unstaged_config(runtime, before, result, rollback):
    if before['kind'] != 'absent':
        if not rollback or result.get('status') not in {'applying', 'failed'}:
            return None
        live = describe(runtime / 'config.toml')
        if live != before:
            raise ValueError('Runtime configuration changed without a staged generation receipt')
        return live, before
    live = describe(runtime / 'config.toml')
    if live != before:
        raise ValueError('First runtime configuration has no staged generation receipt')
    return live, before


def valid_config_exchange(live, parked, before, is_staged, restored_slot):
    if live == before and is_staged(parked):
        return True
    if is_staged(live) and parked == before:
        return True
    return (restored_slot and semantic(live) == semantic(before) and parked == before
            and is_staged(describe(Path(restored_slot))))


def verify_retained_config(runtime, plan, result, slot, rollback):
    before = plan['before']['config.toml']
    expected = dict(plan['expected']['config.toml'], mode=0o600)
    live = describe(runtime / 'config.toml')
    parked = describe(slot)
    is_staged = functools.partial(matches_staged_config, result.get('staged_config_identity'), expected)
    restored = result.get('rollback_retained_generation_path') if rollback else None
    if valid_config_exchange(live, parked, before, is_staged, restored):
        return live, parked
    if same(live, expected) and parked != before:
        raise ValueError(f'Retained runtime configuration differs from the prepared generation: {slot}')
    raise ValueError(f'Staged runtime configuration identity differs; retained generation remains at {slot}')


def matches_staged_config(staged, expected, record):
    return (staged is not None and [record.get('device'), record.get('inode')] == staged
            and same(record, expected))


def verify_config_recovery(runtime, plan, result, *, rollback=False):
    retained = result.get('retained_generation_path')
    before = plan['before']['config.toml']
    if retained is None:
        return verify_unstaged_config(runtime, before, result, rollback)
    return verify_retained_config(runtime, plan, result, Path(retained), rollback)


def recover_installation(state, runtime, plan):
    project_review = (read_json(ROOT / MACHINE_POLICY).get('project_review')
                      if (ROOT / MACHINE_POLICY).exists() else None)
    if project_review is not None and 'aikido_launcher' in project_review:
        # The predecessor toolchain must still be recoverable at publication.
        verify_aikido_toolchain(project_review['aikido_launcher'], plan['hook_toolchain'])
    recover_rename_permissions(state, runtime)
    recover_copied_publication(state, runtime, plan['before'], plan['expected'])
    return project_review, load_result(state, plan)


def verify_project_origin(state, plan, project_review):
    origin = read_json(state / 'origin.json')
    if (origin['revision'] != project_review['source_revision']
            or project_review.get('reviewed_source_tree', origin['tree']) != origin['tree']):
        raise ValueError('Reviewed project trust source differs from its prepared revision')
    verify_previous(Path(plan['home']), project_review=project_review)


def verify_prepared_home(state, plan, project_review):
    context = SCOPE.context()
    if (ROOT / HELPER_ADOPTION).exists():
        checked_helper_overlay(Path(plan['home']), context['mode'], read_json(ROOT / HELPER_ADOPTION))
    verify_machine_predecessor(Path(plan['home']), context)
    if (ROOT / FIRST_ADOPTION).exists():
        proof = read_json(ROOT / FIRST_ADOPTION)['proof']
        if 'previous_plan_sha256' in proof:
            managed_adoption_predecessor(Path(plan['home']), proof)
    if project_review is not None:
        verify_project_origin(state, plan, project_review)


def check_apply_predecessor(state, runtime, plan, result, project_review):
    descriptor_path = ROOT / 'codex/.previous-desktop-review.json'
    transition = policy_transition()
    if (ROOT / MACHINE_POLICY).exists() and os.path.lexists(runtime / 'AGENTS.override.md'):
        raise ValueError('Global instruction override needs review before applying')
    if result['status'] == 'prepared':
        verify_prepared_home(state, plan, project_review)
    else:
        validate_rollback_predecessor(state, plan)
    verify_apply_transition(plan, result, transition, descriptor_path)


def verify_apply_transition(plan, result, transition, descriptor_path):
    if transition:
        validate_policy_transition(Path(plan['home']), transition,
            SCOPE.read_regular(ROOT / 'codex/config.toml').decode(),
            check_runtime=result['status'] == 'prepared')
    if descriptor_path.exists():
        descriptor = read_json(descriptor_path)
        load_previous_review(descriptor, Path(plan['home']))
        if result['status'] == 'prepared' and not transition:
            verify_previous(Path(plan['home']), descriptor)


def check_target(runtime, name, before, expected):
    actual = describe(runtime / name)
    # Config and hooks have dedicated recovery receipts.
    unchanged_hook = name == 'hooks.json' and same(before, expected)
    if actual != before and (unchanged_hook or not same(actual, expected)):
        raise ValueError('Target changed after preparation; no repair attempted')


def admit_copies(state, runtime, plan, copy_rows):
    admitted_copies = {}
    for name, before in plan['before'].items():
        if name in copy_rows:
            admitted_copies[name] = verify_copy_generation(
                state, runtime / name, before, plan['expected'][name],
                prepared_identity=plan.get('directory_identities', {}).get(name))
        else:
            check_target(runtime, name, before, plan['expected'][name])
        verify_managed_backup(state, name, before)
    return admitted_copies


class InstallationPublication:
    """Own one locked apply attempt, including the durable exchange receipt."""

    def __init__(self, state, runtime, plan, result):
        self.state = state
        self.runtime = runtime
        self.plan = plan
        self.admission = module('installation_preflight', ROOT / 'codex/scripts/admit-policy-fixture.py')
        self.copy_rows = managed_copy_rows(self.admission)
        self.admitted = admit_copies(state, runtime, plan, self.copy_rows)
        self.config_recovery = verify_config_recovery(runtime, plan, result)
        verify_hook_recovery(state, runtime, plan)
        self.retained_generation = (Path(result['retained_generation_path'])
                                    if 'retained_generation_path' in result else None)
        self.staged_config_identity = result.get('staged_config_identity')
        self.diagnostic_slot = None
        self.verified_generations = {}

    def save_result(self, status, after):
        receipt = {'status': status, 'after': after}
        if self.retained_generation is not None:
            receipt['retained_generation_path'] = str(self.retained_generation)
            receipt['staged_config_identity'] = self.staged_config_identity
        save(self.state / 'result.json', receipt)

    def record_exchange_slot(self, path, identity):
        self.diagnostic_slot = path
        sync_installation_directory(path.parent)
        sync_installation_directory(self.runtime)
        self.retained_generation = path
        self.staged_config_identity = list(identity)
        self.save_result('applying', {})
        sync_installation_directory(self.state)

    def read_config(self, target):
        config_before = describe(target)
        initial_config = self.plan['before']['config.toml']
        if config_before != initial_config and (self.config_recovery is None or config_before != self.config_recovery[0]):
            raise ValueError('Runtime configuration changed without a staged generation receipt')
        original = SCOPE.read_regular(target) if config_before['kind'] == 'file' else None
        if (original is not None and hashlib.sha256(original).hexdigest() != config_before['sha256']
                or describe(target) != config_before):
            raise ValueError('Runtime configuration changed before publication')
        return config_before, original

    def prepare_config(self, canonical, original):
        merged = update_desktop_text(canonical.decode(),
            canonical.decode() if original is None else original.decode())
        merged = prepared_desktop_text(self.state, merged)
        if merged is None or not same({'kind': 'file', 'sha256': hashlib.sha256(
                merged.encode()).hexdigest(), 'size': len(merged.encode())}, self.plan['expected']['config.toml']):
            raise ValueError('Prepared canonical policy or Desktop state changed')
        self.repair._validate_canonical_snapshot(canonical.decode())
        validation_text, _ = normalized_desktop_update(merged, canonical.decode())
        self.repair._validate_runtime_snapshot(validation_text)
        verify_hook_toolchain(self.plan)
        return merged

    def stable_file_record(self, path):
        actual = describe(path)
        generation, content = self.repair._repair_file_snapshot(path)
        device, inode, mode, size, mtime, _ = generation
        pinned = {'kind': 'file', 'device': device, 'inode': inode, 'mode': stat.S_IMODE(mode),
                  'size': size, 'mtime_ns': mtime, 'sha256': hashlib.sha256(content).hexdigest()}
        if actual != pinned:
            raise ValueError('Runtime file generation changed during readback')
        self.verified_generations[path] = generation
        return pinned

    def verify_retained(self, path, name, label):
        before = self.plan['before'][name]
        if before['kind'] == 'absent':
            parked = describe(path)
            self.verified_generations[path] = None
        else:
            parked = self.stable_file_record(path)
        if parked != before:
            raise ValueError(f'Retained runtime {label} differs from the prepared generation')

    def publish_config(self, canonical):
        target = self.runtime / 'config.toml'
        config_before, original = self.read_config(target)
        merged = self.prepare_config(canonical, original)
        if original != merged.encode():
            expected_identity = (tuple(config_before[key] for key in
                ('device', 'inode', 'mode', 'mtime_ns')) if original is not None else None)
            self.retained_generation = self.repair._write_repair(target, merged, expected=original,
                expected_identity=expected_identity, unchanged=((ROOT / 'codex/config.toml', canonical),),
                record_staged_identity=self.record_exchange_slot)
        elif self.retained_generation is not None:
            self.verify_retained(self.retained_generation, 'config.toml', 'configuration')
        if self.retained_generation is not None:
            sync_installation_directory(self.retained_generation.parent)
            sync_installation_directory(target.parent)

    def publish(self, fd):
        sync_installation_directory(self.state)
        canonical = self.admission.preflight(ROOT / 'codex/projection-map.json')
        self.repair = module('installation_repair', ROOT / 'codex/scripts/repair-runtime-config-drift.py')
        self.publish_config(canonical)
        copied = {name: publish_copy(self.state, row, self.plan['expected'][name], self.plan['before'][name],
                                     self.repair, admitted=self.admitted[name])
                  for name, row in self.copy_rows.items()}
        sync_installation_directory(self.runtime)
        projector(self.state, '--repair', lock_fd=fd)
        return self.readback(copied)

    def check_hooks(self, observed, previous_hooks, exchanged_hooks):
        if exchanged_hooks or previous_hooks['kind'] == 'absent':
            hook_identity = read_json(self.state / 'publisher-backups/hooks-generation-identity.json')
            if ([observed['hooks.json'][key] for key in ('device', 'inode')] != hook_identity
                    or observed['hooks.json']['mode'] != 0o600):
                raise ValueError('Published runtime hook identity differs after exchange')
        elif observed['hooks.json'] != previous_hooks:
            raise ValueError('Unchanged runtime hook generation differs from preparation')

    def check_config(self, observed):
        initial_config = self.plan['before']['config.toml']
        if (self.retained_generation is not None or initial_config['kind'] == 'absent') and [
                observed['config.toml'][key] for key in ('device', 'inode')] != self.staged_config_identity:
            raise ValueError('Staged runtime configuration identity differs after exchange')
        if self.staged_config_identity is None and observed['config.toml'] != initial_config:
            raise ValueError('Unchanged runtime configuration generation differs from preparation')
        expected_mode = (initial_config['mode'] if same(initial_config, self.plan['expected']['config.toml'])
                         else 0o600)
        if observed['config.toml']['mode'] != expected_mode:
            raise ValueError('Published runtime configuration mode differs from the prepared mode')

    def check_copies(self, observed, copied):
        for name, generation in copied.items():
            stamps = {}
            verified = verify_copy_generation(self.state, self.runtime / name, self.plan['before'][name], self.plan['expected'][name],
                                              prepared_identity=generation[0], generations=stamps)
            if (verified != generation or observed[name] != generation[1]
                    or list(stamps[self.runtime / name][:2]) != verified[0]
                    or any(file_generation(path) != stamp for path, stamp in stamps.items())):
                raise ValueError(f'Managed copy changed before readback: {name}')
            self.verified_generations.update(stamps)
        for path, generation in self.verified_generations.items():
            if file_generation(path) != generation:
                raise ValueError('Runtime file changed after verified readback: ' + path.name)

    def observed_files(self):
        stable_names = ('config.toml', 'hooks.json')
        observed = {name: self.stable_file_record(self.runtime / name) for name in stable_names}
        observed.update({name: describe(self.runtime / name) for name in self.plan['expected'] if name not in stable_names})
        return observed

    def readback(self, copied):
        if self.retained_generation is not None:
            self.verify_retained(self.retained_generation, 'config.toml', 'configuration')
        previous_hooks = self.plan['before']['hooks.json']
        exchanged_hooks = previous_hooks['kind'] == 'file' and not same(previous_hooks, self.plan['expected']['hooks.json'])
        if exchanged_hooks or previous_hooks['kind'] == 'absent':
            self.verify_retained(self.state / 'publisher-backups/hooks-generation.json', 'hooks.json', 'hooks')
        observed = self.observed_files()
        self.check_hooks(observed, previous_hooks, exchanged_hooks)
        self.check_config(observed)
        if any(not same(observed[name], expected) for name, expected in self.plan['expected'].items()):
            raise ValueError('Managed readback failed')
        self.check_copies(observed, copied)
        return observed

    def record_failure(self, exc):
        recovery_path = self.diagnostic_slot or self.retained_generation
        try:
            self.save_result('failed', {})
        except OSError as receipt_error:
            location = f'; recovery file: {recovery_path}' if recovery_path is not None else ''
            raise ValueError(f'Installation failed: {exc}{location}; failed receipt could not be saved: {receipt_error}') from exc
        if recovery_path is not None:
            raise ValueError(f'Installation failed; retained generation remains at {recovery_path}: {exc}') from exc

    def execute(self, fd, digest):
        self.save_result('applying', {})
        try:
            observed = self.publish(fd)
            self.save_result('applied', observed)
            sync_installation_directory(self.state)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            self.record_failure(exc)
            raise
        retained = self.retained_generation if self.plan['before']['config.toml']['kind'] != 'absent' else None
        return {'schema_version': 1, 'status': 'applied', 'plan_digest': digest,
                'retained_generation_path': str(retained) if retained is not None else None}


def apply(state, digest):
    plan = load_plan(state, digest)
    verify_hook_toolchain(plan)
    runtime = Path(plan['home']) / '.codex'
    with installation_lock(Path(plan['home'])) as fd:
        project_review, result = recover_installation(state, runtime, plan)
        if result['status'] == 'applied':
            checked = check(state, digest)
            sync_installation_directory(state)
            return checked
        if result['status'] not in {'prepared', 'applying', 'failed'}:
            raise ValueError('Prepare a new plan after restoration')
        check_apply_predecessor(state, runtime, plan, result, project_review)
        return InstallationPublication(state, runtime, plan, result).execute(fd, digest)


def check(state, digest, review_digest=None):
    plan = load_plan(state, digest)
    verify_hook_toolchain(plan)
    result = load_result(state, plan, require_config_evidence=True)
    runtime = Path(plan['home']) / '.codex'
    review = reviewed_desktop(state, digest, plan, review_digest)
    after = dict(result['after'])
    if review:
        after['config.toml'] = dict(after['config.toml'],
            sha256=hashlib.sha256(review['observed'].encode()).hexdigest(),
            size=len(review['observed'].encode()))
    if (result['status'] != 'applied' or set(result['after']) != set(plan['before'])
            or any(semantic(describe(runtime / name)) != semantic(record) for name, record in after.items())):
        raise ValueError('Installed state changed or is incomplete')
    if review:
        # The normal projector still checks every resource. Only its config
        # reader receives the explicit content pin, never a blanket skip flag.
        with desktop_check_environment(state, review_digest):
            projector(state, '--check')
    else:
        projector(state, '--check')
    if 'staged_config_identity' in result:
        if not review:
            verify_config_recovery(runtime, plan, result)
        else:
            verify_reviewed_config_slot(result, plan)
    verify_hook_recovery(state, runtime, plan)
    admission = module('checked_copy_map', ROOT / 'codex/scripts/admit-policy-fixture.py')
    verify_parked_copies(state, runtime, plan, managed_copy_rows(admission), require_forward_journals=True)
    return {'schema_version': 1, 'status': 'applied', 'plan_digest': digest,
        'retained_generation_path': (result.get('retained_generation_path')
            if plan['before']['config.toml']['kind'] != 'absent' else None)}


def restore(state, digest, review_digest=None):
    previous_scope = sys.modules.get('migration_scope')
    migration = module('rollback_migration_scope', ROOT / 'codex/scripts/migration_scope.py')
    migration._DEPLOYMENT_MODULE = SCOPE
    sys.modules['migration_scope'] = migration
    try:
        return restore_selected(state, digest, review_digest)
    finally:
        SCOPE._ROLLBACK_ADMISSION = None
        if previous_scope is None:
            sys.modules.pop('migration_scope', None)
        else:
            sys.modules['migration_scope'] = previous_scope


def verify_reviewed_config_slot(result, plan):
    if ('staged_config_identity' in result
            and describe(Path(result['retained_generation_path'])) != plan['before']['config.toml']):
        raise ValueError('Retained runtime configuration differs from the prepared generation')


def verify_hook_recovery(state, runtime, plan, *, require_pin=False):
    slot = state / 'publisher-backups/hooks-generation.json'
    pin_path = slot.with_name('hooks-generation-identity.json')
    before = plan['before']['hooks.json']
    expected = plan['expected']['hooks.json']
    live, parked = describe(runtime / 'hooks.json'), describe(slot)
    pin = None
    if os.path.lexists(pin_path):
        pin = read_json(pin_path)
        if type(pin) is not list or len(pin) != 2 or any(type(value) is not int or value < 0 for value in pin):
            raise ValueError(f'Invalid staged hook identity at {pin_path}')
    if require_pin and pin is None:
        raise ValueError(f'Missing displaced hook identity at {pin_path}')
    if parked['kind'] == 'absent' and before['kind'] != 'absent':
        required = before['kind'] == 'file' and not same(before, expected) and same(live, expected)
        if pin is not None or required:
            raise ValueError(f'Pinned hook recovery slot is missing: {slot}')
        return None
    if before['kind'] == 'absent' and live == parked == before and pin is None:
        return live, parked
    expected = dict(expected, mode=0o600)

    def is_staged(record):
        return same(record, expected) and [record.get('device'), record.get('inode')] == pin

    if live == before and (is_staged(parked) or pin is None and same(parked, expected)):
        return live, parked
    if parked == before and is_staged(live):
        return live, parked
    raise ValueError(f'Hook generation conflict preserved at {slot}')


def restore_selected(state, digest, review_digest=None):
    plan = load_plan(state, digest)
    runtime = Path(plan['home']) / '.codex'
    with installation_lock(Path(plan['home'])):
        project_review = (read_json(ROOT / MACHINE_POLICY).get('project_review')
                          if (ROOT / MACHINE_POLICY).exists() else None)
        if project_review is not None and 'aikido_launcher' in project_review:
            verify_aikido_toolchain(project_review['aikido_launcher'], plan['hook_toolchain'], rollback=True)
        recover_rename_permissions(state, runtime)
        recover_copied_publication(state, runtime, plan['before'], plan['expected'])
        hook_recovery = verify_hook_recovery(state, runtime, plan)
        transition = policy_transition()
        usage_repair = transition.get('usage_directory_repair') if transition else None
        prepared_before = plan['before']
        if usage_repair is not None:
            # Preflight the exact inverse before restoring ANY managed target.
            SCOPE.usage_directory_pair(Path(plan['home']), usage_repair)
            plan = dict(plan, before=dict(plan['before'], **{'usage-data': usage_repair['old_link']}))
        result = load_result(state, plan, require_config_evidence=True)
        config_recovery = None
        status = result['status']
        verify_applied_config = (review_digest is None and
            (plan['before']['config.toml']['kind'] == 'absent' or 'staged_config_identity' in result))
        if (status in {'applying', 'failed'}
                or status == 'restoring' and 'staged_config_identity' in result
                or verify_applied_config and status in {'applied', 'restoring'}):
            config_recovery = verify_config_recovery(runtime, plan, result, rollback=True)
        validate_rollback_predecessor(state, plan)
        review = reviewed_desktop(state, digest, plan, review_digest)
        result_path = state / 'result.json'
        if review:
            if result['status'] != 'applied':
                raise ValueError('Desktop restoration needs the original applied receipt')
            verify_reviewed_config_slot(result, plan)
            result_path = state / ('desktop-' + review_digest + '-result.json')
            before = dict(plan['before'])
            before['config.toml'] = dict(before['config.toml'],
                kind='file', mode=before['config.toml'].get('mode', result['after']['config.toml']['mode']),
                sha256=hashlib.sha256(review['rollback'].encode()).hexdigest(),
                size=len(review['rollback'].encode()))
            after = dict(result['after'])
            after['config.toml'] = dict(after['config.toml'],
                sha256=hashlib.sha256(review['observed'].encode()).hexdigest(),
                size=len(review['observed'].encode()))
            plan = dict(plan, before=before, expected={name: semantic(row) for name, row in after.items()})
            if result_path.exists():
                # Reuse the same strict receipt parser for interrupted retries;
                # the original plan and result remain historical evidence.
                result = load_desktop_result(result_path, plan)
            else:
                result = {'status': 'applied', 'after': after}
        admission = module('rollback_copy_map', ROOT / 'codex/scripts/admit-policy-fixture.py')
        copy_rows = managed_copy_rows(admission)
        if os.path.lexists(copy_journal(state, True)):
            if result['status'] != 'restoring':
                raise ValueError('Managed copy recovery needs the original rollback receipt')
            recover_copied_publication(state, runtime, result['after'],
                {name: semantic(record) for name, record in plan['before'].items()}, rollback=True)
        recovery_metadata = {key: result[key] for key in (
            'retained_generation_path', 'rollback_retained_generation_path') if key in result}
        if config_recovery is not None and 'staged_config_identity' in result:
            recovery_metadata['staged_config_identity'] = result['staged_config_identity']
        if result['status'] == 'prepared':
            observed = {name: describe(runtime / name) for name in plan['before']}
            if observed != prepared_before:
                raise ValueError('Prepared targets changed; no restoration attempted')
            if usage_repair is None:
                save(state / 'result.json', {'status': 'rolled_back', 'after': observed, 'recovering_partial_copies': True, 'inverse_copies': []})
                sync_installation_directory(state)
                return {'schema_version': 1, 'status': 'rolled_back', 'writes': 0}
            result = {'status': 'restoring', 'after': observed, 'recovering_partial_copies': True}
        if result['status'] not in {'applied', 'restoring', 'rolled_back', 'applying', 'failed'}:
            raise ValueError('Invalid rollback state')
        observed = result['after']
        partial_apply = result['status'] in {'applying', 'failed'}
        recovering_partial_copies = partial_apply or result.get('recovering_partial_copies', False)
        verified_copies = {}
        inverse_copies = result.get('inverse_copies')
        if result['status'] == 'rolled_back':
            if inverse_copies is None:
                raise ValueError('Completed rollback lacks its copy inventory')
            if 'hooks.json' in inverse_copies:
                verify_hook_recovery(state, runtime, plan, require_pin=True)
            changed = verify_parked_copies(state, runtime, plan, plan['before'], rollback=True,
                completed_rollback=True, retained_config=recovery_metadata.get('rollback_retained_generation_path'),
                inverse_copies=inverse_copies)
            if changed is not None:
                if str(changed) != recovery_metadata.get('rollback_retained_generation_path'):
                    raise ValueError(f'Unrecorded changed config generation: {changed}')
                recovery_metadata['rollback_retained_generation_changed'] = True
        if result['status'] in {'applied', 'restoring', 'rolled_back'}:
            verify_parked_copies(state, runtime, plan, copy_rows,
                require_forward_journals=not recovering_partial_copies, required_forward_copies=inverse_copies or ())
        if partial_apply:
            verified_copies = {name: verify_copy_generation(
                state, runtime / name, plan['before'][name], plan['expected'][name],
                prepared_identity=plan.get('directory_identities', {}).get(name)) for name in copy_rows}
            observed = {name: (verified_copies[name][1] if name in verified_copies else describe(runtime / name))
                        for name in plan['before']}
            if any(semantic(record) != semantic(plan['before'][name]) and
                   not same(record, plan['expected'][name]) for name, record in observed.items()):
                raise ValueError('Interrupted targets changed; backup retained')
        current = {name: describe(runtime / name) for name in plan['before']}
        if result['status'] == 'restoring':
            already_restored = {name for name in inverse_copies or ()
                                if semantic(current[name]) == semantic(plan['before'][name])}
            verify_parked_copies(state, runtime, plan, plan['before'], rollback=True, inverse_copies=already_restored)
        if recovering_partial_copies and result['status'] == 'restoring':
            # Only copies that still need restoration must retain their exact forward generation.
            verified_copies = {name: verify_copy_generation(
                state, runtime / name, plan['before'][name], plan['expected'][name]) for name in copy_rows
                if semantic(current[name]) != semantic(plan['before'][name])}
        for name, generation in verified_copies.items():
            if (copy_identity(runtime / name), current[name]) != generation:
                raise ValueError(f'Managed copy changed before restoration: {name}')
        if config_recovery is not None and current['config.toml'] != config_recovery[0]:
            raise ValueError('Staged runtime configuration changed before restoration')
        if hook_recovery is not None and current['hooks.json'] != hook_recovery[0]:
            raise ValueError('Hook generation changed before restoration')
        forward_config = recovery_metadata.get('retained_generation_path')
        original_config = plan['before']['config.toml']
        parked_predecessor = (forward_config is not None and original_config['kind'] == 'file' and not review
                              and describe(Path(forward_config)) == original_config)
        if (parked_predecessor and current['config.toml'] != original_config
                and semantic(current['config.toml']) == semantic(original_config)):
            raise ValueError(f'Predecessor config inode remains parked at {forward_config}')
        for name, before in plan['before'].items():
            if semantic(current[name]) != semantic(before) and semantic(current[name]) != semantic(observed[name]):
                raise ValueError('Newer managed state detected; backup retained')
        for name, before in plan['before'].items():
            if semantic(current[name]) != semantic(before) and not (review and name == 'config.toml'):
                verify_managed_backup(state, name, before)
        if result['status'] == 'rolled_back':
            sync_installation_directory(state)
            return {'schema_version': 1, 'status': 'rolled_back', 'plan_digest': digest, **recovery_metadata}
        if inverse_copies is None:
            # Capture only copies this rollback must displace. Keep this intent across interruptions.
            journalled = set(copy_rows) | ({'config.toml', 'hooks.json'} & plan['before'].keys())
            inverse_copies = sorted(name for name in journalled
                if semantic(current[name]) != semantic(plan['before'][name]))
        observed = current  # Bind exchanges to this verified generation, including prior rollback copies.

        def save_restoring():
            record = {'status': 'restoring', 'after': observed, 'inverse_copies': inverse_copies, **recovery_metadata}
            if recovering_partial_copies:
                record['recovering_partial_copies'] = True
            save(result_path, record)
            sync_installation_directory(state)

        save_restoring()
        repair = module('restoration_exchange', ROOT / 'codex/scripts/repair-runtime-config-drift.py')
        for name, before in reversed(list(plan['before'].items())):
            target = runtime / name
            original = copy_identity(target)
            actual = describe(target)
            if name in verified_copies and (original, actual) != verified_copies[name]:
                raise ValueError(f'Managed copy changed during restoration: {name}')
            if name == 'hooks.json' and hook_recovery is not None and verify_hook_recovery(state, runtime, plan) != hook_recovery:
                raise ValueError('Hook generation changed during restoration')
            if name == 'config.toml' and config_recovery is not None:
                if verify_config_recovery(runtime, plan, result, rollback=True) != config_recovery:
                    raise ValueError('Staged runtime configuration changed during restoration')
            reuse_config = name == 'config.toml' and parked_predecessor
            if semantic(actual) == semantic(before):
                if reuse_config and actual != before:
                    raise ValueError(f'Predecessor config inode remains parked at {forward_config}')
                continue
            if actual != observed[name]:
                raise ValueError('Target changed during restoration')
            if before['kind'] == 'absent':
                if name == 'config.toml':
                    def record_retired_config(path):
                        recovery_metadata['rollback_retained_generation_path'] = str(path)
                        save_restoring()
                    retire_created_target(target, state, observed[name], identity=original,
                                          before_move=record_retired_config)
                elif name == 'hooks.json' and hook_recovery is not None:
                    retire_created_target(target, state, observed[name], identity=original,
                                          recovery_slot=state / 'publisher-backups/hooks-generation.json')
                else:
                    retire_created_target(target, state, observed[name], identity=original)
                continue
            if name == 'usage-data' and usage_repair is not None:
                if SCOPE.usage_directory_pair(Path(plan['home']), usage_repair) != 'migrated':
                    raise ValueError('Usage repair changed before restoration')
                SCOPE.exchange_usage_directory(Path(plan['home']), usage_repair)
                if SCOPE.usage_directory_pair(Path(plan['home']), usage_repair) != 'original':
                    raise ValueError('Usage restoration readback failed')
                continue
            reuse_hook = name == 'hooks.json' and hook_recovery is not None and hook_recovery[1] == before
            if reuse_hook:
                staging = state / 'publisher-backups'
                staged = staging / 'hooks-generation.json'
            elif reuse_config:
                staged = Path(forward_config)
                staging = staged.parent
            else:
                staging = Path(tempfile.mkdtemp(prefix='.restore-', dir=state))
                staged = staging / name
                if before['kind'] == 'symlink':
                    staged.symlink_to(before['link'])
                elif before['kind'] == 'file':
                    raw = (review['rollback'].encode() if review and name == 'config.toml'
                           else SCOPE.read_regular(state / 'backups' / name))
                    if hashlib.sha256(raw).hexdigest() != before['sha256']:
                        raise ValueError('Managed backup changed')
                    write(staged, raw, before['mode'])
                elif before['kind'] == 'directory' and 'files' in before:
                    copy_resource(state / 'backups' / name, staged)
                    if describe(staged) != before:
                        raise ValueError('Managed directory backup changed')
                else:
                    raise ValueError('Runtime directories are never replaced')
            retain_config = name == 'config.toml' and actual['kind'] == 'file'
            if retain_config:
                recovery_metadata['rollback_retained_generation_path'] = str(staged)
                save_restoring()
            if copy_identity(target) != original or describe(target) != actual:
                raise ValueError('Target changed before restoration exchange')
            replacement = ([before['device'], before['inode']] if reuse_config or reuse_hook
                           else copy_identity(staged))
            sync_installation_directory(staging)
            record_copied_publication(state, staging, name, original, replacement, rollback=True,
                                      config_slot=staged.name if reuse_config else None)
            with renameable_directories(state, staged, target):
                if (reuse_config or reuse_hook) and describe(staged) != before:
                    raise ValueError(f'Parked predecessor changed before restoration: {staged}')
                if name == 'config.toml' and config_recovery is not None:
                    if verify_config_recovery(runtime, plan, result, rollback=True) != config_recovery:
                        raise ValueError('Staged runtime configuration changed before exchange')
                if name == 'hooks.json' and hook_recovery is not None and verify_hook_recovery(state, runtime, plan) != hook_recovery:
                    raise ValueError('Hook generation changed before restoration exchange')
                repair._exchange_paths(staged, target)
            if name == 'config.toml' and config_recovery is not None:
                verify_config_recovery(runtime, plan, recovery_metadata, rollback=True)
            recover_copied_publication(state, runtime, {name: observed[name]},
                                      {name: semantic(before)}, rollback=True)
        if config_recovery is not None:
            verify_config_recovery(runtime, plan, recovery_metadata, rollback=True)
        if hook_recovery is not None or 'hooks.json' in inverse_copies:
            verify_hook_recovery(state, runtime, plan, require_pin='hooks.json' in inverse_copies)
        restored = {name: describe(runtime / name) for name in plan['before']}
        if any(semantic(restored[name]) != semantic(before) for name, before in plan['before'].items()):
            raise ValueError('Restoration readback failed')
        verify_parked_copies(state, runtime, plan, copy_rows,
            require_forward_journals=not recovering_partial_copies, required_forward_copies=inverse_copies)
        verify_parked_copies(state, runtime, plan, plan['before'], rollback=True,
                             retained_config=recovery_metadata.get('rollback_retained_generation_path'),
                             inverse_copies=inverse_copies)
        completed = {'status': 'rolled_back', 'after': restored, 'inverse_copies': inverse_copies, **recovery_metadata}
        if recovering_partial_copies:
            completed['recovering_partial_copies'] = True
        save(result_path, completed)
        sync_installation_directory(state)
    return {'schema_version': 1, 'status': 'rolled_back', 'plan_digest': digest, **recovery_metadata}


def load_desktop_result(path, plan):
    result = read_json(path)
    fields = {'status', 'after'}
    if (not isinstance(result, dict) or not fields <= set(result)
            or set(result) - fields - {'rollback_retained_generation_path', 'inverse_copies'}
            or result['status'] not in {'restoring', 'rolled_back'}
            or not isinstance(result['after'], dict) or set(result['after']) != set(plan['before'])):
        raise ValueError('Invalid Desktop recovery receipt')
    validate_recovery_metadata(result, path.parent, plan)
    for name, row in result['after'].items():
        if (semantic(row) != semantic(plan['before'][name])
                and (result['status'] != 'restoring' or semantic(row) != plan['expected'][name])):
            raise ValueError('Desktop recovery receipt disagrees with the reviewed targets')
    return result


@contextlib.contextmanager
def desktop_check_environment(state, digest):
    names = ('DOTS_DESKTOP_REVIEW_STATE', 'DOTS_DESKTOP_REVIEW_SHA256')
    old = {name: os.environ.get(name) for name in names}
    try:
        os.environ.update(dict(zip(names, (str(state), digest))))
        yield
    finally:
        for name, value in old.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def verified_public_payload(state, *, formatting_review=False):
    """Authenticate the package before importing any of its executable files."""
    frozen = read_json(state / 'origin.json')
    if not isinstance(frozen, dict):
        raise ValueError('Source candidate changed; prepare again')
    historical = formatting_review and set(frozen) == {'root', 'files'}
    if historical:
        # Retain only the existing exact historical formatting-review route.
        # Ordinary preparation and recovery require the immutable tree receipt.
        expected = [{key: value for key, value in row.items() if key != 'git_object'}
                    for row in public_files(ROOT)]
        if frozen.get('files') != expected:
            for row in expected:
                prior_digest = FORMATTING_REVIEW_BASELINE.get(row['path'])
                if prior_digest:
                    row['sha256'] = prior_digest
        if (frozen['root'] != str(ROOT)
                or (frozen['files'] != expected
                    and SCOPE.identity(frozen['files']) not in FORMATTING_REVIEW_INVENTORY_DIGESTS)):
            raise ValueError('Source candidate changed; prepare again')
    elif frozen != source_candidate(ROOT, frozen.get('revision')):
        raise ValueError('Source candidate changed; prepare again')
    payload = state / 'payload'
    generated = {'codex/config.toml', 'codex/projection-map.json', 'codex/requirements.toml',
                 'codex/hooks/hooks.json', 'codex/.public-source.json', 'codex/.runtime-source.json'}
    if (payload / 'codex/scripts/.hook-toolchain.json').exists():
        generated.add('codex/scripts/.hook-toolchain.json')
    if (payload / 'codex/.previous-desktop-review.json').exists():
        generated.add('codex/.previous-desktop-review.json')
    if (payload / 'codex/.policy-transition.json').exists():
        generated.add('codex/.policy-transition.json')
    generated.update(name for name in (HELPER_ADOPTION, MACHINE_POLICY) if (payload / name).exists())
    if (payload / FIRST_ADOPTION).exists():
        generated.add(FIRST_ADOPTION)
        generated.update('codex/rules/' + name
                         for name in read_json(payload / FIRST_ADOPTION)['rule_targets'])
    generated.update('codex/' + name + '.config.toml' for name in (
        'docs', 'oss-local', 'oss-local-code', 'oss-local-fallback', 'oss-security', 'oss-cloud', 'oss-inspect'))
    generated.update('codex/rules/' + name for name in (
        'automation.rules', 'default.rules', 'foundation.rules', 'guard.rules', 'pr.rules', 'project.rules'))
    # Historical sealed recovery still accounts for the executable selected by its template.
    if b'@BRAID_COMMAND@' in SCOPE.read_regular(payload / 'codex/templates/hooks.json'):
        generated.add(packaged_braid(payload).relative_to(payload).as_posix())
    packaged_files = frozen['files'] if historical else packaged_source_files(frozen['files'])
    if any(row['path'] == PUBLIC_CONFIG for row in packaged_files):
        generated.add(PACKAGED_PUBLIC_CONFIG)
        original = next(row for row in packaged_files if row['path'] == PUBLIC_CONFIG)
        if hashlib.sha256(SCOPE.read_regular(payload / PACKAGED_PUBLIC_CONFIG)).hexdigest() != original['sha256']:
            raise ValueError('Packaged shared config differs from the reviewed Git source')
    actual_files = {row['path'] for row in SCOPE.fingerprint(payload)}
    if actual_files != {row['path'] for row in packaged_files} | generated:
        raise ValueError('Packaged file inventory changed')
    if read_json(payload / 'codex/.public-source.json') != frozen['files']:
        raise ValueError('Captured public-source inventory changed')
    for row in packaged_files:
        if row['path'] not in generated and hashlib.sha256(SCOPE.read_regular(payload / row['path'])).hexdigest() != row['sha256']:
            raise ValueError('Packaged public source changed')
    return read_json(payload / 'codex/.deployment.json')


def prepare_formatting_review(args, state, *, presentation=False):
    """External source recovery proposes a pin; it never accepts or repairs."""
    pins = (args.plan_digest, args.package_digest, args.expected_config_sha256, args.observed_config_sha256)
    if any(not isinstance(pin, str) or len(pin) != 64 or
           any(char not in '0123456789abcdef' for char in pin) for pin in pins):
        raise ValueError('Formatting review needs exact plan, package, expected and observed pins')
    marker = verified_public_payload(state, formatting_review=True)
    if marker['package_digest'] != args.package_digest:
        raise ValueError('Formatting review package pin mismatch')
    # Execute the trusted source implementation, not the historical installer.
    inspector = module('formatting_review_source', ROOT / 'codex/scripts/install-codex.py')
    inspector.ROOT = state / 'payload'
    inspector.SCOPE.ROOT = inspector.ROOT
    inspector.SCOPE.MARKER = inspector.ROOT / 'codex/.deployment.json'
    context = inspector.SCOPE.context()
    home = Path(context['home'])
    with inspector.installation_lock(home):
        plan = inspector.load_plan(state, args.plan_digest)
        if plan['expected']['config.toml']['sha256'] != args.expected_config_sha256:
            raise ValueError('Formatting review expected pin mismatch')
        runtime = home / '.codex'
        if inspector.SCOPE.read_regular(runtime / '.dots-package.json') != inspector.SCOPE.read_regular(
                inspector.ROOT / 'codex/.runtime-source.json'):
            raise ValueError('Formatting review is not the active installation')
        paths = [state / name for name in ('origin.json', 'plan.json', 'result.json',
                 'payload/codex/.deployment.json', 'backups/config.toml')]
        paths.append(runtime / '.dots-package.json')
        descriptor = inspector.ROOT / 'codex/.previous-desktop-review.json'
        prior_packages = []
        seen = {str(state)}
        while descriptor.exists():
            prior = inspector.read_json(descriptor)
            _, prior_plan, _ = inspector.load_previous_review(prior, home)
            prior_state = Path(prior['state_dir'])
            if str(prior_state) in seen or len(seen) >= 8:
                raise ValueError('Formatting review prior chain is cyclic or too deep')
            seen.add(str(prior_state))
            paths.append(descriptor)
            paths.extend(prior_state / name for name in (
                'plan.json', 'result.json', 'backups/config.toml',
                'payload/codex/.deployment.json'))
            compat = inspector.module('formatting_prior_desktop',
                inspector.ROOT / 'codex/scripts/desktop_compatibility.py')
            paths.append(compat.review_path(prior_state, prior['review_sha256']))
            prior_files = inspector.SCOPE.fingerprint(prior_state / 'payload')
            prior_marker = inspector.read_json(prior_state / 'payload/codex/.deployment.json')
            if (prior_files != prior_marker['files'] or
                    inspector.SCOPE.identity(prior_files) != prior_plan['package_digest']):
                raise ValueError('Formatting review prior package changed')
            prior_packages.append((prior_state / 'payload', prior_files))
            descriptor = prior_state / 'payload/codex/.previous-desktop-review.json'
        snapshots = {str(path): inspector.describe(path) for path in paths}
        files = inspector.SCOPE.fingerprint(inspector.ROOT)
        managed = {name: inspector.describe(runtime / name) for name in plan['before']}

        def revalidate(proposal):
            presentation_paths = {('desktop', 'appearanceDarkChromeTheme'),
                                  ('desktop', 'appearanceDarkCodeThemeId')}
            unexpected = (any(tuple(row['path']) not in presentation_paths for row in proposal['changes'])
                          if presentation else bool(proposal['changes']))
            if (unexpected or hashlib.sha256(proposal['observed'].encode()).hexdigest()
                    != args.observed_config_sha256):
                raise ValueError('Desktop recovery cannot accept unselected changes or different bytes')
            verified_public_payload(state, formatting_review=True)
            if ({str(path): inspector.describe(path) for path in paths} != snapshots
                    or inspector.SCOPE.fingerprint(inspector.ROOT) != files
                    or any(inspector.SCOPE.fingerprint(root) != rows for root, rows in prior_packages)):
                raise ValueError('Formatting review evidence changed during preparation')
            if {name: inspector.describe(runtime / name) for name in plan['before']} != managed:
                raise ValueError('Formatting review managed targets changed during preparation')

        previous_scope = sys.modules.get('migration_scope')
        try:
            sys.modules['migration_scope'] = module(
                'formatting_package_scope', inspector.ROOT / 'codex/scripts/migration_scope.py')
            return inspector.prepare_desktop_review(state, args.plan_digest, before_write=revalidate)
        finally:
            if previous_scope is None:
                sys.modules.pop('migration_scope', None)
            else:
                sys.modules['migration_scope'] = previous_scope


def validate_usage_previous(old, previous, home, args, proof=None):
    plan = old.load_plan(previous, args.previous_plan_digest)
    result = old.load_result(previous, plan)
    if plan['home'] != str(home) or result['status'] != 'applied':
        raise ValueError('Usage repair requires the pinned applied installation')
    for name, expected in result['after'].items():
        actual = describe(home / '.codex' / name)
        if name == 'usage-data' and proof is not None:
            if expected != proof['old_link']:
                raise ValueError('Usage repair differs from the recorded original link')
            SCOPE.usage_directory_pair(home, proof)
        elif name == 'config.toml':
            if (actual['kind'] != 'file' or actual['mode'] != expected['mode']
                    or actual['sha256'] != args.previous_observed_config_sha256):
                raise ValueError('Runtime settings changed before usage repair')
        elif semantic(actual) != semantic(expected):
            raise ValueError('Other managed runtime state changed before usage repair')
    return result


def repair_usage_directory(args):
    """Exchange one dangling retained link with a private directory, keeping both."""
    if args.mode == 'machine' and args.operation == 'repair-usage-directory':
        raise ValueError('Standalone live usage repair would invalidate active hook admission; '
                         'prepare an integrated migration before changing retained state')
    home = SCOPE.target_home(args.home, args.mode)
    state = SCOPE.physical(args.state_dir)
    if (not state.is_relative_to(home) or state == home or state.is_relative_to(home / '.codex')
            or state.is_relative_to(ROOT) or ROOT.is_relative_to(state)):
        raise ValueError('Usage repair requires a separate private state directory')
    with installation_lock(home):
        previous = SCOPE.physical(Path(read_json(home / '.codex/.dots-package.json')['state_dir']))
        if state == previous:
            raise ValueError('Usage repair cannot modify an installation package')
        runtime = home / '.codex/usage-data'
        proof_path = state / 'proof.json'
        inverse = args.operation == 'restore-usage-directory'
        if inverse and not proof_path.exists():
            raise ValueError('Usage restoration requires its existing repair proof')
        if state.exists():
            proof = read_json(proof_path)
        else:
            with transition_inspector(previous, args.previous_package_digest, args.previous_marker_sha256) as old:
                result = validate_usage_previous(old, previous, home, args)
                before = describe(runtime)
                if (before['kind'] != 'symlink' or before != result['after']['usage-data']
                        or os.path.lexists(runtime.parent / before['link'])):
                    raise ValueError('Usage repair requires the recorded dangling symlink')
                if hashlib.sha256(SCOPE.read_regular(home / '.codex/config.toml')).hexdigest() != args.previous_observed_config_sha256:
                    raise ValueError('Runtime settings changed before usage repair')
                target_parents = SCOPE.usage_target_parents(home, before['link'])
                state.mkdir(mode=0o700, parents=True)
                backup = state / 'usage-data'
                backup.mkdir(mode=0o700)
                info = backup.stat()
                proof = {'schema_version': 1, 'home': str(home), 'previous_state': str(previous),
                    'previous_package_digest': args.previous_package_digest,
                    'previous_plan_digest': args.previous_plan_digest,
                    'previous_marker_sha256': args.previous_marker_sha256,
                    'observed_config_sha256': args.previous_observed_config_sha256,
                    'backup': str(backup), 'old_link': before,
                    'parents': SCOPE.usage_directory_parents(home, backup),
                    'target_parents': target_parents,
                    'new_directory': {'device': info.st_dev, 'inode': info.st_ino,
                                      'uid': info.st_uid, 'mode': stat.S_IMODE(info.st_mode)}}
                save(proof_path, proof)
        if (proof['previous_state'] != str(previous)
                or proof['previous_package_digest'] != args.previous_package_digest
                or proof['previous_plan_digest'] != args.previous_plan_digest
                or proof['previous_marker_sha256'] != args.previous_marker_sha256
                or proof['observed_config_sha256'] != args.previous_observed_config_sha256
                or hashlib.sha256(SCOPE.read_regular(home / '.codex/config.toml')).hexdigest() != proof['observed_config_sha256']):
            raise ValueError('Usage repair identity or settings changed')
        pair = SCOPE.usage_directory_pair(home, proof)
        with transition_inspector(previous, args.previous_package_digest, args.previous_marker_sha256,
                                  proof if pair == 'migrated' else None) as old:
            validate_usage_previous(old, previous, home, args, proof)
            desired = 'original' if inverse else 'migrated'
            if pair != desired:
                SCOPE.exchange_usage_directory(home, proof)
        if SCOPE.usage_directory_pair(home, proof) != desired:
            raise ValueError('Usage repair readback failed')
        status = 'rolled_back' if inverse else 'applied'
        save(state / 'result.json', {'status': status, 'proof_sha256': hashlib.sha256(SCOPE.read_regular(proof_path)).hexdigest()})
        return {'schema_version': 1, 'status': status, 'proof': str(proof_path)}


INSTRUCTION_PROMPTS = (
    ('developer_instructions',), ('project_doc_max_bytes',), ('project_doc_fallback_filenames',),
    ('project_root_markers',),
    ('desktop', 'git-commit-instructions'), ('desktop', 'git-pr-instructions'),
    ('desktop', 'git-pr-watch-instructions'),
)


GUIDANCE_METADATA = {
    'codex/templates/guidance-provenance.json', 'codex/templates/reconciliation-provenance.json',
}


def instruction_delta(root, old, new):
    """Admit only guidance changes across the entire installed-to-reviewed delta."""
    changed = set(git_output(root, 'diff', '--name-only', '-z', '--no-renames', old, new,
                             '--').split('\0')) - {''}
    template = 'codex/config.toml'
    documents = {path for path in changed
                 if path == 'codex/AGENTS.md' or path.startswith('codex/instructions/') and path.endswith('.md')}
    if changed - documents - GUIDANCE_METADATA - {template}:
        raise ValueError('Reviewed revision also changes files outside canonical instructions')
    prompts_changed = False
    if template in changed:
        before, after = (tomllib.loads(git_output(root, 'show', revision + ':' + template)) for revision in (old, new))
        if after.get('project_doc_fallback_filenames') != [
            'AGENT.md', 'CONTRIBUTING.md', 'CODESTYLE.md', 'ARCHITECTURE.md', 'ALGORITHM.md',
        ]:
            raise ValueError('Reviewed instruction fallback names must preserve canonical order and membership')
        compat = module('instruction_prompt_delta', root / 'codex/scripts/desktop_compatibility.py')
        for path in INSTRUCTION_PROMPTS:
            prior = compat.get(before, path)
            current = compat.get(after, path)
            if not compat.equal(prior, current):
                if not prior['present'] or not current['present'] or type(prior['value']) is not type(current['value']):
                    raise ValueError('Reviewed instruction prompt changed its type or shape')
                prompts_changed = True
                compat.put(after, path, prior)
        if not compat.equal(before, after):
            raise ValueError('Reviewed revision also changes configuration outside canonical instructions')
    return bool(documents or prompts_changed)


def instruction_predecessor(home, revision):
    reference = home / '.codex/.dots-package.json'
    state = SCOPE.physical(Path(read_json(reference)['state_dir']))
    if state == home or not state.is_relative_to(home) or state.is_relative_to(home / '.codex'):
        raise ValueError('Instruction update predecessor leaves its private boundary')
    plan = read_json(state / 'plan.json')
    sealed_state(state, home, package_digest=plan['package_digest'])
    origin = read_json(state / 'origin.json')
    files = read_json(state / 'payload/codex/.public-source.json')
    old = origin['revision']
    if not git_object_id(old) or files != origin['files']:
        raise ValueError('Installed source origin does not match the sealed package')
    records = git_output(ROOT, 'ls-tree', '-rz', '--full-tree', old, text=False).split(b'\0')
    expected = sorted(
        f"{'100755' if row['mode'] == 0o755 else '100644'} blob {row['git_object']}\t{row['path']}".encode()
        for row in files)
    if sorted(record for record in records if record) != expected:
        raise ValueError('Installed commit differs from its sealed source inventory')
    if git_output(ROOT, 'rev-parse', '--verify', 'refs/remotes/origin/main').strip() != revision:
        raise ValueError('Instruction update requires the exact reviewed origin/main tip')
    if git_output(ROOT, 'remote', 'get-url', 'origin').strip() not in {
            'https://github.com/jscraik/dots', 'https://github.com/jscraik/dots.git', 'git@github.com:jscraik/dots.git'}:
        raise ValueError('Instruction update origin must be the canonical Dots repository')
    git_output(ROOT, 'merge-base', '--is-ancestor', old, revision)
    return old, state



def verify_instruction_policy(generated, previous, payload, *, project_additions=(), studio_catalogs=None,
                              braid_retirement=False, aikido_launcher=None, studio_shared=False):
    """Block changed private bindings outside the guidance delta."""
    compat = module('installed_instruction_delta', ROOT / 'codex/scripts/desktop_compatibility.py')
    previous_payload = previous / 'payload'
    model_catalogs = {'oss-local': 'value_0134', 'oss-security': 'value_0137', 'oss-inspect': 'value_0142'}
    for name, text in generated.items():
        filename = 'config.toml' if name == 'config' else name + '.config.toml'
        old = tomllib.loads(SCOPE.read_regular(previous_payload / 'codex' / filename).decode())
        new = tomllib.loads(text)
        relocations = {('mcp_servers', 'aikido', 'command'): 'value_0070'}
        if name == 'config':
            if aikido_launcher is not None:
                old['mcp_servers']['aikido']['command'] = str(aikido_launcher)
            relocations[('experimental_compact_prompt_file',)] = 'value_0002'
        if name in model_catalogs:
            relocations[('model_catalog_json',)] = model_catalogs[name]
        for path, binding in relocations.items():
            relative = 'codex/' + LOCAL_PACKAGE_BINDINGS[binding]
            before = {'present': True, 'value': str(previous_payload / relative)}
            after = {'present': True, 'value': str(payload / relative)}
            if compat.equal(compat.get(old, path), before) and compat.equal(compat.get(new, path), after):
                compat.put(new, path, before)
        if name == 'config':
            if studio_shared:
                shared = studio_shared_defaults(payload)
                for path in STUDIO_SHARED_PATHS:
                    if not compat.equal(compat.get(new, path), compat.get(shared, path)):
                        raise ValueError('Rendered Studio setting differs from signed shared policy')
                    compat.put(new, path, compat.get(old, path))
            if studio_catalogs is not None:
                for catalog, selection in studio_catalogs.items():
                    prior = old['marketplaces'][catalog]
                    if not compat.equal(new['marketplaces'][catalog], prior | selection):
                        raise ValueError('Generated Studio marketplace differs from its exact reviewed pin')
                    new['marketplaces'][catalog] = prior
            if project_additions:
                old.setdefault('projects', {}).update(
                    {path: {'trust_level': 'trusted'} for path in project_additions})
            elif studio_catalogs is None and aikido_launcher is None:
                for path in INSTRUCTION_PROMPTS:
                    compat.put(new, path, compat.get(old, path))
        if braid_retirement:
            retired = (('personality',), ('features', 'multi_agent'), ('features', 'personality'),
                       ('features', 'realtime_conversation'))
            prior_template = read_json(previous_payload / 'codex/templates/policy-bundle.json')[name]
            for key in retired:
                previous_value = compat.get(old, key)
                if not compat.get(new, key)['present'] and compat.equal(
                        previous_value, compat.get(prior_template, key)):
                    compat.put(old, key, {'present': False})
        if not compat.equal(old, new):
            raise ValueError('Rendered policy changed beyond reviewed settings')

def selected_compact_prompt(value, package):
    if not isinstance(value, str) or not value.strip():
        return None
    expected = package / 'instructions/compact-prompt.md'
    path = Path(value)
    if not path.is_absolute():
        return None
    if path == expected:
        return path
    if str(path).casefold() == str(expected).casefold():
        try:
            if path.samefile(expected):
                return path
        except OSError:
            pass
    return None


def verify_instruction_prompts(canonical, observed, compat, desktop_rows):
    if {'profile', 'profiles'} & observed.keys() or any(
           not compat.equal(compat.get(canonical, path), compat.get(observed, path))
           for path in INSTRUCTION_PROMPTS if path[0] != 'desktop'):
        raise ValueError('Live instruction settings differ from reviewed source')
    errors = compat.desktop_instruction_errors(canonical, observed, desktop_rows, STUDIO_INSTRUCTION_PATHS)
    if errors:
        raise ValueError('; '.join(errors))


def prepare_instruction_update(args):
    home = SCOPE.target_home(args.home, args.mode)
    source_candidate(ROOT, args.source_revision)
    with installation_lock(home, existing_only=True):
        old, state = instruction_predecessor(home, args.source_revision)
        runtime = home / '.codex'
        if os.path.lexists(runtime / 'AGENTS.override.md'):
            raise ValueError('Global instruction override needs review')
        if not instruction_delta(ROOT, old, args.source_revision):
            descriptor = previous_desktop_descriptor(home, args.previous_desktop_review_sha256)
            verified = verify_previous(home, descriptor, include_config=True)
            if verified is None:
                raise ValueError('Previous installation reference changed during instruction verification')
            reference, config_snapshot = verified
            if Path(json.loads(reference, object_pairs_hook=SCOPE.unique)['state_dir']) != state or config_snapshot is None:
                raise ValueError('Previous installation reference changed during instruction verification')
            compat = module('unchanged_instruction_gate', ROOT / 'codex/scripts/desktop_compatibility.py')
            machine = installed_machine_policy(home, verified_reference=reference)
            if machine is None:
                raise ValueError('Reviewed instruction update requires the pinned full machine installation')
            policy, before = machine
            verify_instruction_prompts(before, tomllib.loads(config_snapshot.decode()), compat, policy['desktop'])
            return {'schema_version': 1, 'status': 'unchanged', 'source_revision': args.source_revision}
        raw = SCOPE.read_regular(state / 'plan.json')
        args.instruction_state = state
        args.instruction_predecessor = {
            'reference_sha256': hashlib.sha256(SCOPE.read_regular(home / '.codex/.dots-package.json')).hexdigest(),
            'plan_sha256': hashlib.sha256(raw).hexdigest(),
        }
    return assemble(args)


def dispatch(args):
    if getattr(args, 'first_install_adoption', None) and (
            args.operation != 'prepare' or args.helper_adoption or args.reviewed_project_trust
            or args.previous_desktop_review_sha256 or (ROOT / 'codex/.deployment.json').exists()):
        raise ValueError('First adoption requires standalone source preparation')
    if getattr(args, 'reviewed_project_trust', None) and (
            args.operation != 'prepare' or getattr(args, 'helper_adoption', None)
            or args.previous_desktop_review_sha256 or (ROOT / 'codex/.deployment.json').exists()):
        raise ValueError('Reviewed project trust requires standalone source preparation')
    if getattr(args, 'helper_adoption', None) and (
            args.operation != 'prepare' or args.previous_desktop_review_sha256
            or (ROOT / 'codex/.deployment.json').exists()):
        raise ValueError('Helper adoption is valid only for source preparation')
    if args.previous_desktop_review_sha256 and args.operation not in {'prepare', 'prepare-instruction-update'}:
        raise ValueError('Previous Desktop review is valid only for preparation')
    state = SCOPE.physical(args.state_dir)
    if args.operation == 'rollback' and args.desktop_review_sha256:
        def admit_reviewed_recovery(data, usage_proof, original_result):
            plan = load_plan(state, args.plan_digest, verified_context=data)
            original_result = load_result(state, plan)
            if original_result.get('status') != 'applied' or usage_proof is None:
                raise ValueError('Reviewed recovery requires an applied usage transition')
            review = reviewed_desktop(state, args.plan_digest, plan, args.desktop_review_sha256)
            before = dict(plan['before'])
            before['usage-data'] = usage_proof['old_link']
            before['config.toml'] = dict(before['config.toml'],
                sha256=hashlib.sha256(review['rollback'].encode()).hexdigest(),
                size=len(review['rollback'].encode()))
            after = dict(original_result['after'])
            after['config.toml'] = dict(after['config.toml'],
                sha256=hashlib.sha256(review['observed'].encode()).hexdigest(),
                size=len(review['observed'].encode()))
            recovery_plan = dict(plan, before=before,
                                 expected={name: semantic(row) for name, row in after.items()})
            return load_desktop_result(state / ('desktop-' + args.desktop_review_sha256 + '-result.json'),
                                       recovery_plan)
        SCOPE._ROLLBACK_ADMISSION = admit_reviewed_recovery
    transition_inputs = (args.bindings_sha256, args.previous_plan_digest, args.previous_package_digest,
                         args.previous_marker_sha256, args.previous_expected_config_sha256,
                         args.previous_observed_config_sha256)
    if args.operation in {'repair-usage-directory', 'restore-usage-directory'}:
        if (ROOT / 'codex/.deployment.json').exists() or not all((args.home, args.mode,
                args.previous_plan_digest, args.previous_package_digest,
                args.previous_marker_sha256, args.previous_observed_config_sha256)):
            raise ValueError('Usage repair requires reviewed source and exact previous-generation pins')
        return repair_usage_directory(args)
    if args.operation == 'prepare-policy-update':
        if (ROOT / 'codex/.deployment.json').exists():
            raise ValueError('Policy updates require the reviewed source entrypoint')
        if not all((*transition_inputs, args.home, args.bindings, args.mode,
                    args.source_revision)):
            raise ValueError('Policy updates require explicit bindings, source revision and previous-generation pins')
        return assemble(args, policy_update=True)
    if args.operation == 'prepare-hooks':
        transition_inputs = (args.bindings_sha256, args.previous_plan_digest, args.previous_package_digest,
                             args.previous_expected_config_sha256, args.previous_observed_config_sha256)
        if not args.previous_marker_sha256:
            raise ValueError('Hook preparation requires --previous-marker-sha256')
    if any(transition_inputs):
        raise ValueError('Policy transition inputs are valid only for prepare-policy-update')
    if args.usage_directory_repair:
        raise ValueError('Usage repair proof is valid only for prepare-policy-update')
    if (args.operation == 'prepare-hooks' or args.operation in {'apply', 'check', 'rollback'}
            and os.path.lexists(state / HOOK_RELEASE_PLAN)):
        if (ROOT / 'codex/.deployment.json').exists() or args.desktop_review_sha256:
            raise ValueError('Hook releases require the reviewed source entrypoint')
        release = module('hook_release', ROOT / 'scripts/install-codex-hooks.py')
        return release.dispatch(args)
    if args.operation == 'prepare-instruction-update':
        if ((ROOT / 'codex/.deployment.json').exists()
                or not all((args.home, args.mode, args.bindings, args.source_revision))):
            raise ValueError('Instruction updates require the reviewed source and explicit installation inputs')
        return prepare_instruction_update(args)
    if args.operation in {'prepare-formatting-review', 'prepare-presentation-review'}:
        if (ROOT / 'codex/.deployment.json').exists():
            raise ValueError('Formatting recovery requires the reviewed source entrypoint')
        return prepare_formatting_review(args, state,
                                         presentation=args.operation == 'prepare-presentation-review')
    if (ROOT / 'codex/.deployment.json').exists():
        if args.operation == 'check-copy':
            return check_copy(args.name)
        if args.operation == 'check-projector-lock':
            context = SCOPE.context()
            value = os.environ.get('DOTS_INSTALLATION_LOCK_FD', '')
            if state != Path(context['state_dir']) or re.fullmatch(r'[0-9]+', value) is None:
                raise ValueError('Invalid inherited installation lock')
            try:
                with installation_lock(Path(context['home']), inherited_fd=int(value), existing_only=True):
                    return {'status': 'locked'}
            except (OSError, ValueError) as exc:
                raise ValueError('Invalid inherited installation lock') from exc
        if args.operation == 'prepare':
            return finish_prepare(state)
        if not args.plan_digest:
            raise ValueError('An exact prepared plan digest is required')
        if args.operation == 'prepare-desktop-review':
            return prepare_desktop_review(state, args.plan_digest)
        if args.desktop_review_sha256 and args.operation not in {'check', 'rollback'}:
            raise ValueError('Desktop review is only valid for explicit check or rollback')
        if args.operation == 'check':
            with installation_lock(Path(SCOPE.context()['home']), existing_only=True):
                return check(state, args.plan_digest, args.desktop_review_sha256)
        if args.operation == 'rollback':
            return restore(state, args.plan_digest, args.desktop_review_sha256)
        return apply(state, args.plan_digest)
    if args.operation == 'prepare':
        if not all((args.home, args.bindings, args.mode, args.source_revision)):
            raise ValueError('Preparation needs explicit home, bindings, mode and source revision')
        return assemble(args)
    # Never execute package code merely because a caller supplied its manifest.
    # Every public executable must still equal this trusted source candidate.
    frozen = read_json(state / 'origin.json')
    if not isinstance(frozen, dict) or frozen != source_candidate(ROOT, frozen.get('revision')):
        raise ValueError('Source candidate changed; prepare again')
    marker = verified_public_payload(state)
    payload = state / 'payload'
    # Rollback keeps its separate reviewed recovery route. Ordinary children
    # must never start a different selection before their plan checks run.
    toolchain = None
    if args.operation != 'rollback':
        plan = load_plan(state, args.plan_digest, verified_context=marker, package_root=payload)
        toolchain = plan.get('hook_toolchain')
        if not isinstance(toolchain, dict):
            raise ValueError('Prepared hook toolchain identity is missing or malformed')
        if SCOPE.identity(SCOPE.fingerprint(payload)) != plan['package_digest']:
            raise ValueError('Prepared package changed; refuse child execution')
    env = clean_environment(Path(marker['home']), payload, toolchain=toolchain)
    command = protected_python_command(payload / 'scripts/install-codex.py',
        args.operation, '--state-dir', state, '--plan-digest', args.plan_digest or '', toolchain=toolchain)
    if args.desktop_review_sha256:
        command.extend(('--desktop-review-sha256', args.desktop_review_sha256))
    result = subprocess.run(command,
        env=env, cwd=payload, capture_output=True, text=True, timeout=150, check=False)
    if result.returncode:
        save(state / 'diagnostic.json', {'stdout': result.stdout, 'stderr': result.stderr})
        raise ValueError('Installation refused; inspect the private diagnostic')
    return json.loads(result.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('prepare', 'apply', 'check', 'rollback', 'check-copy', 'check-projector-lock',
                                            'prepare-desktop-review', 'prepare-formatting-review',
                                            'prepare-presentation-review', 'prepare-policy-update', 'prepare-instruction-update',
                                            'prepare-hooks',
                                            'repair-usage-directory', 'restore-usage-directory'))
    parser.add_argument('--state-dir', type=Path, required=True)
    parser.add_argument('--home', type=Path)
    parser.add_argument('--bindings', type=Path)
    parser.add_argument('--helper-adoption', type=Path)
    parser.add_argument('--first-install-adoption', type=Path)
    parser.add_argument('--reviewed-project-trust', type=Path)
    # Older local updater jobs may still pass this option. It cannot select an executable.
    parser.add_argument('--braid-bin', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--mode', choices=('rehearsal', 'machine'))
    parser.add_argument('--source-revision')
    parser.add_argument('--release-source', type=Path,
                        help='Clean checkout of the signed active hook release for check or recovery')
    parser.add_argument('--record-device-recovery', action='store_true',
                        help='Verify active or partially exchanged hook targets and record a device change')
    parser.add_argument('--device-recovery-sha256',
                        help='Use the exact recorded device recovery for this hook release')
    parser.add_argument('--plan-digest')
    parser.add_argument('--name')
    parser.add_argument('--desktop-review-sha256')
    parser.add_argument('--previous-desktop-review-sha256')
    parser.add_argument('--package-digest')
    parser.add_argument('--expected-config-sha256')
    parser.add_argument('--observed-config-sha256')
    parser.add_argument('--bindings-sha256')
    parser.add_argument('--previous-plan-digest')
    parser.add_argument('--previous-package-digest')
    parser.add_argument('--previous-marker-sha256')
    parser.add_argument('--previous-expected-config-sha256')
    parser.add_argument('--previous-observed-config-sha256')
    parser.add_argument('--usage-directory-repair', type=Path)
    args = parser.parse_args()
    try:
        hook_release = (args.state_dir / HOOK_RELEASE_PLAN).is_file()
        if args.record_device_recovery and (not hook_release or args.operation != 'check'
                or args.device_recovery_sha256 is not None):
            raise ValueError('Only a check of the original hook release can record device recovery')
        if args.device_recovery_sha256 is not None and (not hook_release
                or args.operation not in {'apply', 'check', 'rollback'}
                or not re.fullmatch(r'[0-9a-f]{64}', args.device_recovery_sha256)):
            raise ValueError('Use a valid device recovery digest with an existing hook release')
        release_operations = {'check', 'rollback'} | ({'apply'} if args.device_recovery_sha256 else set())
        if args.release_source is not None and (args.operation not in release_operations or not hook_release):
            raise ValueError('--release-source requires an existing hook check, rollback or pinned recovery apply')
        result = dispatch(args)
    except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        print(json.dumps({'schema_version': 1, 'status': 'blocked', 'reason': str(error)}))
        return 1
    if args.mode == 'machine' and args.operation in {'prepare', 'prepare-policy-update', 'prepare-hooks'}:
        print('Before applying, review changed hooks and check which private checkouts need trust '
              'in ChatGPT Desktop on this Mac. After applying, complete any local approvals and run '
              'both fresh-session checks in codex/SYNC.md.', file=sys.stderr)
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
