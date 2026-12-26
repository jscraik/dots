"""Runtime configuration repair edits."""
from __future__ import annotations

from pathlib import Path

# Each invocation uses its own checked runtime and policy bindings.
api = None


class ConfigEdits:
    """Accumulate ordered edits and diagnostics without publishing partial results."""

    def __init__(self, text: str):
        self.text = text
        self.repairs: list[str] = []
        self.blocked: list[str] = []

    def record(self, label: str, result: tuple[str, bool, str | None]) -> None:
        self.text, changed, blocker = result
        if changed:
            self.repairs.append(label)
        if blocker is not None:
            self.blocked.append(blocker)

    def prepare(self, settings: dict[str, object] | None) -> None:
        parsed, _ = api._loads_toml(self.text)
        self.record('notify.SkyComputerUseClient', api._remove_retired_notify(self.text))
        if self.blocked:
            return
        if parsed is not None and api._has_legacy_pinned_cua(parsed):
            self.blocked.append(api.LEGACY_CUA_CUTOVER)
            return
        self.record('features.context_management', api._remove_retired_context_management(self.text))
        if settings is not None and parsed is not None and not self.blocked:
            self.blocked.extend(api._incomplete_label_profiles(parsed, settings))

    def controls(self, settings: dict[str, object]) -> None:
        for key in (*api.MANAGED_ROOT_STRINGS, *api.MANAGED_ROOT_STRING_LISTS):
            if key not in api.DESKTOP_PRESENTATION_VALUES:
                self.record(key, api._ensure_managed_assignment(self.text, key, settings[key]))
        for key in api.MANAGED_DESKTOP_STRINGS:
            label = f'desktop.{key}'
            self.record(label, api._ensure_managed_assignment(self.text, key, settings[label], table='desktop'))
        self.descriptions(settings)
        for table, key in (('features', 'network_proxy'), ('agents', 'max_depth'),
                           ('agents', 'interrupt_message'), ('desktop', 'git-pr-watch-auto-merge')):
            label = f'{table}.{key}'
            self.record(label, api._ensure_table_scalar(self.text, table, key, settings[label]))

    def descriptions(self, settings: dict[str, object]) -> None:
        config, _ = api._loads_toml(self.text)
        permissions = config.get('permissions') if config else None
        if not isinstance(permissions, dict):
            return
        for profile in api.NETWORKED_PERMISSION_PROFILES:
            table = f'permissions.{profile}'
            label = f'{table}.description'
            if label in settings and isinstance(permissions.get(profile), dict):
                self.record(label, api._ensure_managed_assignment(self.text, 'description', settings[label], table=table))

    def projects(self) -> None:
        config, _ = api._loads_toml(self.text)
        projects = config.get('projects') if config else None
        if not isinstance(projects, dict):
            return
        for path in projects:
            if isinstance(path, str) and path.startswith(('/private/var/folders/', '/tmp/')) and not Path(path).exists():
                self.text, changed = api._remove_complete_table(self.text, f'projects.{api._toml_value(path)}')
                if changed:
                    self.repairs.append(f'projects.ephemeral_missing:{path}')

    def review(self, policy: str | None) -> None:
        self.text, changed = api._ensure_root_string(self.text, 'approvals_reviewer', api.EXPECTED_APPROVALS_REVIEWER)
        if changed:
            self.repairs.append('approvals_reviewer')
        self.record('auto_review.policy', api._ensure_auto_review_policy(self.text, policy))

    def shell(self) -> None:
        self.text, removed, restored, error = api._repair_shell_environment_policy(self.text)
        if removed:
            self.repairs.append('shell_environment_policy.legacy_node_repl')
        if restored:
            self.repairs.append('shell_environment_policy.include_only.required')
        if error is not None:
            self.blocked.append(error)
            return
        table = 'shell_environment_policy'
        self.record(f'{table}.inherit', api._ensure_table_string(self.text, table, 'inherit', 'all'))
        key = 'ignore_default_excludes'
        self.record(f'{table}.{key}', api._ensure_table_scalar(self.text, table, key, False))

    def environment(self, telemetry: str | None, socket: str | None) -> str | None:
        if telemetry is not None:
            key = api.CIRCLECI_CLI_TELEMETRY_OPTOUT
            self.record(f'shell_environment_policy.set.{key}', api._ensure_shell_environment_set_string(self.text, key, telemetry))
        self.record('shell_environment_policy.include_only.SSH_AUTH_SOCK', api._remove_inherited_signing_agent_socket(self.text))
        if socket is None:
            socket = api._canonical_signing_agent_socket()
        if socket is None:
            text, changed = api._remove_table_key(self.text, 'shell_environment_policy.set', 'SSH_AUTH_SOCK')
            self.record('shell_environment_policy.set.SSH_AUTH_SOCK', (text, changed, None))
        else:
            self.record('shell_environment_policy.set.SSH_AUTH_SOCK', api._ensure_shell_environment_set_string(self.text, 'SSH_AUTH_SOCK', socket))
        return socket

    def profiles(self, socket: str | None, include_missing: bool) -> None:
        self.text, changed = api._remove_features_js_repl(self.text)
        if changed:
            self.repairs.append('features.js_repl')
        for profile in api.NETWORKED_PERMISSION_PROFILES:
            network = f'permissions.{profile}.network'
            drift = api.detect_drift(self.text, include_missing_env=include_missing, expected_signing_agent_socket=socket)
            if f'{network}.unix_sockets.requires_review' in drift:
                self.blocked.append(f'{network}.unix_sockets.requires_review')
            if f'{network}.unix_sockets.1password' in drift:
                self.remove_sockets(network)
            key = 'dangerously_allow_all_unix_sockets'
            if f'{network}.{key}' in drift:
                self.text, changed = api._remove_table_key(self.text, network, key)
                self.require_removal(f'{network}.{key}', changed)

    def remove_sockets(self, network: str) -> None:
        changed = False
        for path in api.ONEPASSWORD_SOCKET_PATHS:
            self.text, direct = api._remove_table_key(self.text, f'{network}.unix_sockets', path)
            self.text, inline = api._remove_inline_table_entry(self.text, network, 'unix_sockets', path)
            changed = changed or direct or inline
        self.require_removal(f'{network}.unix_sockets.1password', changed)

    def require_removal(self, label: str, changed: bool) -> None:
        if changed:
            self.repairs.append(label)
        else:
            self.blocked.append(f'{label} could not be removed')


def repair_text(text: str, expected_env: dict[str, str] | None=None, *, expected_shell_env: dict[str, str] | None=None, include_missing_env: bool=False, expected_auto_review_policy: str | None=None, expected_signing_agent_socket: str | None=None, expected_circle_no_telemetry: str | None=None, expected_control_settings: dict[str, object] | None=None) -> tuple[str, list[str], list[str]]:
    edits = ConfigEdits(text)
    edits.prepare(expected_control_settings)
    if edits.blocked:
        return edits.text, edits.repairs, edits.blocked
    if expected_control_settings is not None:
        edits.controls(expected_control_settings)
    edits.projects()
    edits.review(expected_auto_review_policy)
    edits.shell()
    socket = edits.environment(expected_circle_no_telemetry, expected_signing_agent_socket)
    edits.profiles(socket, include_missing_env)
    if edits.text and not edits.text.endswith('\n'):
        edits.text += '\n'
    return edits.text, edits.repairs, edits.blocked
