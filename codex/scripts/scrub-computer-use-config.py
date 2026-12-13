"""Remove Computer Use client launch drift from Codex config."""

from __future__ import annotations

from migration_scope import deployment_module, require_policy_path, require_policy_scope

require_policy_scope()

import argparse  # noqa: E402
import contextlib  # noqa: E402
import importlib.util  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import tomllib  # noqa: E402
from pathlib import Path  # noqa: E402

try:
    import tomlkit
except ImportError:
    tomlkit = None  # type: ignore


SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = SCRIPT_DIR.parent / "config.toml"
FORBIDDEN_NOTIFY_TOKEN = "SkyComputerUseClient"


class DesktopRegistrationScanError(OSError):
    """The installed proposal directory could not be inspected."""


def scrub_forbidden_notify(text: str) -> tuple[str, int]:
    """Remove top-level notify assignments that launch SkyComputerUseClient."""
    if tomlkit is None:
        return _scrub_forbidden_notify_fallback(text)
    try:
        doc = tomlkit.parse(text)
    except ValueError:
        return _scrub_forbidden_notify_fallback(text)
    removed = "notify" in doc and FORBIDDEN_NOTIFY_TOKEN in str(doc["notify"])
    if removed:
        del doc["notify"]
    return tomlkit.dumps(doc), int(removed)


def _notify_assignment(lines: list[str], index: int) -> tuple[str, int]:
    start = index
    balance = lines[index].count("[") - lines[index].count("]")
    index += 1
    while balance > 0 and index < len(lines):
        balance += lines[index].count("[") - lines[index].count("]")
        index += 1
    return "".join(lines[start:index]), index


def _restore_separator(output: list[str], lines: list[str], index: int) -> None:
    while output and not output[-1].strip():
        output.pop()
    if output and index < len(lines) and lines[index].strip():
        output.append("\n")


def _notify_blocks(lines: list[str]):
    index = 0
    in_table = False
    while index < len(lines):
        line = lines[index]
        stripped = line.lstrip()
        in_table = in_table or stripped.startswith("[")
        if not in_table and stripped.startswith("notify"):
            start = index
            text, index = _notify_assignment(lines, index)
            yield lines[start:index], index, FORBIDDEN_NOTIFY_TOKEN in text
        else:
            index += 1
            yield [line], index, False


def _scrub_forbidden_notify_fallback(text: str) -> tuple[str, int]:
    """Fallback to line-based scrubbing when tomlkit is unavailable."""
    lines = text.splitlines(keepends=True)
    output: list[str] = []
    removed = 0
    for block, next_line, forbidden in _notify_blocks(lines):
        if forbidden:
            removed += 1
            _restore_separator(output, lines, next_line)
        else:
            output.extend(block)
    rendered = "".join(output)
    return rendered + ("\n" if rendered and not rendered.endswith("\n") else ""), removed


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Detect or repair forbidden Computer Use client notifier drift.")
    parser.add_argument("--config-path", type=Path, default=CONFIG_PATH,
                        help="Path to the Codex config.toml file.")
    parser.add_argument("--repair", action="store_true",
                        help="Rewrite the config when forbidden notify drift is present.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    return parser.parse_args()


def _payload(path: Path, status: str, reason: str) -> dict:
    return {"schema_version": "computer-use-config-scrub/v1",
            "service": "computer-use-config-scrub", "status": status,
            "reason": reason, "path": str(path)}


def _blocked(args, path: Path, reason: str, message: str, **details) -> int:
    if args.json:
        print(json.dumps(_payload(path, "blocked", reason) | details, sort_keys=True))
    else:
        print(message)
    return 1


def _enter_installation_lock(stack, deployment):
    inherited = os.environ.get('DOTS_INSTALLATION_LOCK_FD')
    if inherited is not None and not re.fullmatch(r'[0-9]+', inherited):
        raise ValueError('Invalid inherited installation lock')
    spec = importlib.util.spec_from_file_location('scrub_installation_lock',
        require_policy_path(SCRIPT_DIR / 'install-codex.py'))
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    stack.enter_context(installer.installation_lock(Path(deployment.context()['home']),
                        inherited_fd=None if inherited is None else int(inherited)))


def _run_installation_locked(args, deployment) -> int:
    with contextlib.ExitStack() as stack:
        try:
            _enter_installation_lock(stack, deployment)
        except (OSError, ValueError):
            stack.close()
            path = args.config_path.expanduser()
            return _blocked(args, path, 'installation_lock_unavailable',
                            f"FAIL  installation_lock_unavailable: {path}")
        return _main_locked(args)


def main() -> int:
    args = parse_args()
    require_policy_path(args.config_path)
    deployment = deployment_module()
    if args.repair and deployment is not None:
        return _run_installation_locked(args, deployment)
    return _main_locked(args)


def _pending_desktop_review(state, desktop):
    try:
        with os.scandir(state) as entries:
            return any(desktop.is_review_filename(entry.name) for entry in entries)
    except OSError:
        raise DesktopRegistrationScanError from None


def _require_desktop_preservation(original):
    # The installed notifier may belong to Desktop and require a reviewed transition.
    parsed = tomllib.loads(original)
    deployment = deployment_module()
    spec = importlib.util.spec_from_file_location('desktop_scrub_guard',
        deployment.ROOT / 'codex/scripts/desktop_compatibility.py')
    desktop = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(desktop)
    state = Path(deployment.context()['state_dir'])
    pending = _pending_desktop_review(state, desktop)
    if desktop.requires_preservation(parsed) or pending:
        raise ValueError('Packaged Desktop registration requires preservation review')


def _candidate(original, repair):
    if repair and deployment_module() is not None:
        _require_desktop_preservation(original)
    return scrub_forbidden_notify(original)


def _publish_repair(path, scrubbed, original_bytes):
    spec = importlib.util.spec_from_file_location('scrub_retained_publication',
        require_policy_path(SCRIPT_DIR / 'repair-runtime-config-drift.py'))
    publisher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(publisher)
    return publisher._write_repair(path, scrubbed, expected=original_bytes)


def _report_result(as_json, payload, exit_code):
    if as_json:
        print(json.dumps(payload, sort_keys=True))
        return exit_code
    label = "OK" if exit_code == 0 else "FAIL"
    print(f"{label}  {payload['reason']}: {payload['path']} (removed_count={payload['removed_count']})")
    if retained := payload.get('retained_generation_path'):
        print(f"Retained generation: {retained}; inspect native saves before explicit recovery")
    return exit_code


def _repair_failure(args, path, removed, error):
    recovery = getattr(error, 'recovery_path', None)
    return _blocked(args, path, 'config_write_failed',
                    f"FAIL  could not repair config: {path} ({error})",
                    removed_count=removed, error=str(error),
                    retained_generation_path=str(recovery) if recovery else None)


def _repair_result(args, path, raw, scrubbed, removed):
    target = path.resolve() if path.is_symlink() else path
    try:
        retained = _publish_repair(target, scrubbed, raw)
    except OSError as error:
        return _repair_failure(args, path, removed, error)
    payload = _payload(path, "repaired", "removed_forbidden_computer_use_client_notify")
    payload.update(removed_count=removed, retained_generation_path=str(retained) if retained else None)
    return _report_result(args.json, payload, 0)


def _finish(args, path, raw, scrubbed, removed) -> int:
    if removed and args.repair:
        return _repair_result(args, path, raw, scrubbed, removed)
    if removed:
        payload = _payload(path, "fail", "forbidden_computer_use_client_notify")
    else:
        payload = _payload(path, "pass", "no_forbidden_computer_use_client_notify")
    payload["removed_count"] = removed
    return _report_result(args.json, payload, int(bool(removed)))


def _main_locked(args) -> int:
    require_policy_path(args.config_path)
    path = args.config_path.expanduser()
    try:
        raw = path.read_bytes()
        original = raw.decode('utf-8')
    except OSError as error:
        return _blocked(args, path, "config_unreadable",
                        f"FAIL  config unreadable: {path} ({error})", error=str(error))
    try:
        scrubbed, removed = _candidate(original, args.repair)
    except Exception as error:  # noqa: BLE001 -- MIG-HELPER-1: fail closed without exposing parser payloads.
        reason = 'desktop_registration_scan_failed' if isinstance(error, DesktopRegistrationScanError) else 'config_parser_failed'
        return _blocked(args, path, reason, f"FAIL  {reason}: {path}")
    return _finish(args, path, raw, scrubbed, removed)


if __name__ == "__main__":
    raise SystemExit(main())
