"""Admit helper entrypoints, arguments and files in their active policy scope.

Fixtures select an explicit disposable home. Packaged helpers use the verified
deployment boundary. Argument admission validates paths before helper-specific
parsing and keeps the spelling that parser receives.
"""

import importlib.util
import json
import os
import sys
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "helper_migration_scope", Path(__file__).with_name("migration_scope.py")
)
SCOPE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SCOPE)

PATH_ARGUMENTS = {
    "root",
    "repo_root",
    "cwd",
    "path",
    "paths",
    "file",
    "files",
    "manifest",
    "schema",
    "inventory",
    "ownership",
    "policy",
    "runtime_policy",
    "rules",
    "classification",
    "metrics",
    "out",
    "output",
    "input",
    "fixture",
    "changed_files",
    "scope_file",
    "body_file",
    "clearance_file",
    "report",
    "reports",
    "report_file",
    "evidence",
    "workspace_root",
    "plan_file",
    "source",
    "sources",
    "config",
    "target",
}


def admit_file(file: str, arguments=None):
    SCOPE.require_policy_scope()
    SCOPE.require_policy_path(Path(file).resolve())
    if not os.environ.get("TMPDIR"):
        raise RuntimeError("Helper validation requires an explicit fixture TMPDIR")
    SCOPE.require_policy_path(Path(os.environ["TMPDIR"]))
    SCOPE.require_policy_environment()
    if arguments is not None:
        admit_arguments(arguments)
    return arguments


OUTPUT_ARGUMENTS = {'out', 'output', 'out_dir', 'output_dir'}


def admit_resource_argument(name: str, value):
    if (not isinstance(value, Path) and name not in PATH_ARGUMENTS) or value == "-":
        return
    guard = (
        SCOPE.require_policy_output
        if name in OUTPUT_ARGUMENTS
        else SCOPE.require_policy_path
    )
    guard(Path(value).expanduser().resolve())


def admit_arguments(arguments):
    for name, value in vars(arguments).items():
        if value is None or isinstance(value, bool):
            continue
        values = value if isinstance(value, (list, tuple)) else (value,)
        for item in values:
            admit_resource_argument(name, item)


def resource(value):
    """Guard Path I/O without changing string methods with the same names."""
    if isinstance(value, Path):
        SCOPE.require_policy_path(value)
    return value


def fixture_open(file, *args, **kwargs):
    mode = args[0] if args else kwargs.get('mode', 'r')
    guard = SCOPE.require_policy_output if any(flag in mode for flag in 'wax+') else SCOPE.require_policy_path
    guard(Path(file).expanduser())
    return open(file, *args, **kwargs)


def output(value):
    """Admit an explicit mutating Path operation without changing fixture scope."""
    if isinstance(value, Path):
        SCOPE.require_policy_output(value)
    return value


def helper_inventory(policy_root: Path) -> list[str]:
    manifest_path = resource(policy_root / "templates/helper-provenance.json")
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("schema_version") != 1 or not isinstance(
        manifest.get("files"), list
    ):
        raise ValueError("Migrated helper inventory is invalid")
    paths = [row["path"] for row in manifest["files"]]
    if not paths or len(paths) != len(set(paths)):
        raise ValueError("Migrated helper inventory must be nonempty and unique")
    return paths


def require_helper_paths(paths: list[str], policy_root: Path, deployed) -> None:
    for name in paths:
        if not isinstance(name, str) or not name.startswith("codex/"):
            # Original Configs consumer recipes are inert regression resources.
            continue
        if deployed is not None and not deployed.package_source_path(name):
            continue
        candidate = SCOPE.require_policy_path(policy_root.parent / name)
        if candidate.is_symlink() or not candidate.is_file():
            raise ValueError("Missing migrated helper dependency: " + name)


def require_helper_bundle(root):
    """Fail before the aggregate can skip a missing migrated validator."""
    admit_file(__file__)
    SCOPE.require_policy_path(Path(root))
    # Check the canonical bundle separately from any target repository.
    deployed = SCOPE.deployment_module()
    policy_root = SCOPE.policy_source_root(Path(__file__).resolve().parents[1])
    require_helper_paths(helper_inventory(policy_root), policy_root, deployed)


def main() -> None:
    try:
        if len(sys.argv) != 3 or sys.argv[1] != "--verify-bundle":
            raise ValueError(
                "Usage: helper_fixture_scope.py --verify-bundle POLICY_ROOT"
            )
        require_helper_bundle(sys.argv[2])
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as error:
        print("helper dependency admission failed: " + str(error), file=sys.stderr)
        raise SystemExit(2) from error


if __name__ == "__main__":
    main()
