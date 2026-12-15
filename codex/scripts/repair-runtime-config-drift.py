"""Detect and repair recurring Codex runtime config drift."""
from __future__ import annotations

from migration_scope import deployment_module, local_path_text, require_policy_path, require_policy_scope

require_policy_scope()
import contextlib  # noqa: E402
import copy  # noqa: E402
import ctypes  # noqa: E402
import errno  # noqa: E402
import hashlib  # noqa: E402
import importlib.util  # noqa: E402
import os  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
from collections.abc import Callable  # noqa: E402
from pathlib import Path  # noqa: E402

SCRIPT_DIR = Path(__file__).resolve().parent
_DESKTOP_SPEC = importlib.util.spec_from_file_location('repair_desktop_compatibility',
    require_policy_path(SCRIPT_DIR / 'desktop_compatibility.py'))
if _DESKTOP_SPEC is None or _DESKTOP_SPEC.loader is None:
    raise RuntimeError('Desktop compatibility helper is unavailable')
_DESKTOP_COMPATIBILITY = importlib.util.module_from_spec(_DESKTOP_SPEC)
_DESKTOP_SPEC.loader.exec_module(_DESKTOP_COMPATIBILITY)
DESKTOP_OWNED_COMPUTER_USE_PLUGIN_IDS = _DESKTOP_COMPATIBILITY.DESKTOP_OWNED_COMPUTER_USE_PLUGIN_IDS
computer_use_plugin_preservation_errors = _DESKTOP_COMPATIBILITY.computer_use_plugin_preservation_errors
CONFIG_PATH = (deployment_module().ROOT / 'codex' if deployment_module() is not None else SCRIPT_DIR.parent) / 'config.toml'
SCHEMA_VERSION = 'runtime-config-drift-repair/v1'
SERVICE = 'runtime-config-drift-repair'


def _installer():
    spec = importlib.util.spec_from_file_location('runtime_repair_installer',
        require_policy_path(SCRIPT_DIR / 'install-codex.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
EXPECTED_APPROVALS_REVIEWER = 'auto_review'
DESKTOP_PRESENTATION_VALUES = _DESKTOP_COMPATIBILITY.DESKTOP_PRESENTATION_VALUES
MANAGED_ROOT_STRINGS = ('model', 'developer_instructions', 'plan_mode_reasoning_effort', 'model_verbosity', 'experimental_compact_prompt_file')
MANAGED_ROOT_STRING_LISTS = ('project_doc_fallback_filenames',)
MANAGED_DESKTOP_STRINGS = ('git-pr-watch-instructions', 'git-commit-instructions', 'git-pr-instructions')
LEGACY_NODE_REPL_ENV_KEYS = ('BROWSER_USE_CODEX_APP_VERSION', 'SKY_CUA_SERVICE_PATH', 'NODE_REPL_TRUSTED_BROWSER_CLIENT_SHA256S', 'NODE_REPL_TRUSTED_CODE_PATHS', 'NODE_REPL_NODE_MODULE_DIRS', 'NODE_REPL_NODE_PATH', 'CODEX_NODE_REPL_TRUSTED_SERVICES', 'NODE_REPL_UNTRUSTED_ENV_ALLOWLIST', 'BROWSER_USE_AVAILABLE_BACKENDS', 'BROWSER_USE_CODEX_APP_BUILD_FLAVOR', 'CODEX_CLI_PATH')
DESKTOP_RUNTIME_ENV_NAMES = ('CUA_REPL_ENABLED_SURFACES', 'NODE_REPL_UNTRUSTED_ENV_ALLOWLIST', 'NODE_REPL_TRUSTED_SERVICES', 'NODE_REPL_JS_BANNER', 'NODE_REPL_TRUSTED_RPC_ENABLED', 'NODE_REPL_NODE_MODULE_DIRS', 'NODE_REPL_TRUSTED_CODE_PATHS', 'BROWSER_USE_TINYSKY_ENABLED')
REQUIRED_SHELL_ENV_INCLUDE_ONLY = ('CODEX_HOME', 'CODEX_AUTH_ENVIRONMENT_ID', *DESKTOP_RUNTIME_ENV_NAMES)
UNIFIED_COMPUTER_USE_PLUGIN_ROOT = Path(os.environ.get('CODEX_UNIFIED_COMPUTER_USE_PLUGIN_ROOT', '/Applications/ChatGPT.app/Contents/Resources/plugins/openai-bundled/plugins/unified-computer-use')).expanduser()
UNIFIED_COMPUTER_USE_NODE_PATH = Path(os.environ.get('CODEX_UNIFIED_COMPUTER_USE_NODE_PATH', '/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node')).expanduser()
UNIFIED_COMPUTER_USE_NODE_REPL_PATH = Path(os.environ.get('CODEX_UNIFIED_COMPUTER_USE_NODE_REPL_PATH', '/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node_repl')).expanduser()
RETIRED_MACOS_ONEPASSWORD_SOCKET = local_path_text('@HOME@/Library/Group Containers/2BUA8C4S2C.com.1password/t/s.sock')
CANONICAL_MACOS_ONEPASSWORD_AGENT_SOCKET = local_path_text('@HOME@/Library/Group Containers/2BUA8C4S2C.com.1password/t/agent.sock')
ONEPASSWORD_SOCKET_PATHS = (RETIRED_MACOS_ONEPASSWORD_SOCKET, CANONICAL_MACOS_ONEPASSWORD_AGENT_SOCKET)
CIRCLECI_CLI_TELEMETRY_OPTOUT = 'CIRCLECI_CLI_TELEMETRY_OPTOUT'
CIRCLECI_CLI_TELEMETRY_OPTOUT_VALUE = '1'
NETWORKED_PERMISSION_PROFILES = ('workspace-net', 'readonly-net')
LEGACY_PINNED_CUA_SHA256 = '149d490fc3e32e510f3b9d7926334d276315f9d6af78c6fe35edac73dd459b45'
LEGACY_CUA_DRIFT = 'legacy_repository_pinned_cua_requires_cutover'
LEGACY_CUA_CUTOVER = "The runtime matches the retired repository-pinned cua_repl table. No desktop registration was changed. Back up this config, verify the table's repository provenance, and obtain approval for a one-time removal of only that table and its env subtable; then use Desktop's supported activation path. Make intentional settings changes in the canonical repository config; subsequent reconciliation preserves Desktop-owned Computer Use plugin consent."
DESKTOP_OWNED_PLUGIN_IDS = DESKTOP_OWNED_COMPUTER_USE_PLUGIN_IDS

def _exchange_paths(first: Path, second: Path) -> None:
    """Atomically exchange two paths without relying on cooperative locks."""
    library = ctypes.CDLL(None, use_errno=True)
    first_bytes = os.fsencode(first)
    second_bytes = os.fsencode(second)
    if sys.platform == 'darwin':
        result = _exchange_macos(library, first_bytes, second_bytes)
    elif sys.platform.startswith('linux'):
        result = _exchange_linux(library, first_bytes, second_bytes)
    else:
        raise OSError(errno.ENOTSUP, 'atomic path exchange is unavailable')
    if result != 0:
        error_number = ctypes.get_errno()
        raise OSError(error_number, os.strerror(error_number), second)


def _exchange_macos(library, first_bytes: bytes, second_bytes: bytes) -> int:
    try:
        rename = library.renamex_np
    except AttributeError as exc:
        raise OSError(errno.ENOTSUP, 'atomic path exchange is unavailable') from exc
    rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    return rename(first_bytes, second_bytes, 2)


def _exchange_linux(library, first_bytes: bytes, second_bytes: bytes) -> int:
    try:
        rename = library.renameat2
    except AttributeError as exc:
        raise OSError(errno.ENOTSUP, 'atomic path exchange is unavailable') from exc
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    return rename(-100, first_bytes, -100, second_bytes, 2)


class SnapshotValidationUnavailable(OSError):
    """The validator could not produce a policy verdict."""

_PROTECTED_PYTHON_LOADER = '''
import runpy
import sys
from pathlib import Path

script = Path(sys.argv[1]).resolve(strict=True)
sys.path.insert(0, str(script.parent))
sys.argv = sys.argv[1:]
runpy.run_path(str(script), run_name='__main__')
'''.lstrip()

def _protected_python_command(script: Path, *arguments: str) -> list[str]:
    """Run one authenticated sibling without inherited Python search paths."""
    resolved = script.resolve(strict=True)
    if resolved.parent != SCRIPT_DIR:
        raise OSError('protected Python child must be an authenticated sibling')
    return [sys.executable, '-I', '-B', '-c', _PROTECTED_PYTHON_LOADER,
            str(resolved), *arguments]

def _validate_snapshot(text: str, *, option: str, label: str) -> None:
    """Validate the exact proposed bytes, not a second read of mutable source."""
    try:
        result = subprocess.run(
            _protected_python_command(SCRIPT_DIR / 'validate-codex-config.py', option),
            input=text, encoding='utf-8', capture_output=True,
            timeout=120 if deployment_module() is not None else 30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SnapshotValidationUnavailable(
            f'{label} snapshot validation unavailable; no publication performed') from exc
    _check_snapshot_result(result, label)


def _check_snapshot_result(result: subprocess.CompletedProcess[str], label: str) -> None:
    if result.returncode == 65:
        diagnostic = result.stdout.strip()[-1000:]
        raise OSError(
            f'{label} snapshot failed full config validation; no publication performed: {diagnostic}')
    if result.returncode != 0:
        diagnostic = (result.stdout + '\n' + result.stderr).strip()[-1000:]
        raise SnapshotValidationUnavailable(
            f'{label} snapshot validator execution failed (exit {result.returncode}); '
            f'no publication performed: {diagnostic}')

def _validate_canonical_snapshot(text: str) -> None:
    _validate_snapshot(text, option='--config-stdin', label='canonical')

def _validate_runtime_snapshot(text: str) -> None:
    _validate_snapshot(text, option='--runtime-config-stdin', label='repaired runtime')

def _validate_notifier_cutover_snapshot(text: str) -> None:
    """Validate policy around the unchanged, digest-pinned retired launcher."""
    parsed, _ = _loads_toml(text)
    if parsed is None or not _has_legacy_pinned_cua(parsed):
        raise OSError('legacy notifier cleanup lost its exact launcher identity')
    expected = copy.deepcopy(parsed)
    del expected['mcp_servers']['cua_repl']
    # This is a validation view only. Publication retains the complete pinned
    # launcher until the separately authorised cutover; no new launcher passes.
    view = _remove_complete_table(text, 'mcp_servers.cua_repl.env')[0]
    view = _remove_complete_table(view, 'mcp_servers.cua_repl')[0]
    observed, _ = _loads_toml(view)
    if not _same_toml_values(observed, expected):
        raise OSError('legacy validation view changed unrelated configuration')
    _validate_runtime_snapshot(view)

REPAIR_FILE_LIMIT = 16 * 1024 * 1024


class RepairSizeLimitError(OSError):
    """An original or proposed generation exceeds the verification bound."""


def _generation(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _bounded_config(stream, size: int) -> bytes:
    if size > REPAIR_FILE_LIMIT:
        raise RepairSizeLimitError('config exceeds the 16 MiB verification limit')
    raw = stream.read(REPAIR_FILE_LIMIT + 1)
    if len(raw) > REPAIR_FILE_LIMIT:
        raise RepairSizeLimitError('config exceeds the 16 MiB verification limit')
    return raw


def _repair_file_snapshot(path: Path) -> tuple[tuple[int, ...], bytes]:
    """Read one bounded regular generation without following recovery aliases."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise OSError('repair generation is not a regular file')
        raw = _bounded_config(stream, before.st_size)
        if (_generation(os.fstat(stream.fileno())) != _generation(before)
                or _generation(path.lstat()) != _generation(before)):
            raise OSError('repair generation changed during inspection')
    return _generation(before), raw


class RepairPublicationError(OSError):
    """A failed publication with a retained, potentially still writable inode."""

    def __init__(self, recovery_path: Path):
        self.recovery_path = recovery_path
        super().__init__(f'repair verification failed; recovery file remains at {recovery_path}')


class RepairPublication:
    """Own a private slot until a writer or recovery record can refer to it."""

    def __init__(self, path: Path, expected, identity, unchanged, before_exchange, record):
        self.path = path
        self.expected = expected
        self.identity = identity
        self.unchanged = unchanged
        self.before_exchange = before_exchange
        self.record = record
        self.retain = False

    def require_expected(self, path: Path) -> None:
        generation, content = _repair_file_snapshot(path)
        identity = (*generation[:2], stat.S_IMODE(generation[2]), generation[4])
        if content != self.expected or self.identity is not None and identity != self.identity:
            raise OSError('runtime config changed during reconciliation; retry from fresh state')

    def require_guarded_sources(self, *, published: bool = False) -> None:
        for path, content in self.unchanged:
            if path.is_symlink() or path.read_bytes() != content:
                detail = f': {path}' if published else ''
                raise OSError('guarded file changed during reconciliation; retry from fresh state' + detail)

    def publish(self, text: str) -> Path | None:
        if self.path.is_symlink():
            raise OSError(f'runtime config must be a regular file, not a symlink: {self.path}')
        if self.expected is not None:
            self.require_expected(self.path)
        fd, slot = _new_repair_slot(self.path)
        try:
            staged = _stage_repair(fd, slot, text)
            return self.commit(slot, staged)
        except BaseException as exc:
            if self.retain:
                raise RepairPublicationError(slot) from exc
            _discard_repair_slot(slot)
            raise

    def commit(self, slot: Path, staged) -> Path | None:
        if self.expected is not None:
            self.require_expected(self.path)
        self.require_guarded_sources()
        if self.expected is None:
            return self.publish_first(slot, staged)
        # Retain before bookkeeping or exchange because a signal may interrupt either.
        self.retain = True
        if self.before_exchange is not None:
            self.before_exchange(slot)
        if self.record is not None:
            self.record(slot, staged[0][:2])
        self.exchange(slot, staged)
        return slot

    def publish_first(self, slot: Path, staged) -> Path | None:
        if self.record is not None:
            self.retain = True
            self.record(slot, staged[0][:2])
            self.require_guarded_sources()
        if _repair_file_snapshot(slot) != staged:
            raise OSError('staged config changed before first publication')
        _installer().rename_absent(slot, self.path)
        self.verify(staged, 'runtime config changed during first publication')
        if self.retain:
            return slot
        slot.parent.rmdir()
        return None

    def exchange(self, slot: Path, staged) -> None:
        if _repair_file_snapshot(slot) != staged:
            raise OSError('staged config changed before exchange')
        self.require_expected(self.path)
        self.require_guarded_sources()
        _exchange_paths(slot, self.path)
        # An open native writer can still save through the displaced inode.
        self.require_expected(slot)
        self.require_guarded_sources(published=True)
        self.verify(staged, 'runtime config changed during reconciliation; retry from fresh state')

    def verify(self, staged, message: str) -> None:
        published = _repair_file_snapshot(self.path)
        if published[0][:4] != staged[0][:4] or published[1] != staged[1]:
            raise OSError(message)


def _new_repair_slot(repair_path: Path) -> tuple[int, Path]:
    recovery_dir = Path(tempfile.mkdtemp(prefix=f'.{repair_path.name}.recovery-', dir=repair_path.parent))
    try:
        fd, tmp_name = tempfile.mkstemp(prefix='generation-', suffix='.toml', dir=recovery_dir)
    except BaseException:
        with contextlib.suppress(OSError):
            recovery_dir.rmdir()
        raise
    return fd, Path(tmp_name)


def _stage_repair(fd: int, slot: Path, text: str) -> tuple[tuple[int, ...], bytes]:
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        os.fchmod(handle.fileno(), 0o600)
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    return _repair_file_snapshot(slot)


def _discard_repair_slot(slot: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        slot.unlink()
    with contextlib.suppress(FileNotFoundError):
        slot.parent.rmdir()


def _write_repair(config_path: Path, text: str, *, expected: bytes | None=None,
                  expected_identity: tuple[int, int, int, int] | None=None,
                  unchanged: tuple[tuple[Path, bytes], ...]=(),
                  before_exchange: Callable[[Path], None] | None=None,
                  record_staged_identity: Callable[[Path, tuple[int, int]], None] | None=None) -> Path | None:
    publication = RepairPublication(config_path, expected, expected_identity, unchanged,
                                    before_exchange, record_staged_identity)
    return publication.publish(text)


def _sha256_and_bytes(path: Path) -> tuple[str, int]:
    import hashlib
    digest = hashlib.sha256()
    size = 0
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
            size += len(chunk)
    return (digest.hexdigest(), size)

def _create_backup(config_path: Path, backup_path: Path, *, expected: bytes) -> tuple[str, int]:
    """Create a private, exclusive backup before replacing the runtime file."""
    _check_backup_source(config_path, expected)
    backup_path = backup_path.expanduser()
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    if backup_path.is_symlink():
        raise OSError(f'backup path must not be a symlink: {backup_path}')
    fd = os.open(backup_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 384)
    created = os.fstat(fd)
    try:
        return _write_backup(fd, backup_path, expected)
    except BaseException:
        _discard_backup(backup_path, created)
        raise


def _check_backup_source(config_path: Path, expected: bytes) -> None:
    if config_path.is_symlink() or not config_path.is_file():
        raise OSError(f'runtime config must be a regular file: {config_path}')
    source_fd = os.open(config_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(source_fd, 'rb') as source:
        source_info = os.fstat(source.fileno())
        if not stat.S_ISREG(source_info.st_mode) or source.read(len(expected) + 1) != expected:
            raise OSError('runtime config changed before backup; retry from fresh state')


def _write_backup(fd: int, backup_path: Path, expected: bytes) -> tuple[str, int]:
    with os.fdopen(fd, 'wb') as target:
        target.write(expected)
        target.flush()
        os.fsync(target.fileno())
    backup_digest, backup_bytes = _sha256_and_bytes(backup_path)
    if (hashlib.sha256(expected).hexdigest(), len(expected)) != (backup_digest, backup_bytes):
        raise OSError(f'backup digest/size mismatch: {backup_path}')
    return (backup_digest, backup_bytes)


def _discard_backup(backup_path: Path, created: os.stat_result) -> None:
    with contextlib.suppress(FileNotFoundError):
        current = backup_path.lstat()
        if (current.st_dev, current.st_ino) == (created.st_dev, created.st_ino):
            backup_path.unlink()


class _RepairAPI:
    def __getattr__(self, name):
        try:
            return globals()[name]
        except KeyError as error:
            raise AttributeError(name) from error


def _component(name: str, digest: str):
    path = require_policy_path(SCRIPT_DIR / f'{name}.py')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f'Repair helper changed: {name}')
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    exec(compile(raw, str(path), 'exec'), module.__dict__)
    module.api = _RepairAPI()
    return module


_desktop = _component('runtime_repair_desktop', 'eb35e8d1d16d6e86093efd24c2efd39c25c13bd5bb20d7966afe68a554f6bc89')
_policy = _component('runtime_repair_policy', '7079f2135d8150bb4bea50a338cfbb966c5f2c609f96626a38ebea846b9c1555')
_toml = _component('runtime_repair_toml', '88fce9e0d78f5c9b265b08f4774342a57c9450cac46fc85449f83e02b43152a8')
_environment = _component('runtime_repair_environment', '2d0aedc54baa0caa79e0b18e9b650e2fe85207354dbd98e9a218c6c234a3a8ad')
_edits = _component('runtime_repair_edits', '19ff18ff63c5a083cbdb5243abaaa070a1c1bb586939a7e7c7e7c957b27bab69')
_cli = _component('runtime_repair_cli', '455ebd433fec9fcd50ee671b8f84cbae87ffdc496fc843dee5173a57393a6498')

CanonicalSourceUnavailable = _policy.CanonicalSourceUnavailable
_canonical_auto_review_policy = _policy._canonical_auto_review_policy
_canonical_circle_no_telemetry = _policy._canonical_circle_no_telemetry
_canonical_control_settings = _policy._canonical_control_settings
_canonical_signing_agent_socket = _policy._canonical_signing_agent_socket
_canonical_with_desktop_plugins = _desktop._canonical_with_desktop_plugins
_ensure_auto_review_policy = _toml._ensure_auto_review_policy
_ensure_managed_assignment = _toml._ensure_managed_assignment
_ensure_root_string = _toml._ensure_root_string
_ensure_shell_environment_set_string = _environment._ensure_shell_environment_set_string
_ensure_table_scalar = _toml._ensure_table_scalar
_ensure_table_string = _toml._ensure_table_string
_has_legacy_pinned_cua = _desktop._has_legacy_pinned_cua
_has_protected_shell_env_pattern = _policy._has_protected_shell_env_pattern
_has_retired_notify = _desktop._has_retired_notify
_incomplete_label_profiles = _policy._incomplete_label_profiles
_loads_toml = _toml._loads_toml
_remove_complete_table = _toml._remove_complete_table
_remove_features_js_repl = _toml._remove_features_js_repl
_remove_inherited_signing_agent_socket = _environment._remove_inherited_signing_agent_socket
_remove_inline_table_entry = _environment._remove_inline_table_entry
_remove_retired_context_management = _toml._remove_retired_context_management
_remove_retired_notify = _desktop._remove_retired_notify
_remove_table_key = _environment._remove_table_key
_repair_shell_environment_policy = _environment._repair_shell_environment_policy
_runtime_matches_canonical_policy = _desktop._runtime_matches_canonical_policy
_same_toml_values = _desktop._same_toml_values
_table_pattern = _toml._table_pattern
_toml_value = _toml._toml_value
detect_drift = _policy.detect_drift
discover_installed_unified_computer_use_contract = _policy.discover_installed_unified_computer_use_contract
_main_locked = _cli._main_locked
main = _cli.main
parse_args = _cli.parse_args
repair_text = _edits.repair_text


if __name__ == '__main__':
    raise SystemExit(main())
