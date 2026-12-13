"""Bind temporary rename permissions to open directories and a durable recovery journal."""

import contextlib
import os
import stat
import sys
from pathlib import Path

def state_identity(state):
    info = state.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError('Directory rename state changed')
    return [info.st_dev, info.st_ino]


def journal_device(state, data, verified_devices):
    """Bind a device change to the original state directory or a verified release."""
    if not isinstance(data, dict) or data.get('schema_version') != 2:
        return verified_devices
    recorded = data.pop('state_identity', None)
    current = state_identity(state)
    if (not isinstance(recorded, list) or len(recorded) != 2 or current is None
            or any(type(n) is not int or n < 0 for n in recorded) or recorded[1] != current[1]):
        raise ValueError('Directory rename state changed')
    data['schema_version'] = 1
    devices = (recorded[0], current[0])
    if verified_devices is not None and current[0] != verified_devices[1]:
        raise ValueError('Directory rename device differs from reviewed recovery')
    return devices


def rename_records(data):
    if (not isinstance(data, dict) or set(data) != {'schema_version', 'entries'}
            or data['schema_version'] != 1 or not isinstance(data['entries'], list)
            or not 1 <= len(data['entries']) <= 2):
        raise ValueError('Invalid directory rename journal')
    return data['entries']


def validate_rename_entry(entry):
    if (not isinstance(entry, dict) or set(entry) != {'device', 'inode', 'mode', 'paths'}
            or any(type(entry[key]) is not int or entry[key] < 0 for key in ('device', 'inode', 'mode'))
            or entry['mode'] > 0o777 or entry['mode'] & 0o022
            or not isinstance(entry['paths'], list) or not 1 <= len(entry['paths']) <= 2):
        raise ValueError('Invalid directory rename record')


def recovery_directory(path, state, runtime, parents, directories, physical):
    allowed = path.parent == runtime or (path.parent.parent == state and
        path.parent.name.startswith(('.copy-', '.restore-', '.restore-created-')))
    if not allowed or path.name not in directories:
        raise ValueError('Directory recovery path is not managed')
    physical(path.parent)
    if path.parent not in parents:
        parents.append(path.parent)


def directory_metadata(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return info if stat.S_ISDIR(info.st_mode) else None


def open_rename_directory(path, info, stack, message):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    stack.callback(os.close, fd)
    current = os.fstat(fd)
    if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
        raise ValueError(message)
    return fd, current


def match_rename_record(entry, state, runtime, parents, stack, directories, physical):
    validate_rename_entry(entry)
    matched = []
    for path in map(Path, entry['paths']):
        recovery_directory(path, state, runtime, parents, directories, physical)
        info = directory_metadata(path)
        if info and (info.st_dev, info.st_ino) == (entry['device'], entry['inode']):
            fd, current = open_rename_directory(path, info, stack, 'Directory recovery target changed')
            if current.st_uid != os.getuid() or stat.S_IMODE(current.st_mode) not in {entry['mode'], entry['mode'] | 0o200}:
                raise ValueError('Directory recovery target changed')
            matched.append(fd)
    if len(matched) != 1:
        raise ValueError('Directory recovery inode is missing or ambiguous')
    return matched[0], entry['mode']


def finish_rename(journal, parents, sync):
    for parent in parents:
        sync(parent)
    journal.unlink()
    sync(journal.parent)


def recovery_entries(journal, read_json, verified_devices):
    data = read_json(journal)
    legacy = isinstance(data, dict) and data.get('schema_version') == 1
    devices = journal_device(journal.parent, data, verified_devices)
    entries = rename_records(data)
    for entry in entries:
        validate_rename_entry(entry)
    if not devices:
        return entries
    old, new = devices
    if legacy and entries[0]['device'] == new:
        old = new
    if any(entry['device'] != old for entry in entries):
        raise ValueError('Directory recovery device changed')
    return [dict(entry, device=new) for entry in entries]


def recover_rename_permissions(state, runtime, directories, physical, read_json, sync, *, verified_devices=None, verify=None):
    journal = state / 'rename-modes.json'
    if not os.path.lexists(journal):
        return
    parents = []
    with contextlib.ExitStack() as stack:
        entries = recovery_entries(journal, read_json, verified_devices)
        opened = [match_rename_record(entry, state, runtime, parents, stack, directories, physical)
                  for entry in entries]
        if verify is not None:
            verify(entries)
        for fd, mode in opened:
            os.fchmod(fd, mode)
            os.fsync(fd)
        finish_rename(journal, parents, sync)


def rename_entries(paths, opened, stack):
    entries = []
    if sys.platform != 'darwin' and not sys.platform.startswith('linux'):
        return entries
    for path in paths:
        info = directory_metadata(path)
        if info is None:
            continue
        fd, current = open_rename_directory(path, info, stack, 'Managed directory changed before rename')
        mode = stat.S_IMODE(current.st_mode)
        opened.append((fd, mode))
        entries.append({'device': current.st_dev, 'inode': current.st_ino,
                        'mode': mode, 'paths': [str(p) for p in paths]})
    return entries


def restore_rename_modes(opened):
    error = None
    for fd, mode in reversed(opened):
        try:
            os.fchmod(fd, mode)
            os.fsync(fd)
        except OSError as caught:
            error = caught
    if error is not None:
        raise error


def cleanup_rename(opened, journal, paths, exchange_error, stack, sync):
    try:
        with stack:
            restore_rename_modes(opened)
        if journal is not None:
            finish_rename(journal, dict.fromkeys(path.parent for path in paths), sync)
    except OSError as cleanup_error:
        if exchange_error is not None:
            raise ValueError(f'{exchange_error}; directory rename cleanup failed: {cleanup_error}') from exchange_error
        raise


@contextlib.contextmanager
def renameable_directories(state, paths, save, sync):
    """Journal temporary rename modes and restore them by open inode."""
    journal = state / 'rename-modes.json'
    if os.path.lexists(journal):
        raise ValueError('Recover the previous directory rename before continuing')
    opened = []
    with contextlib.ExitStack() as stack:
        entries = rename_entries(paths, opened, stack)
        if entries:
            save(journal, {'schema_version': 2, 'state_identity': state_identity(state), 'entries': entries})
        with temporary_rename_modes(opened, journal if entries else None, paths, stack.pop_all(), sync):
            yield


@contextlib.contextmanager
def temporary_rename_modes(opened, journal, paths, stack, sync):
    exchange_error = None
    try:
        if journal is not None:
            sync(journal.parent)
            for fd, mode in opened:
                os.fchmod(fd, mode | 0o200)
        yield
    except Exception as error:
        exchange_error = error
        raise
    finally:
        cleanup_rename(opened, journal, paths, exchange_error, stack, sync)
