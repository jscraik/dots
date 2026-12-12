"""Validate and exchange the two generations of a retained usage directory."""
import ctypes
import errno
import os
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple


PhysicalPath = Callable[[Path], Path]
REPAIR_FIELDS = {
    'schema_version', 'home', 'previous_state', 'previous_package_digest',
    'previous_plan_digest', 'previous_marker_sha256', 'observed_config_sha256',
    'backup', 'old_link', 'new_directory', 'parents', 'target_parents',
}
GENERATION_PINS = (
    'previous_package_digest', 'previous_plan_digest',
    'previous_marker_sha256', 'observed_config_sha256',
)
LINK_FIELDS = {'kind', 'mode', 'device', 'inode', 'mtime_ns', 'link'}
DIRECTORY_FIELDS = {'device', 'inode', 'uid', 'mode'}


def directory_identity(info):
    return {'device': info.st_dev, 'inode': info.st_ino,
            'uid': info.st_uid, 'mode': stat.S_IMODE(info.st_mode)}


def owned_directory(info):
    return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
            and not info.st_mode & 0o022)


def parent_identity(path, diagnostic):
    info = path.stat()
    if not owned_directory(info):
        raise ValueError(diagnostic)
    return {'path': str(path), **directory_identity(info)}


def home_parents(leaf, home):
    for parent in leaf.parents:
        if not parent.is_relative_to(home):
            return
        yield parent


def directory_parents(home, backup, physical: PhysicalPath):
    """Bind parent identities while leaving mutable logs alone."""
    parents = set()
    for leaf in (home / '.codex/usage-data', backup):
        physical(leaf.parent)
        parents.update(home_parents(leaf, home))
    return [parent_identity(path, 'Retained repair parent is unsafe') for path in sorted(parents)]


def generation_pin(value):
    return (isinstance(value, str) and len(value) == 64
            and all(char in '0123456789abcdef' for char in value))


def validate_proof(home, proof):
    if (not isinstance(proof, dict) or set(proof) != REPAIR_FIELDS
            or type(proof['schema_version']) is not int or proof['schema_version'] != 1
            or proof['home'] != str(home)):
        raise ValueError('Invalid retained usage repair proof')
    if not all(generation_pin(proof[name]) for name in GENERATION_PINS):
        raise ValueError('Retained repair requires exact previous-generation pins')


def validate_backup(home, proof, physical: PhysicalPath):
    backup = Path(proof['backup'])
    if (not backup.is_absolute() or '..' in backup.parts or backup.name != 'usage-data'
            or not backup.is_relative_to(home) or backup.is_relative_to(home / '.codex')):
        raise ValueError('Retained repair backup leaves its private boundary')
    physical(backup.parent)
    if directory_parents(home, backup, physical) != proof['parents']:
        raise ValueError('Retained repair parent identities changed')
    for parent in home_parents(backup, home):
        if parent == home:
            break
        info = parent.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError('Retained repair backup parent is unsafe')
    return backup


def target_parent_identity(path):
    if not path.exists():
        return {'path': str(path), 'kind': 'absent'}
    return parent_identity(path, 'Retained usage target ancestor is unsafe')


def target_parents(home, link, physical: PhysicalPath):
    target = physical(Path(os.path.abspath(home / '.codex' / link)))
    if not target.is_relative_to(home) or target == home:
        raise ValueError('Retained usage target leaves the selected home')
    return [target_parent_identity(path) for path in home_parents(target, home)]


def validate_old_link(home, runtime, proof, physical: PhysicalPath):
    old = proof['old_link']
    if (not isinstance(old, dict) or set(old) != LINK_FIELDS
            or old['kind'] != 'symlink' or not isinstance(old['link'], str) or not old['link']):
        raise ValueError('Retained repair requires the original symlink record')
    physical(runtime.parent)
    # A relative target is interpreted from its original parent after exchange.
    if os.path.lexists(runtime.parent / old['link']):
        raise ValueError('Retained repair target is no longer absent')
    if target_parents(home, old['link'], physical) != proof['target_parents']:
        raise ValueError('Retained repair target ancestors changed')
    return old


def validate_new_directory(new):
    if (not isinstance(new, dict) or set(new) != DIRECTORY_FIELDS
            or new['uid'] != os.getuid() or new['mode'] != 0o700
            or any(type(value) is not int for value in new.values())):
        raise ValueError('Retained repair requires an owned private directory')


def link_matches(path, old):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) and old == {
        'kind': 'symlink', 'mode': stat.S_IMODE(info.st_mode), 'device': info.st_dev,
        'inode': info.st_ino, 'mtime_ns': info.st_mtime_ns, 'link': os.readlink(path)}


def directory_matches(path, new):
    info = path.lstat()
    return stat.S_ISDIR(info.st_mode) and new == directory_identity(info)


def directory_pair(home, proof, physical: PhysicalPath):
    """Validate both ends and return the current generation order."""
    validate_proof(home, proof)
    backup = validate_backup(home, proof, physical)
    runtime = home / '.codex/usage-data'
    old = validate_old_link(home, runtime, proof, physical)
    new = proof['new_directory']
    validate_new_directory(new)
    if link_matches(runtime, old) and directory_matches(backup, new):
        return 'original'
    if directory_matches(runtime, new) and link_matches(backup, old):
        return 'migrated'
    raise ValueError('Retained usage repair identities changed')


def exchange_call(library, first, second):
    if sys.platform == 'darwin':
        return (getattr(library, 'renamex_np', None), (first, second, 2),
                (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint))
    if sys.platform.startswith('linux'):
        return (getattr(library, 'renameat2', None), (-100, first, -100, second, 2),
                (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint))
    return None, (), ()


def exchange_directory(home, proof, physical: PhysicalPath):
    """Exchange the verified pair atomically and verify its new order."""
    before = directory_pair(home, proof, physical)
    library = ctypes.CDLL(None, use_errno=True)
    first, second = os.fsencode(proof['backup']), os.fsencode(home / '.codex/usage-data')
    rename, arguments, types = exchange_call(library, first, second)
    if rename is None:
        raise OSError(errno.ENOTSUP, 'atomic path exchange is unavailable')
    rename.argtypes, rename.restype = types, ctypes.c_int
    if rename(*arguments) != 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number))
    if directory_pair(home, proof, physical) == before:
        raise ValueError('Retained usage exchange readback failed')


class RetainedChecks(NamedTuple):
    transition_path: Path
    read_json: Callable[[Path], dict]
    pair: Callable
    rollback_admission: Callable | None


def retained_directory_state(path):
    if path.is_symlink():
        return {'type': 'symlink', 'target': os.readlink(path)}
    if path.is_dir():
        return {'type': 'directory'}
    return {'type': 'conflict' if path.exists() else 'absent'}


def matches_usage_repair(home, state, data, expected, proof, pair):
    return (proof['previous_state'] == str(state)
            and proof['previous_package_digest'] == data['package_digest']
            and expected == {'type': 'symlink', 'target': proof['old_link']['link']}
            and data['before']['usage-data'] == proof['old_link']
            and pair(home, proof) == 'migrated')


def matches_usage_rollback(home, state, data, expected, checks: RetainedChecks):
    if expected != {'type': 'directory'} or not checks.transition_path.exists():
        return False
    transition = checks.read_json(checks.transition_path)
    proof = transition.get('usage_directory_repair')
    result = checks.read_json(state / 'result.json')
    if checks.rollback_admission is not None:
        result = checks.rollback_admission(data, proof, result)
    return (proof is not None and result.get('status') in {'restoring', 'rolled_back'}
            and checks.pair(home, proof) == 'original')


def require_retained_state(home, state, data, proof, checks: RetainedChecks):
    for name, expected in data['retained'].items():
        actual = retained_directory_state(home / '.codex' / name)
        if actual == expected:
            continue
        if name == 'usage-data':
            if proof is not None and matches_usage_repair(home, state, data, expected, proof, checks.pair):
                continue
            if matches_usage_rollback(home, state, data, expected, checks):
                continue
        raise ValueError('Retained-state ownership changed')
