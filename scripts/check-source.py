"""Check copied source digests and mise pins without evaluating configuration."""

import hashlib
import json
import runpy
from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "codex/templates"
HOME_CONFIG = "home/.chezmoitemplates/codex-config.toml"
HOME_SERVERS_OFF = (
    "1password",
    "context7",
    "linear",
    "mobbin",
    "spiral",
    "tessl-docs",
)


def read_json(path: Path) -> dict:
    return json.loads(path.read_text())


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_file_entries(entries, field, diagnostic, *, contained=False):
    for entry in entries:
        relative = entry[field]
        path = ROOT / relative
        if path.is_symlink() or (contained and not path.resolve().is_relative_to(ROOT)):
            raise SystemExit(diagnostic + relative)
        if digest(path) != entry["candidate_sha256"]:
            raise SystemExit(diagnostic + relative)


def check_migration_sources():
    manifest = read_json(ROOT / "migration-sources.json")
    check_file_entries(manifest["files"], "destination", "Candidate digest mismatch: ")


def check_validation_pins():
    wrapper = (ROOT / "codex/scripts/codex-validation-python-uv.sh").read_text()
    requirements = (ROOT / "requirements/codex-validation.txt").read_text()
    for requirement in requirements.splitlines():
        if (
            requirement
            and not requirement.startswith("#")
            and f'"{requirement}"' not in wrapper
        ):
            raise SystemExit("Validation dependency pin mismatch: " + requirement)


def check_handler_provenance():
    path = TEMPLATES / "handler-provenance.json"
    if not path.exists():
        return
    check_file_entries(
        read_json(path)["files"], "path", "Handler port digest mismatch: "
    )
    check_validation_pins()


def check_projection_provenance():
    path = TEMPLATES / "projection-provenance.json"
    if not path.exists():
        return
    projection = read_json(path)
    check_file_entries(
        projection["source_files"], "path", "Projection dependency digest mismatch: "
    )
    if digest(TEMPLATES / "projection-map.json") != projection["fixture_map_sha256"]:
        raise SystemExit("Closed fixture projection-map digest mismatch")


def check_guidance_provenance():
    path = TEMPLATES / "guidance-provenance.json"
    if path.exists():
        check_file_entries(
            read_json(path)["files"],
            "path",
            "Public guidance or controls digest mismatch: ",
            contained=True,
        )


def has_unique_paths(entries) -> bool:
    return bool(entries) and len({entry["path"] for entry in entries}) == len(entries)


def check_helper_provenance():
    path = TEMPLATES / "helper-provenance.json"
    if not path.exists():
        if (ROOT / "codex/scripts/verify-work.sh").exists():
            raise SystemExit("Migrated helper inventory is required")
        return
    helper = read_json(path)
    entries = helper["files"]
    if helper.get("schema_version") != 1 or not has_unique_paths(entries):
        raise SystemExit("Helper provenance must contain unique reviewed files")
    check_file_entries(entries, "path", "Helper port digest mismatch: ", contained=True)


def check_reconciliation_provenance():
    path = TEMPLATES / "reconciliation-provenance.json"
    if not path.exists():
        return
    entries = read_json(path)["files"]
    if not has_unique_paths(entries):
        raise SystemExit("Reconciliation inventory must contain unique reviewed files")
    check_file_entries(
        entries, "path", "Reconciled candidate digest mismatch: ", contained=True
    )


def expected_home_config(settings):
    """Apply the reviewed differences between Dots and chezmoi settings."""
    # Desktop owns these two, so chezmoi leaves each Mac's choice alone.
    for name in ("model_verbosity", "model_reasoning_summary"):
        del settings[name]
    # An enabled server can ask for sign-in at startup.
    for server in HOME_SERVERS_OFF:
        settings["mcp_servers"][server]["enabled"] = False
    settings["experimental_compact_prompt_file"] = (
        "~/.codex/instructions/compact-prompt.md"
    )
    return settings


def typed(settings):
    # Python treats False and 0 as equal; their JSON text differs.
    return json.dumps(settings, sort_keys=True, default=repr)


def original_codex_files():
    """Map each path under home/dot_codex to its original."""
    codex = ROOT / "codex"
    originals = {Path("AGENTS.md"): codex / "AGENTS.md"}
    for name in ("instructions", "model-catalogs", "rules"):
        for path in (codex / name).rglob("*"):
            if path.is_file():
                originals[path.relative_to(codex)] = path
    for rule in TEMPLATES.glob("rules/*.rules"):
        suffix = ".tmpl" if rule.name == "default.rules" else ""
        originals[Path("rules", rule.name + suffix)] = rule
    return originals


def same_file(original, copy):
    if original is None or not copy.is_file():
        return False
    source = original.read_text()
    # chezmoi fills in the home folder where the installer used its own markers.
    source = source.replace("@CODEX_SOURCE@", "@HOME@/.codex")
    return source.replace("@HOME@", "{{ .chezmoi.homeDir }}") == copy.read_text()


def home_config_matches():
    original = tomllib.loads((ROOT / "codex/config.toml").read_text())
    copy = tomllib.loads((ROOT / HOME_CONFIG).read_text())
    return typed(expected_home_config(original)) == typed(copy)


def check_home_copies():
    """Stop the two Codex copies drifting until chezmoi owns the only one."""
    home = ROOT / "home/dot_codex"
    originals = original_codex_files()
    copies = {path.relative_to(home) for path in home.rglob("*") if path.is_file()}
    # This script merges HOME_CONFIG, which is compared separately.
    copies.discard(Path("modify_private_config.toml"))
    for name in sorted(copies | originals.keys()):
        if not same_file(originals.get(name), home / name):
            raise SystemExit("Codex copies differ: home/dot_codex/" + name.as_posix())
    if not home_config_matches():
        raise SystemExit("Codex copies differ: " + HOME_CONFIG)


def check_node_artifacts(lock, version):
    node = next(item for item in lock["tools"]["node"] if item["version"] == version)
    for platform in ("macos-arm64", "macos-x64"):
        artifact = node.get("platforms." + platform, {})
        if not artifact.get("url") or not artifact.get("checksum", "").startswith(
            "sha256:"
        ):
            raise SystemExit("Missing locked Node download or checksum for " + platform)


def check_mise_pins():
    config = (ROOT / "home/private_dot_config/mise/config.toml").read_bytes()
    lock = (ROOT / "home/private_dot_config/mise/mise.lock").read_bytes()
    stage = runpy.run_path(str(ROOT / "scripts/stage-home.py"))
    try:
        stage["verify_mise_pair"](config, lock)
        if not dict(stage["mise_dependencies"](lock)):
            raise SystemExit("Missing mise dependency files")
        node = tomllib.loads(config.decode())["tools"]["node"]
        version = node["version"] if isinstance(node, dict) else node
        check_node_artifacts(tomllib.loads(lock.decode()), version)
    except (ValueError, OSError, KeyError) as error:
        raise SystemExit(f"Invalid mise dependency: {error}") from error


def is_runtime_file(path: Path) -> bool:
    return path.is_file() and (
        path.name in {"auth.json", ".env"}
        or path.suffix in {".db", ".log", ".pem", ".key"}
    )


def check_working_tree():
    for path in ROOT.rglob("*"):
        if ".git" in path.parts or "__pycache__" in path.parts:
            continue
        if path.is_symlink():
            raise SystemExit(
                "Candidate symlink rejected: " + path.relative_to(ROOT).as_posix()
            )
        if is_runtime_file(path):
            raise SystemExit(
                "Runtime or secret file rejected: " + path.relative_to(ROOT).as_posix()
            )


def main() -> None:
    check_migration_sources()
    check_handler_provenance()
    check_projection_provenance()
    check_guidance_provenance()
    check_helper_provenance()
    check_reconciliation_provenance()
    check_home_copies()
    check_mise_pins()
    check_working_tree()
    print(
        "PASS: copied digests, scalar/inline mise pins, lock coverage and runtime-file boundaries"
    )


if __name__ == "__main__":
    main()
