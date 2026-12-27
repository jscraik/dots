"""Render the complete reviewed policy bundle without installing or executing it."""

import argparse
import json
import math
import re
import tomllib
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = spec_from_file_location("dots_stage", ROOT / "scripts/stage-home.py")
if SPEC is None or SPEC.loader is None:
    raise ImportError("Cannot load the staging helper")
STAGE = module_from_spec(SPEC)
SPEC.loader.exec_module(STAGE)
NAMES = (
    "config",
    "docs",
    "oss-local",
    "oss-local-code",
    "oss-local-fallback",
    "oss-security",
    "oss-cloud",
    "oss-inspect",
)
TOKEN = re.compile(r"^@local:([a-z0-9_-]+)$")

DESKTOP_DEVICE_PREFS = {
    "avatar": ("@local:value_0130", "@local:value_0131"),
    "microphone": ("@local:value_0132", "@local:value_0133"),
}


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def read_json(path):
    return json.loads(
        STAGE.read_regular(Path(path).absolute()), object_pairs_hook=unique_object
    )


def substitute_slot(value, bindings, used):
    match = TOKEN.fullmatch(value)
    if not match:
        return value
    name = match.group(1)
    replacement = bindings[name]
    if not isinstance(replacement, str) or not replacement or "\x00" in replacement:
        raise ValueError("Invalid local string binding")
    used.add(name)
    return replacement


def substitute_table(table, bindings, used):
    result = {}
    for key, item in table.items():
        resolved_key = substitute(key, bindings, used)
        if resolved_key in result:
            raise ValueError("Local bindings collide in a policy table")
        result[resolved_key] = substitute(item, bindings, used)
    return result


def substitute(value, bindings, used):
    """Only whole string slots can vary; policy structure and types stay fixed."""
    if isinstance(value, str):
        return substitute_slot(value, bindings, used)
    if isinstance(value, list):
        return [substitute(item, bindings, used) for item in value]
    if isinstance(value, dict):
        return substitute_table(value, bindings, used)
    if type(value) in (bool, int, float):
        return value
    raise ValueError("Unsupported policy value")


def reject_persisted_hook_trust(data: dict) -> None:
    """Hook trust must come from native discovery and an explicit consent event."""
    hooks = data.get("hooks")
    if isinstance(hooks, dict) and "state" in hooks:
        raise ValueError("Generated policy cannot carry persisted hook trust state")


def toml_value(value):
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is int:
        return str(value)
    if type(value) is float and math.isfinite(value):
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return toml_inline_table(value)
    raise ValueError("Unsupported TOML value")


def toml_inline_table(table):
    fields = (json.dumps(key) + " = " + toml_value(item) for key, item in table.items())
    return "{" + ", ".join(fields) + "}"


def toml_key(value):
    return (
        value
        if re.fullmatch(r"[A-Za-z0-9_-]+", value)
        else json.dumps(value, ensure_ascii=False)
    )


def toml_table_lines(mapping, path):
    if path:
        yield "[" + ".".join(toml_key(part) for part in path) + "]"
    for key, value in mapping.items():
        if not isinstance(value, dict):
            yield toml_key(key) + " = " + toml_value(value)
    yield ""
    for key, value in mapping.items():
        if isinstance(value, dict):
            yield from toml_table_lines(value, (*path, key))


def toml_document(data):
    """Use conventional tables required by the existing runtime repair parser."""
    return "\n".join(toml_table_lines(data, ()))


def require_trusted_project_slots(omitted):
    if not isinstance(omitted, list) or any(
        not isinstance(slot, str) or not TOKEN.fullmatch(f"@local:{slot}")
        for slot in omitted
    ):
        raise ValueError(
            "Omitted trusted project bindings must be a list of slot names"
        )
    if len(omitted) != len(set(omitted)):
        raise ValueError("Omitted trusted project bindings must be unique")


def omit_trusted_projects(config, omitted):
    require_trusted_project_slots(omitted)
    project_table = config["projects"]
    for slot in omitted:
        token = f"@local:{slot}"
        if project_table.get(token) != {"trust_level": "trusted"}:
            raise ValueError(
                "Omitted binding must select a template trusted-project entry"
            )
        del project_table[token]


def require_device_slots(omitted):
    if not isinstance(omitted, list) or any(
        not isinstance(name, str) or name not in DESKTOP_DEVICE_PREFS
        for name in omitted
    ):
        raise ValueError("Omit only the avatar or microphone desktop device preference")
    if len(omitted) != len(set(omitted)):
        raise ValueError("Omitted desktop device preferences must be unique")


def omit_desktop_device_preferences(config, omitted):
    require_device_slots(omitted)
    if not omitted:
        return
    desktop = config["desktop"]
    for name in omitted:
        key, value = DESKTOP_DEVICE_PREFS[name]
        if desktop.get(key) != value:
            raise ValueError(
                "Desktop device preference no longer matches the policy template"
            )
        del desktop[key]


def join_policy(shared, private):
    """Local settings may add disjoint leaves, never replace shared policy."""
    result = dict(shared)
    for key, value in private.items():
        if key not in result:
            result[key] = value
        elif isinstance(value, dict) and isinstance(result[key], dict):
            result[key] = join_policy(result[key], value)
        else:
            raise ValueError("Local policy collides with a shared setting")
    return result


def validate_slots(slots):
    if not isinstance(slots, dict) or any(
        not isinstance(path, str)
        or not path.startswith("~/")
        or str(Path(path)) != path
        or ".." in Path(path).parts
        or not isinstance(token, str)
        or not re.fullmatch(r"@local:value_[0-9]{4}", token)
        for path, token in slots.items()
    ):
        raise ValueError("Invalid account-relative permission path binding")
    if len(set(slots.values())) != len(slots):
        raise ValueError("Duplicate account-relative permission binding")


def bind_permissions(shared, slots):
    used = set()
    for profile in shared.get("permissions", {}).values():
        for name in ("workspace_roots", "filesystem"):
            if name in profile:
                used.update(slots.keys() & profile[name].keys())
                profile[name] = {
                    slots.get(path, path): value
                    for path, value in profile[name].items()
                }
    if used != slots.keys():
        raise ValueError("Account-relative binding has no shared permission path")


def config_template(shared, private, slots):
    reject_persisted_hook_trust(shared)
    if "projects" in shared or "@local:" in toml_document(shared):
        raise ValueError(
            "Shared config cannot include account bindings or project trust"
        )
    validate_slots(slots)
    bind_permissions(shared, slots)
    return join_policy(shared, private)


def load_bundle(*, public_path=None):
    bundle = read_json(ROOT / "codex/templates/policy-bundle.json")
    source = public_path or ROOT / "codex/config.toml"
    shared = tomllib.loads(STAGE.read_regular(source).decode())
    slots = read_json(ROOT / "codex/templates/policy-provenance.json")[
        "permission_path_slots"
    ]
    bundle["config"] = config_template(shared, bundle["config"], slots)
    return bundle


def verify_shared_settings(shared, effective):
    """Reject missing or changed shared settings at every level."""
    if not isinstance(shared, dict) or not isinstance(effective, dict):
        raise ValueError("Effective configuration removes a shared setting")
    if shared.keys() - effective.keys():
        raise ValueError("Effective configuration removes a shared setting")
    for key, value in shared.items():
        actual = effective[key]
        if isinstance(value, dict) and isinstance(actual, dict):
            verify_shared_settings(value, actual)
        elif json.dumps(value, sort_keys=True) != json.dumps(actual, sort_keys=True):
            raise ValueError("Effective configuration changes a shared setting")


def normalize_paths(table, home, slots):
    for portable in slots:
        absolute = str(home / portable[2:])
        if absolute not in table:
            continue
        if portable in table:
            raise ValueError(
                "Duplicate portable permission path in effective configuration"
            )
        table[portable] = table.pop(absolute)


def portable_settings(text, home, slots):
    effective = tomllib.loads(text)
    for profile in effective.get("permissions", {}).values():
        for section in ("workspace_roots", "filesystem"):
            normalize_paths(profile.get(section, {}), home, slots)
    return effective


def native_updates(public, effective):
    changes = {
        key
        for key in public.keys() | effective.keys()
        if json.dumps(public.get(key), sort_keys=True)
        != json.dumps(effective.get(key), sort_keys=True)
    }
    if any(not re.fullmatch(r"[A-Za-z0-9_-]+", key) for key in changes):
        raise ValueError("Invalid top-level native setting path")
    # Replace entire changed tables to preserve shared siblings.
    return [
        {"keyPath": key, "value": effective.get(key), "mergeStrategy": "replace"}
        for key in sorted(changes)
    ]


def account_edits(
    public_bytes,
    effective_text,
    home,
    slots,
    *,
    absolute_paths=False,
    reviewed_public=None,
):
    """Compare portable paths before restoring the spelling required by Desktop."""
    public = tomllib.loads(public_bytes.decode())
    shared = public if reviewed_public is None else reviewed_public
    effective = verified_settings(effective_text, home, slots, shared, absolute_paths)
    return native_updates(public, effective), effective


def verified_settings(text, home, slots, shared, absolute_paths):
    effective = portable_settings(text, home, slots)
    verify_shared_settings(shared, effective)
    return tomllib.loads(text) if absolute_paths else effective


def verify_home(bindings, target_home):
    if target_home is not None:
        slots = read_json(ROOT / "codex/templates/policy-provenance.json")[
            "permission_path_slots"
        ]
        for path, token in slots.items():
            if bindings.get(token.removeprefix("@local:")) != str(
                target_home / path.removeprefix("~/")
            ):
                raise ValueError(
                    "Private binding differs from the account-relative permission path"
                )


def is_trusted_project_path(path):
    if not isinstance(path, str) or not path or "\x00" in path:
        return False
    physical_spelling = Path(path)
    return (
        physical_spelling.anchor == "/"
        and str(physical_spelling) == path
        and physical_spelling.parent != physical_spelling
        and ".." not in physical_spelling.parts
    )


def require_additional_projects(projects):
    if (
        not isinstance(projects, list)
        or not all(is_trusted_project_path(path) for path in projects)
        or len(projects) != len(set(projects))
    ):
        raise ValueError("Additional trusted projects must be unique absolute paths")


def read_bundle(omitted, local_defaults, public_path):
    bundle = load_bundle(public_path=public_path)
    if set(bundle) != set(NAMES):
        raise ValueError("Incomplete policy/profile bundle")
    omit_trusted_projects(bundle["config"], omitted)
    omit_desktop_device_preferences(bundle["config"], local_defaults)
    return bundle


def add_trusted_projects(config, projects):
    for path in projects:
        if path in config["projects"]:
            raise ValueError("Additional project duplicates an existing trust binding")
        config["projects"][path] = {"trust_level": "trusted"}


def render_profile(template, bindings, used, projects):
    data = substitute(template, bindings, used)
    if not isinstance(data, dict):
        raise TypeError("Policy must be a table")
    reject_persisted_hook_trust(data)
    add_trusted_projects(data, projects)
    output = toml_document(data)
    if tomllib.loads(output) != data:
        raise ValueError("TOML round-trip mismatch")
    return output


def bind_policy_source(bundle, public_path):
    source = public_path.parent.parent
    if (
        public_path != source / "templates/desktop-source.toml"
        or not source.is_absolute()
    ):
        raise ValueError("Expected the packaged Desktop policy source")
    bundle["config"]["shell_environment_policy"]["set"]["CODEX_POLICY_SOURCE"] = str(
        source
    )


def preview_home(bindings):
    """Derive a preview account from the common root of all permission paths."""
    slots = read_json(ROOT / "codex/templates/policy-provenance.json")[
        "permission_path_slots"
    ]
    homes = set()
    for path, token in slots.items():
        absolute = bindings[token.removeprefix("@local:")]
        if not isinstance(absolute, str) or not absolute.endswith(path[1:]):
            raise ValueError("Invalid SSH preview path")
        homes.add(Path(absolute.removesuffix(path[1:])))
    if len(homes) != 1:
        raise ValueError("Inconsistent target home for SSH agent")
    return homes.pop()


def configure_ssh_agent(bundle, enabled, home):
    """Only an opted-in machine may request its own 1Password agent."""
    if type(enabled) is not bool:
        raise ValueError("workspace_onepassword_ssh must be a boolean")
    network = bundle["config"]["permissions"]["workspace-net"]["network"]
    if "unix_sockets" in network or network.get("dangerously_allow_all_unix_sockets"):
        raise ValueError("SSH agent conflicts with existing socket policy")
    if not enabled:
        return
    if home is None or not home.is_absolute() or ".." in home.parts:
        raise ValueError("SSH agent requires a verified target home")
    socket = home / "Library/Group Containers/2BUA8C4S2C.com.1password/t/agent.sock"
    network["unix_sockets"] = {str(socket): "allow"}


def bind_account(bundle, bindings, target_home):
    agent = bindings.pop("workspace_onepassword_ssh", False)
    account = (
        preview_home(bindings) if agent is True and target_home is None else target_home
    )
    verify_home(bindings, account)
    configure_ssh_agent(bundle, agent, account)


def render(bindings_path, *, public_path=None, target_home=None):
    bindings = read_json(bindings_path)
    if not isinstance(bindings, dict):
        raise TypeError("Bindings must be an object")
    projects = bindings.pop("additional_trusted_projects", [])
    omitted = bindings.pop("omitted_trusted_project_bindings", [])
    local_defaults = bindings.pop("omitted_desktop_device_preferences", [])
    require_additional_projects(projects)
    bundle = read_bundle(omitted, local_defaults, public_path)
    bind_account(bundle, bindings, target_home)
    if target_home is not None and public_path is not None:
        bind_policy_source(bundle, public_path)
    return render_bundle(bundle, bindings, projects)


def render_bundle(bundle, bindings, projects):
    used = set()
    result = {}
    for name in NAMES:
        result[name] = render_profile(
            bundle[name], bindings, used, projects if name == "config" else []
        )
    if used != set(bindings):
        raise ValueError("Unused or unknown local binding")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bindings", required=True, type=Path)
    args = parser.parse_args()
    try:
        # Keep output private. This command emits no configuration values and
        # deliberately has no live install or arbitrary output-directory mode.
        result = render(args.bindings)
    except (ValueError, TypeError, KeyError, OSError, UnicodeError):
        parser.exit(1, "Policy generation refused; inspect inputs locally.\n")
    print(
        f"PASS: generated and TOML-round-tripped {len(result)} policies; no files installed"
    )


if __name__ == "__main__":
    main()
