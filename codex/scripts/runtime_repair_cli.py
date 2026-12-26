"""Runtime configuration repair cli."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import sys
import tempfile
from pathlib import Path

# Each invocation uses its own checked runtime and policy bindings.
api = None


def _payload(*, status: str, path: Path, drift: list[str] | None=None, repairs: list[str] | None=None, reason: str | None=None, error: str | None=None, backup_path: Path | None=None, backup_sha256: str | None=None, backup_bytes: int | None=None) -> dict[str, object]:
    payload: dict[str, object] = {'schema_version': api.SCHEMA_VERSION, 'service': api.SERVICE, 'status': status, 'path': str(path), 'drift': drift or [], 'repairs': repairs or []}
    if reason:
        payload['reason'] = reason
    if error:
        payload['error'] = error
    if backup_path is not None:
        payload['backup_path'] = str(backup_path)
    if backup_sha256 is not None:
        payload['backup_sha256'] = backup_sha256
    if backup_bytes is not None:
        payload['backup_bytes'] = backup_bytes
    return payload

def parse_args(argv: list[str] | None=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Detect or repair recurring Codex runtime config drift.')
    parser.add_argument('--config-path', type=Path, default=api.CONFIG_PATH, help='Path to the Codex config.toml file.')
    parser.add_argument('--require-installed-cua-contract', action='store_true', help='Block unless the installed app-owned Computer Use launcher is valid.')
    parser.add_argument('--repair', action='store_true', help='Rewrite known runtime drift patterns in config.toml.')
    parser.add_argument('--check', action='store_true', help='Fail when runtime drift is present. This is the default without --repair.')
    parser.add_argument('--backup-path', type=Path, help='Create an exact backup at this path before an atomic repair.')
    parser.add_argument('--json', action='store_true', help='Emit JSON output.')
    return parser.parse_args(argv)

def _emit(payload: dict[str, object], json_output: bool, message: str='') -> None:
    if not json_output and payload.get('retained_generation_path'):
        message = str(message or payload.get('error') or payload['status'])
        retained = str(payload['retained_generation_path'])
        if retained not in message:
            message += f'; retained generation: {retained}; inspect native saves before explicit recovery'
    print(json.dumps(payload, sort_keys=True) if json_output else f'''service:"{api.SERVICE}" {message or payload.get('error') or payload['status']}''')

def main(argv: list[str] | None=None) -> int:
    args = parse_args(argv)
    deployment = api.deployment_module()
    if args.repair and deployment is not None:
        stack = contextlib.ExitStack()
        try:
            _enter_repair_lock(stack, deployment)
        except (OSError, ValueError):
            stack.close()
            _emit(_payload(status='blocked', path=args.config_path,
                reason='installation_lock_unavailable', error='Installation lock unavailable; no repair admitted'), args.json)
            return 1
        with stack:
            return api._main_locked(args)
    return api._main_locked(args)


def _enter_repair_lock(stack: contextlib.ExitStack, deployment) -> None:
    inherited = os.environ.get('DOTS_INSTALLATION_LOCK_FD')
    if inherited is not None and not re.fullmatch(r'[0-9]+', inherited):
        raise ValueError('Invalid inherited installation lock')
    stack.enter_context(api._installer().installation_lock(Path(deployment.context()['home']),
            inherited_fd=None if inherited is None else int(inherited)))


class RepairBlocked(Exception):
    def __init__(self, reason: str, error: str, **details):
        super().__init__(error)
        self.details = dict(reason=reason, error=error, **details)


class RepairRequest:
    """Keep the original bytes separate from Desktop's normalised comparison view."""

    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.path = api.require_policy_path(args.config_path.expanduser())
        if args.backup_path is not None:
            api.require_policy_path(args.backup_path)

    def run(self) -> int:
        self.read_runtime()
        self.read_policy()
        self.review_desktop()
        self.normalize_update()
        self.drift = api.detect_drift(self.original, **self.policy)
        if self.args.repair and api.deployment_module() is not None:
            self.check_registration()
        if not api._runtime_matches_canonical_policy(self.original, self.canonical) and not self.drift:
            self.drift.append('canonical_file_mismatch')
        return self.report_or_repair()

    def read_runtime(self) -> None:
        if self.path.is_symlink() or not self.path.is_file():
            raise RepairBlocked('config_unreadable', 'runtime config must be a regular file, not a symlink')
        if self.args.require_installed_cua_contract:
            errors = api.discover_installed_unified_computer_use_contract()
            if errors:
                raise RepairBlocked('installed_cua_contract_invalid', '; '.join(errors))
        try:
            self.raw = api._repair_file_snapshot(self.path)[1]
            self.original = self.raw.decode('utf-8')
        except api.RepairSizeLimitError as exc:
            raise RepairBlocked('config_size_limit_exceeded', str(exc)) from exc
        except (OSError, UnicodeError) as exc:
            raise RepairBlocked('config_unreadable', str(exc)) from exc

    def read_policy(self) -> None:
        try:
            self.policy = dict(expected_auto_review_policy=api._canonical_auto_review_policy(),
                               expected_signing_agent_socket=api._canonical_signing_agent_socket(),
                               expected_circle_no_telemetry=api._canonical_circle_no_telemetry(),
                               expected_control_settings=api._canonical_control_settings())
            self.canonical_bytes = api.CONFIG_PATH.read_bytes()
            self.canonical = self.canonical_bytes.decode('utf-8')
            canonical_drift = api.detect_drift(self.canonical, **self.policy)
            if canonical_drift:
                raise api.CanonicalSourceUnavailable('canonical config has drift: ' + ', '.join(canonical_drift))
        except (api.CanonicalSourceUnavailable, OSError, UnicodeError) as exc:
            raise RepairBlocked('canonical_source_unavailable', str(exc)) from exc

    def review_desktop(self) -> None:
        review_state = os.environ.get('DOTS_DESKTOP_REVIEW_STATE')
        review_digest = os.environ.get('DOTS_DESKTOP_REVIEW_SHA256')
        if not (review_state or review_digest):
            return
        try:
            if self.args.repair or not review_state or not review_digest:
                raise ValueError('Desktop review is read-only and needs its explicit digest')
            self.original = self.reviewed_text(review_state, review_digest)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RepairBlocked('desktop_review_invalid', str(exc)) from exc

    def reviewed_text(self, review_state: str, review_digest: str) -> str:
        installer = _desktop_installer('desktop_check_installer')
        context = installer.SCOPE.context()
        state = installer.SCOPE.physical(Path(review_state))
        if state != Path(context['state_dir']) or self.path != Path(context['home']) / '.codex/config.toml':
            raise ValueError('Desktop review targets another runtime')
        digest = hashlib.sha256(installer.SCOPE.read_regular(state / 'plan.json')).hexdigest()
        plan = installer.load_plan(state, digest)
        if installer.load_result(state, plan)['status'] != 'applied':
            raise ValueError('Desktop review requires an applied installation')
        return self.registration_text(installer, state, digest, plan, review_digest)

    def registration_text(self, installer, state, digest, plan, review_digest):
        if review_digest == 'temporary-' + hashlib.sha256(self.raw).hexdigest():
            review = installer.temporary_review(state, plan)
            if not review:
                raise ValueError('Missing temporary Desktop project')
        else:
            review = installer.reviewed_desktop(state, digest, plan, review_digest)
        if self.raw != review['observed'].encode():
            raise ValueError('Desktop registration changed after review')
        return review['installed']

    def normalize_update(self) -> None:
        self.overlay = None
        self.deployed = api.deployment_module()
        descriptor = Path(__file__).resolve().parents[1] / '.previous-desktop-review.json'
        if descriptor.exists() or self.deployed is not None:
            try:
                self.updater = _desktop_installer('desktop_update_installer')
                self.original, self.overlay = self.updater.normalized_desktop_update(self.original, self.canonical)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise RepairBlocked('desktop_update_invalid', str(exc)) from exc

    def check_registration(self) -> None:
        runtime, _ = api._loads_toml(self.original)
        deployment = api.deployment_module()
        spec = importlib.util.spec_from_file_location('desktop_repair_guard',
            deployment.ROOT / 'codex/scripts/desktop_compatibility.py')
        desktop = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(desktop)
        state = Path(deployment.context()['state_dir'])
        try:
            with os.scandir(state) as entries:
                pending = any(desktop.is_review_filename(entry.name) for entry in entries)
        except OSError as exc:
            raise RepairBlocked('desktop_registration_scan_failed', str(exc)) from exc
        if runtime is None or desktop.requires_preservation(runtime) or pending:
            raise RepairBlocked('desktop_registration_preservation_required', 'Review Desktop registration before repair; no config was changed')

    def report_or_repair(self) -> int:
        if api.LEGACY_CUA_DRIFT in self.drift and (not self.args.repair or 'notify.SkyComputerUseClient' not in self.drift):
            raise RepairBlocked('legacy_repository_pinned_cua_cutover_required', api.LEGACY_CUA_CUTOVER, drift=self.drift)
        if not self.drift:
            _emit(_payload(status='pass', path=self.path), self.args.json, 'OK')
            return 0
        if not self.args.repair:
            payload = _payload(status='fail', path=self.path, drift=self.drift, reason='runtime_config_drift')
            _emit(payload, self.args.json, f"FAIL runtime config drift: {', '.join(self.drift)}; Repair with: {Path(sys.argv[0]).name} --repair")
            return 1
        return self.repair()

    def repair(self) -> int:
        # Normalisation may hide consent from the comparison view.
        runtime, _ = api._loads_toml(self.raw.decode('utf-8'))
        if isinstance(runtime, dict) and isinstance(runtime.get('hooks'), dict) and 'state' in runtime['hooks']:
            raise RepairBlocked('native_hook_consent_preservation_required',
                'Review native hook consent through the installation-bound proposal before repair; no config was changed')
        self.prepare()
        self.validate()
        self.restore_overlay()
        if self.deployed is not None:
            self.require_active_package()
        self.backup()
        return self.publish()

    def prepare(self) -> None:
        self.candidate, self.repairs, blocked = api.repair_text(self.original, **self.policy)
        self.remaining = api.detect_drift(self.candidate, **self.policy)
        self.cutover = (api.LEGACY_CUA_DRIFT in self.remaining and self.repairs == ['notify.SkyComputerUseClient']
                        and blocked == [api.LEGACY_CUA_CUTOVER])
        if (blocked or self.remaining) and not self.cutover:
            raise RepairBlocked('runtime_config_drift_unrepairable', ', '.join([*blocked, *self.remaining]),
                                drift=self.remaining, repairs=self.repairs)
        canonical, error = api._canonical_with_desktop_plugins(self.canonical, self.original)
        if canonical is None:
            raise RepairBlocked('desktop_plugin_preservation_failed', error, drift=self.drift)
        if not self.cutover:
            self.candidate = canonical
            self.repairs.append('canonical_file_sync')

    def validate(self) -> None:
        try:
            api._validate_canonical_snapshot(self.canonical)
            if self.cutover:
                api._validate_notifier_cutover_snapshot(self.candidate)
            else:
                api._validate_runtime_snapshot(self.candidate)
        except api.SnapshotValidationUnavailable as exc:
            raise RepairBlocked('canonical_validation_unavailable', str(exc), drift=self.drift) from exc
        except OSError as exc:
            raise RepairBlocked('canonical_source_invalid', str(exc), drift=self.drift) from exc

    def restore_overlay(self) -> None:
        if self.overlay:
            desktop = self.updater.module('restore_desktop_overlay', api.CONFIG_PATH.parent / 'scripts/desktop_compatibility.py')
            self.candidate = desktop.overlay(self.candidate, self.overlay)
        if len(self.candidate.encode('utf-8')) > api.REPAIR_FILE_LIMIT:
            raise RepairBlocked('config_size_limit_exceeded', 'config exceeds the 16 MiB verification limit',
                                drift=self.drift, repairs=self.repairs)

    def require_active_package(self) -> None:
        try:
            context = self.deployed.context()
            managed = Path(context['home']) / '.codex/config.toml'
            if self.path == managed or (managed.exists() and self.path.samefile(managed)):
                _check_active_generation(self.updater, Path(context['state_dir']), managed)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RepairBlocked('installation_config_recovery_required', str(exc), drift=self.drift) from exc

    def backup(self) -> None:
        if self.args.backup_path is None:
            self.args.backup_path = Path(tempfile.mkdtemp(prefix='codex-config-backup-')) / 'config.toml'
        try:
            digest, size = api._create_backup(self.path, self.args.backup_path, expected=self.raw)
        except OSError as exc:
            raise RepairBlocked('config_backup_failed', str(exc), drift=self.drift, repairs=self.repairs,
                                backup_path=self.args.backup_path) from exc
        self.evidence = dict(backup_path=self.args.backup_path, backup_sha256=digest, backup_bytes=size)

    def publish(self) -> int:
        recovery = None
        try:
            recovery = api._write_repair(self.path, self.candidate, expected=self.raw, unchanged=((api.CONFIG_PATH, self.canonical_bytes),))
            if api._repair_file_snapshot(self.path)[1] != self.candidate.encode('utf-8'):
                raise OSError('runtime config changed after reconciliation; expected state not verified')
        except OSError as exc:
            return self.failed_publication(exc, recovery)
        payload = _payload(status='blocked' if self.cutover else 'repaired', path=self.path, repairs=self.repairs,
                           drift=self.remaining if self.cutover else self.drift, **self.evidence,
                           reason='legacy_repository_pinned_cua_cutover_required' if self.cutover else None,
                           error='Retired notifier removed; ' + api.LEGACY_CUA_CUTOVER if self.cutover else None)
        self.emit_publication(payload, recovery)
        return int(self.cutover)

    def failed_publication(self, exc: OSError, recovery_path: Path | None) -> int:
        if isinstance(exc, api.RepairPublicationError):
            recovery_path = exc.recovery_path
        reason = 'config_size_limit_exceeded' if isinstance(exc, api.RepairSizeLimitError) else 'config_write_failed'
        error = str(exc)
        if recovery_path is not None and str(recovery_path) not in error:
            error += f'; retained generation: {recovery_path}'
        payload = _payload(status='blocked', path=self.path, drift=self.drift, repairs=self.repairs,
                           reason=reason, error=error, **self.evidence)
        self.emit_publication(payload, recovery_path)
        return 1

    def emit_publication(self, payload: dict[str, object], recovery_path: Path | None) -> None:
        payload['retained_generation_path'] = str(recovery_path) if recovery_path is not None else None
        _emit(payload, self.args.json)


def _desktop_installer(name: str):
    spec = importlib.util.spec_from_file_location(name, api.CONFIG_PATH.parent / 'scripts/install-codex.py')
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    return installer


def _check_active_generation(updater, state: Path, managed_config: Path) -> None:
    reference = updater.SCOPE.read_regular(managed_config.with_name('.dots-package.json'))
    if reference != updater.SCOPE.read_regular(state / 'payload/codex/.runtime-source.json'):
        raise ValueError('Config repairs must use the active installation package.')
    digest = hashlib.sha256(updater.SCOPE.read_regular(state / 'plan.json')).hexdigest()
    plan = updater.load_plan(state, digest)
    result = updater.load_result(state, plan, require_config_evidence=True)
    if 'staged_config_identity' in result:
        raise ValueError('The installer pins this config generation. Use installation recovery to reconcile drift.')


def _main_locked(args) -> int:
    request = RepairRequest(args)
    try:
        return request.run()
    except api.CanonicalSourceUnavailable as exc:
        _emit(_payload(status='blocked', path=request.path, reason='canonical_source_unavailable',
                       error=str(exc)), args.json)
        return 1
    except RepairBlocked as exc:
        _emit(_payload(status='blocked', path=request.path, **exc.details), args.json)
        return 1
