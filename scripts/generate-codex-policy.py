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


def substitute_table(value, bindings, used):
    result = {}
    for key, item in value.items():
        key = substitute(key, bindings, used)
        if key in result:
            raise ValueError("Local bindings collide in a policy table")
        result[key] = substitute(item, bindings, used)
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
        pairs = (json.dumps(k) + " = " + toml_value(v) for k, v in value.items())
        return "{" + ", ".join(pairs) + "}"
    raise ValueError("Unsupported TOML value")


def toml_key(value):
    return (
        value
        if re.fullmatch(r"[A-Za-z0-9_-]+", value)
        else json.dumps(value, ensure_ascii=False)
    )


def append_table(lines, mapping, path):
    if path:
        lines.append("[" + ".".join(toml_key(part) for part in path) + "]")
    for key, value in mapping.items():
        if not isinstance(value, dict):
            lines.append(toml_key(key) + " = " + toml_value(value))
    lines.append("")
    for key, value in mapping.items():
        if isinstance(value, dict):
            append_table(lines, value, (*path, key))


def toml_document(data):
    """Use conventional tables required by the existing runtime repair parser."""
    lines = []
    append_table(lines, data, ())
    return "\n".join(lines)


def validate_project_omissions(omitted):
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
    validate_project_omissions(omitted)
    project_table = config["projects"]
    for slot in omitted:
        token = f"@local:{slot}"
        if project_table.get(token) != {"trust_level": "trusted"}:
            raise ValueError(
                "Omitted binding must select a template trusted-project entry"
            )
        del project_table[token]


def validate_device_omissions(omitted):
    if not isinstance(omitted, list) or any(
        not isinstance(name, str) or name not in DESKTOP_DEVICE_PREFS
        for name in omitted
    ):
        raise ValueError("Omit only the avatar or microphone desktop device preference")
    if len(omitted) != len(set(omitted)):
        raise ValueError("Omitted desktop device preferences must be unique")


def omit_desktop_device_preferences(config, omitted):
    validate_device_omissions(omitted)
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


def valid_project_path(path):
    if not isinstance(path, str) or not path or "\x00" in path:
        return False
    project = Path(path)
    return (
        project.anchor == "/"
        and str(project) == path
        and project.parent != project
        and ".." not in project.parts
    )


def additional_projects(bindings):
    projects = bindings.pop("additional_trusted_projects", [])
    if (
        not isinstance(projects, list)
        or not all(valid_project_path(path) for path in projects)
        or len(projects) != len(set(projects))
    ):
        raise ValueError("Additional trusted projects must be unique absolute paths")
    return projects


def configured_bundle(bindings):
    omitted = bindings.pop("omitted_trusted_project_bindings", [])
    local_defaults = bindings.pop("omitted_desktop_device_preferences", [])
    bundle = read_json(ROOT / "codex/templates/policy-bundle.json")
    if set(bundle) != set(NAMES):
        raise ValueError("Incomplete policy/profile bundle")
    omit_trusted_projects(bundle["config"], omitted)
    omit_desktop_device_preferences(bundle["config"], local_defaults)
    return bundle


def render_profile(data, projects):
    if not isinstance(data, dict):
        raise TypeError("Policy must be a table")
    reject_persisted_hook_trust(data)
    for path in projects:
        if path in data["projects"]:
            raise ValueError("Additional project duplicates an existing trust binding")
        data["projects"][path] = {"trust_level": "trusted"}
    output = toml_document(data)
    if tomllib.loads(output) != data:
        raise ValueError("TOML round-trip mismatch")
    return output


def render(bindings_path):
    bindings = read_json(bindings_path)
    if not isinstance(bindings, dict):
        raise TypeError("Bindings must be an object")
    projects = additional_projects(bindings)
    bundle = configured_bundle(bindings)
    used = set()
    result = {}
    for name in NAMES:
        data = substitute(bundle[name], bindings, used)
        result[name] = render_profile(data, projects if name == "config" else ())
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
