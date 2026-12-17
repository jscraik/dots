"""Admit helper entrypoints, arguments and files in their active policy scope.

Fixtures select an explicit disposable home. Packaged helpers use the verified
deployment boundary. Argument admission validates paths before helper-specific
parsing and keeps the spelling that parser receives.
"""

import importlib.util
import json
import os
import subprocess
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


def managed_snapshot(git):
    return git('rev-parse', '--verify', 'HEAD').strip(), git('ls-files', '--stage', '-z', '--')


def check_managed_diff(root: Path, *, include_worktree: bool) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    command = ['git', '-c', 'core.fsmonitor=false', '--no-pager']
    def git(*args, output=subprocess.PIPE):
        return subprocess.run([*command, *args], cwd=root, env=env, timeout=60, check=True, stdout=output).stdout
    if git('rev-parse', '--show-toplevel').rstrip(b'\n') != os.fsencode(root):
        raise ValueError('Git root differs from the managed checkout')
    head, index = managed_snapshot(git)
    options = ['--check', '--no-ext-diff', '--no-textconv']
    git('diff-tree', '--root', '-m', '-r', *options, head, '--', output=sys.stderr)
    git('diff', *options, '--cached', head, '--', output=sys.stderr)
    if include_worktree:
        git('diff', *options, '--', output=sys.stderr)
    if managed_snapshot(git) != (head, index):
        raise ValueError('Managed checkout changed during verification')


def desktop_checkout(root, deployed, data):
    if root != Path.cwd() or root != root.resolve() or data["mode"] != "machine":
        raise ValueError("Run verification from the exact Desktop checkout")
    marker = root / ".git"
    if marker.is_symlink() or not marker.is_dir():
        raise ValueError("Desktop verification requires a physical Git directory")
    deployed.require_event_directory(root, data=data, desktop_cwd=True)
    deployed.require_desktop_worktree_source(root, root, Path(data["home"]))
    return root.stat(), marker.stat()


def ordinary_or_desktop(root, deployed, data):
    if deployed is None or not deployed.native_only_path(root, root.resolve(), data):
        SCOPE.require_policy_path(root)
        return 'ordinary'
    identity = desktop_checkout(root, deployed, data)
    check_managed_diff(root, include_worktree=False)
    if desktop_checkout(root, deployed, data) != identity:
        raise ValueError("Desktop checkout changed during verification")
    return "desktop"


def verification_target(root, deployed):
    data = deployed.context() if deployed is not None else None
    base = Path(data['home']) / '.codex/worktrees' if data else None
    if base is None or not root.absolute().is_relative_to(base):
        return ordinary_or_desktop(root, deployed, data)
    if root.parent.parent != base or root != Path.cwd() or root != root.resolve():
        raise ValueError('Run verification from the exact managed worktree root')
    mode = managed_mode(root, deployed, data)
    check_managed_diff(root, include_worktree=mode[0] == 'managed')
    if managed_mode(root, deployed, data) != mode:
        raise ValueError('Managed checkout identity changed during verification')
    return mode[0]


def managed_mode(root, deployed, data):
    deployed.require_event_directory(root, data=data, desktop_cwd=True)
    marker = deployed.read_regular(root / '.git', 4096)
    source = Path(marker.decode().splitlines()[0][8:]).parent.parent.parent
    if deployed.native_only_path(source, source.resolve(), data):
        deployed.require_desktop_worktree_source(source, root, Path(data['home']))
        return 'desktop', marker
    deployed.require_repository_path(root, root, data=data)
    return 'managed', marker


def require_helper_bundle(root, verification=False):
    """Fail before the aggregate can skip a missing migrated validator."""
    admit_file(__file__)
    if not verification:
        SCOPE.require_policy_path(Path(root))
    # Check the canonical bundle separately from any target repository.
    deployed = SCOPE.deployment_module()
    policy_root = SCOPE.policy_source_root(Path(__file__).resolve().parents[1])
    require_helper_paths(helper_inventory(policy_root), policy_root, deployed)
    if verification:
        print(verification_target(Path(root), deployed))


def main() -> None:
    try:
        if len(sys.argv) != 3 or sys.argv[1] not in ("--verify-bundle", "--verify-work"):
            raise ValueError(
                "Usage: helper_fixture_scope.py --verify-bundle POLICY_ROOT | --verify-work REPO_ROOT"
            )
        require_helper_bundle(sys.argv[2], sys.argv[1] == "--verify-work")
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print("helper dependency admission failed: " + str(error), file=sys.stderr)
        raise SystemExit(2) from error


if __name__ == "__main__":
    main()
