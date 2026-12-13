"""Publish the canonical hook manifest as a regular runtime file."""

from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
import json
import os
import stat
import tempfile
from functools import cache
from pathlib import Path

from migration_scope import deployment_module, require_policy_path, require_policy_scope

MAX_BRAID_BYTES = 64 * 1024 * 1024


def _manifest_policy(*, comparing_sealed_definition: bool=False):
    path = Path(__file__).resolve().with_name('hook_manifest_policy.py')
    if path.is_symlink():
        raise ValueError('Hook manifest policy source must not be a symlink')
    # The installer authenticates the package before its pure comparison.
    # Ordinary validation always admits the helper, even after a comparison.
    if not comparing_sealed_definition:
        path = require_policy_path(path)
    return _load_manifest_policy(path)


@cache
def _load_manifest_policy(path: Path):
    spec = importlib.util.spec_from_file_location('dots_hook_manifest_policy', path)
    if spec is None or spec.loader is None:
        raise ValueError('Hook manifest policy source is unavailable')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def braid_launcher(payload: dict, *, home: Path | None=None) -> tuple[Path, str] | None:
    comparing = home is not None
    home = home if home is not None else require_policy_scope()
    return _manifest_policy(comparing_sealed_definition=comparing).braid_launcher(payload, home)


def validate_braid_copy(source: Path, digest: str) -> None:
    admitted = require_policy_path(source)
    _manifest_policy().validate_braid_copy(admitted, digest, MAX_BRAID_BYTES)


def without_braid(payload: dict, source: Path | None=None, *, home: Path | None=None) -> dict:
    """Compare the Braid overlay while retaining the mandatory guard groups."""
    if home is not None and source is not None:
        raise ValueError('Explicit home is only for comparing sealed definitions')
    binding = braid_launcher(payload, home=home)
    if binding is None:
        return copy.deepcopy(payload)
    launcher, digest = binding
    policy = _manifest_policy(comparing_sealed_definition=home is not None)
    result, found = policy.remove_braid_groups(payload, launcher)
    if found and source is not None:
        relative = launcher.relative_to(require_policy_scope() / '.codex/hooks')
        validate_braid_copy(source.parent / relative, digest)
    return result


def validated_bytes(source: Path) -> bytes:
    """Admit an intact guard manifest before preparing any publication."""
    require_policy_path(source)
    if source.is_symlink() or not source.is_file():
        raise ValueError('Canonical hooks must be a regular source file')
    data = source.read_bytes()
    policy = _manifest_policy()
    payload = json.loads(data, object_pairs_hook=policy.unique_keys)
    policy.validate_hook_structure(payload)
    if json.dumps(without_braid(payload, source), sort_keys=True) != json.dumps(policy.guard_manifest(), sort_keys=True):
        raise ValueError('canonical manifest must preserve every existing guard definition')
    return data


def _hook_generation(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _read_hook_file(path: Path, expected: tuple[int, ...]) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as handle:
        if _hook_generation(os.fstat(fd)) != expected:
            raise ValueError('Hook generation changed before inspection')
        content = handle.read()
        if _hook_generation(os.fstat(fd)) != expected:
            raise ValueError('Hook generation changed during inspection')
    return content


def identity(path: Path, *, require_single_link: bool=False) -> tuple:
    """Snapshot the named inode without following a redirected runtime path."""
    entry = path.lstat()
    if require_single_link and entry.st_nlink != 1:
        raise ValueError(f'Runtime hooks have a shared inode: {path}')
    expected = _hook_generation(entry)
    if stat.S_ISLNK(entry.st_mode):
        content = os.readlink(path)
    elif stat.S_ISREG(entry.st_mode):
        content = _read_hook_file(path, expected)
    else:
        raise ValueError(f'refusing non-file runtime target: {path}')
    if _hook_generation(path.lstat()) != expected:
        raise ValueError('Hook generation changed during inspection')
    return entry.st_dev, entry.st_ino, entry.st_mode, entry.st_mtime_ns, content


def prepared_hook(snapshot, before):
    if snapshot is None:
        return before['kind'] == 'absent'
    device, inode, mode, mtime, content = snapshot
    return (before['kind'] == 'file' and isinstance(content, bytes)
            and hashlib.sha256(content).hexdigest() == before['sha256']
            and device == before['device'] and inode == before['inode']
            and stat.S_IMODE(mode) == before['mode'] and mtime == before['mtime_ns'])


def staged_hook(path, data):
    entry = path.lstat()
    if (not stat.S_ISREG(entry.st_mode) or stat.S_IMODE(entry.st_mode) != 0o600
            or entry.st_uid != os.getuid() or entry.st_nlink != 1):
        raise ValueError(f'Unsafe staged hook generation: {path}')
    snapshot = identity(path)
    after = path.lstat()
    if (snapshot[4] != data or (after.st_dev, after.st_ino, after.st_ctime_ns) != (
            entry.st_dev, entry.st_ino, entry.st_ctime_ns)):
        raise ValueError(f'Staged hook generation changed: {path}')
    return snapshot


def hook_generation_pin(installer, slot, snapshot=None):
    path = slot.with_name('hooks-generation-identity.json')
    if snapshot is not None and not os.path.lexists(path):
        installer.save(path, list(snapshot[:2]))
        sync_directory(path.parent)
    recorded = installer.read_json(path)
    if (type(recorded) is not list or len(recorded) != 2
            or any(type(value) is not int or value < 0 for value in recorded)):
        raise ValueError(f'Invalid staged hook identity at {path}')
    expected = tuple(recorded)
    if snapshot is not None and snapshot[:2] != expected:
        raise ValueError(f'Staged hook generation differs; recovery slot remains at {slot}')
    return expected


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sync_hook_exchange(target, slot):
    sync_directory(target.parent)
    if slot.parent != target.parent:
        sync_directory(slot.parent)


def load_runtime_repair():
    path = Path(__file__).with_name("repair-runtime-config-drift.py")
    spec = importlib.util.spec_from_file_location("runtime_repair", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def publish(source: Path, target: Path, check: bool = False, backup_dir: Path | None = None) -> str:
    """Keep canonical bytes authoritative; preserve displaced files for recovery."""
    require_policy_path(source)
    require_policy_path(target)
    deployed = deployment_module()
    inherited = os.environ.get('DOTS_INSTALLATION_LOCK_FD')
    if deployed is not None and not check and inherited is not None:
        if not inherited.isascii() or not inherited.isdecimal():
            raise ValueError('Invalid inherited installation lock')
        installer = load_runtime_repair()._installer()
        with installer.installation_lock(Path(deployed.context()['home']),
                                         inherited_fd=int(inherited), existing_only=True):
            return _publish(source, target, check, backup_dir, deployed, installed_write=True)
    return _publish(source, target, check, backup_dir, deployed)


class HookPublication:
    def __init__(self, source: Path, target: Path, data: bytes, backup: Path | None,
                 before: dict | None, slot: Path | None) -> None:
        self.source = source
        self.target = target
        self.data = data
        self.backup = backup
        self.before = before
        self.slot = slot
        self.previous = identity(target) if os.path.lexists(target) else None

    def matches_live(self) -> bool:
        return bool(self.previous and not self.target.is_symlink() and self.previous[4] == self.data)


class StagedHooks:
    def __init__(self, path: Path, publication: HookPublication, module, installer) -> None:
        self.path = path
        self.publication = publication
        self.module = module
        self.installer = installer
        self.cleanup = path != publication.slot


def _normalize_runtime_target(target: Path) -> Path:
    # Only the macOS-owned aliases are admitted. User-owned redirects fail below.
    for alias, physical in (('/var', '/private/var'), ('/tmp', '/private/tmp')):
        if target.is_relative_to(alias) and Path(alias).is_symlink() and Path(alias).resolve() == Path(physical):
            target = Path(physical) / target.relative_to(alias)
    if target.parent.resolve() != target.parent.absolute():
        raise ValueError('runtime parent must not contain symlinks')
    return target


def _prepare_hook_generation(deployed, backup: Path | None, installed: bool,
                             data: bytes) -> tuple[dict | None, Path | None]:
    if backup is not None:
        if deployed is None or backup != Path(deployed.context()['state_dir']) / 'publisher-backups':
            raise ValueError('Hook backup directory must belong to this installation')
        require_policy_path(backup)
    if not installed:
        return None, None
    before = deployed.context()['before']['hooks.json']
    if backup is None:
        raise ValueError('Installation hook publication requires its private backup directory')
    displacing = before['kind'] == 'file' and before['sha256'] != hashlib.sha256(data).hexdigest()
    slot = backup / 'hooks-generation.json' if before['kind'] == 'absent' or displacing else None
    return before, slot


def _prepare_publication(source: Path, target: Path, backup: Path | None,
                         deployed, installed: bool) -> HookPublication:
    if deployed is not None and target != Path(deployed.context()['home']) / '.codex/hooks.json':
        raise ValueError('Deployed hook publication requires its declared runtime target')
    if target.exists() and not target.is_symlink() and target.samefile(source):
        raise ValueError('Runtime target must not share the canonical inode')
    data = validated_bytes(source)
    target = _normalize_runtime_target(target)
    before, slot = _prepare_hook_generation(deployed, backup, installed, data)
    return HookPublication(source, target, data, backup, before, slot)


def _resume_published_slot(state: HookPublication, slot: Path) -> None:
    parked = identity(slot) if os.path.lexists(slot) else None
    if not prepared_hook(parked, state.before):
        raise ValueError(f'Retained hook generation differs from preparation: {slot}')
    live = staged_hook(state.target, state.data)[:2]
    if live != hook_generation_pin(load_runtime_repair()._installer(), slot):
        raise ValueError(f'Live hook inode changed; displaced file preserved at {slot}')
    sync_hook_exchange(state.target, slot)


def _confirm_unchanged(state: HookPublication, check: bool) -> str:
    if state.target.lstat().st_nlink != 1:
        raise ValueError(f'Runtime hooks have a shared inode: {state.target}')
    if state.slot is not None:
        _resume_published_slot(state, state.slot)
    elif not check:
        _require_prepared_hook(state)
        sync_directory(state.target.parent)
        if state.backup is not None and state.backup != state.target.parent:
            sync_directory(state.backup)
    if not check and (state.source.read_bytes() != state.data
                      or identity(state.target, require_single_link=True) != state.previous):
        raise ValueError(f'Hook files changed during unchanged publication: {state.target}')
    return 'unchanged'


def _require_prepared_hook(state: HookPublication) -> None:
    if state.before is not None and not prepared_hook(state.previous, state.before):
        raise ValueError('runtime hooks changed after installation preparation')


def _admit_replacement(state: HookPublication, check: bool, deployed) -> None:
    if check:
        raise ValueError('runtime hooks must be a regular file matching canonical bytes')
    if deployed is not None and state.before is None:
        raise ValueError('Deployed hook changes require installer apply or recovery')
    _require_prepared_hook(state)
    slot = state.slot
    if slot is not None and not os.path.lexists(slot) and os.path.lexists(slot.with_name('hooks-generation-identity.json')):
        raise ValueError(f'Pinned hook recovery slot is missing: {slot}')
    if state.target.resolve() == state.source.resolve() and not state.target.is_symlink():
        raise ValueError('runtime target must be separate from canonical source')
    if deployed is not None:
        state.target.parent.mkdir(parents=True, exist_ok=True)
    elif not state.target.parent.is_dir():
        raise ValueError('Standalone hook publication requires an existing target directory')


def _write_hook_stage(fd: int, data: bytes) -> None:
    with os.fdopen(fd, 'wb') as handle:
        os.fchmod(fd, 0o600)
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _new_hook_stage(state: HookPublication, installer) -> Path:
    parent = state.target.parent if state.backup is None else state.backup
    fd, name = tempfile.mkstemp(prefix='.hooks-backup-', dir=parent)
    staged = Path(name)
    try:
        _write_hook_stage(fd, state.data)
        if state.slot is not None:
            installer.rename_absent(staged, state.slot)
            staged = state.slot
    except BaseException:
        if staged != state.slot:
            staged.unlink(missing_ok=True)
        raise
    return staged


def _stage_hooks(state: HookPublication) -> StagedHooks:
    slot = state.slot
    module = load_runtime_repair() if slot is not None else None
    installer = module._installer() if module is not None else None
    path = slot if slot is not None and os.path.lexists(slot) else _new_hook_stage(state, installer)
    return StagedHooks(path, state, module, installer)


def _pin_hook_stage(staged: StagedHooks) -> tuple:
    state = staged.publication
    if state.slot is not None:
        sync_directory(state.backup)
    prepared = staged_hook(staged.path, state.data)
    if state.slot is not None:
        hook_generation_pin(staged.installer, state.slot, prepared)
    if state.source.read_bytes() != state.data or (state.previous is not None and identity(state.target) != state.previous):
        raise ValueError('hook files changed during publication')
    if staged.module is None and state.previous is not None:
        staged.module = load_runtime_repair()
    if staged_hook(staged.path, state.data) != prepared:
        raise ValueError('Staged hook generation changed before publication')
    return prepared


def _create_runtime_hooks(staged: StagedHooks, prepared: tuple) -> str:
    state = staged.publication
    installer = staged.installer or load_runtime_repair()._installer()
    installer.rename_absent(staged.path, state.target)
    staged.cleanup = False
    sync_hook_exchange(state.target, staged.path)
    if state.source.read_bytes() != state.data or staged_hook(state.target, state.data)[:3] != prepared[:3]:
        raise ValueError(f'Hook files changed after creation: {state.target}')
    return 'created'


def _can_discard_failed_stage(staged: StagedHooks, prepared: tuple) -> bool:
    if staged.path == staged.publication.slot:
        return False
    try:
        return staged_hook(staged.path, staged.publication.data) == prepared
    except (OSError, ValueError):
        return False


def _exchange_runtime_hooks(staged: StagedHooks, prepared: tuple) -> None:
    # The swap may succeed before throwing. Delete only a verified unexchanged stage.
    staged.cleanup, exchange_returned = False, False
    try:
        staged.module._exchange_paths(staged.path, staged.publication.target)
        exchange_returned = True
        sync_hook_exchange(staged.publication.target, staged.path)
    except BaseException as error:
        staged.cleanup = not exchange_returned and _can_discard_failed_stage(staged, prepared)
        if not staged.cleanup:
            if isinstance(error, OSError):
                raise OSError(f'Hook publication failed; inspect retained file at {staged.path}: {error}') from error
            error.add_note(f'Inspect retained hook file at {staged.path}')
        raise


def _verify_exchanged_hooks(staged: StagedHooks, prepared: tuple) -> str:
    state = staged.publication
    try:
        stable = (identity(staged.path) == state.previous and state.source.read_bytes() == state.data
                  and staged_hook(state.target, state.data)[:3] == prepared[:3])
    except (OSError, ValueError) as error:
        raise ValueError(f'{error}; inspect displaced hook at {staged.path}') from error
    if not stable:
        raise ValueError(f'concurrent hook change; displaced file preserved at {staged.path}')
    return f'published; previous file preserved at {staged.path}'


def _publish_staged_hooks(staged: StagedHooks) -> str:
    try:
        prepared = _pin_hook_stage(staged)
        if staged.publication.previous is None:
            return _create_runtime_hooks(staged, prepared)
        _exchange_runtime_hooks(staged, prepared)
        return _verify_exchanged_hooks(staged, prepared)
    finally:
        if staged.cleanup:
            staged.path.unlink(missing_ok=True)


def _publish(source, target, check, backup_dir, deployed, *, installed_write=False):
    state = _prepare_publication(source, target, backup_dir, deployed, installed_write)
    if state.matches_live():
        return _confirm_unchanged(state, check)
    _admit_replacement(state, check, deployed)
    return _publish_staged_hooks(_stage_hooks(state))


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--target', type=Path)
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--backup-dir', type=Path)
    parser.add_argument('--without-braid', action='store_true')
    return parser


def _run(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    if args.without_braid:
        print(json.dumps(without_braid(json.loads(validated_bytes(args.source)))))
        return
    if args.target is None:
        parser.error('--target is required for publication')
    result = publish(args.source, args.target, args.check, args.backup_dir)
    print(json.dumps({'schema_version': 1, 'service': 'project-codex-hooks', 'status': 'pass', 'result': result}))


def main() -> None:
    require_policy_scope()
    parser = _argument_parser()
    args = parser.parse_args()
    try:
        _run(args, parser)
    except (OSError, TypeError, ValueError) as error:
        message = '\n'.join([str(error), *getattr(error, '__notes__', ())])
        parser.exit(1, f'project-codex-hooks: {message}\n')


if __name__ == "__main__":
    main()
