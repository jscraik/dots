"""Check the public instruction provenance, scopes and local CommonMark pointers."""

import argparse
from contextlib import ExitStack, contextmanager
import importlib.util
import json
import os
import stat
import subprocess
import tomllib
from pathlib import Path
from typing import Any, NamedTuple


ROOT = Path(__file__).resolve().parents[1]


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError("Cannot load module from the selected source file")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SOURCE_GUIDANCE = load_module(
    "public_guidance_source", Path(__file__).with_name("public_guidance_source.py")
)
check_tree = SOURCE_GUIDANCE.check_tree
reviewed_instructions = SOURCE_GUIDANCE.reviewed_instructions


@contextmanager
def runtime_parent(path: Path):
    directory = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            child = os.open(
                part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory
            )
            os.close(directory)
            directory = child
        yield directory
    finally:
        os.close(directory)


RUNTIME_READ_LIMIT = 16 * 1024 * 1024


def require_owned_regular(info: os.stat_result) -> None:
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_uid != os.getuid()
        or info.st_mode & 0o022
        or info.st_size > RUNTIME_READ_LIMIT
    ):
        raise ValueError("Installed input must be an owned unshared regular file")


def file_readback(info: os.stat_result) -> tuple[int, int, int]:
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns


def file_identity(info: os.stat_result) -> tuple[int, int, int]:
    return info.st_dev, info.st_ino, info.st_ctime_ns


def read_owned_runtime_stream(path: Path, fd: int) -> bytes:
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(fd)
        require_owned_regular(before)
        data = stream.read(RUNTIME_READ_LIMIT + 1)
        after = os.fstat(fd)
        if len(data) > RUNTIME_READ_LIMIT or file_readback(before) != file_readback(
            after
        ):
            raise ValueError("Installed input changed while reading")
        with runtime_parent(path) as current:
            named = os.stat(path.name, dir_fd=current, follow_symlinks=False)
        if file_identity(named) != file_identity(after):
            raise ValueError("Installed input changed while reading")
        return data


def read_runtime_file(path: Path) -> bytes:
    """Read an owned file without following symlinks in any path component."""
    with runtime_parent(path) as directory:
        fd = os.open(
            path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
        )
        return read_owned_runtime_stream(path, fd)


def skill_instruction_override(config: dict) -> bool | None:
    skills = config.get("skills", {})
    if not isinstance(skills, dict):
        raise ValueError("Expected a skills table")
    if "include_instructions" not in skills:
        return None
    value = skills["include_instructions"]
    if type(value) is not bool:
        raise ValueError("Expected a boolean skills.include_instructions")
    return value


class RuntimeReview(NamedTuple):
    root: Path
    runtime: Path
    installer: Any
    source: dict[str, bytes]
    bundle: dict
    projection: dict


MODEL_OVERRIDES = (
    "instructions",
    "model_instructions_file",
    "include_permissions_instructions",
    "include_apps_instructions",
    "include_collaboration_mode_instructions",
)
ROOT_INSTRUCTION_KEYS = (
    "developer_instructions",
    "project_doc_max_bytes",
    "project_doc_fallback_filenames",
    "project_root_markers",
    *MODEL_OVERRIDES,
)
PACKAGE_BUSY = "Installation is busy. Retry the freshness check after it finishes."


def read_managed(review: RuntimeReview, name: str, errors: list[str]) -> bytes:
    try:
        return read_runtime_file(review.runtime / name)
    except (OSError, ValueError):
        errors.append(f"Cannot verify installed input: {name}")
        raise


def check_instruction_inventory(review: RuntimeReview, errors: list[str]) -> None:
    directories = review.runtime / "instructions"
    review.installer.SCOPE.physical(directories)
    if not directories.is_dir():
        raise ValueError("Installed instruction directory is missing")
    override = review.runtime / "AGENTS.override.md"
    if override.is_symlink() or override.exists():
        errors.append(
            "Installed AGENTS.override.md can override the canonical instructions"
        )
    unexpected = count_extra_instructions(review, directories)
    if unexpected:
        errors.append(
            f"Unexpected entries in the installed instruction directory: {unexpected}"
        )


def count_extra_instructions(review: RuntimeReview, directory: Path) -> int:
    unexpected = 0
    for path in directory.rglob("*"):
        review.installer.SCOPE.physical(path)
        if (
            not path.is_dir()
            and path.relative_to(review.runtime).as_posix() not in review.source
        ):
            unexpected += 1
    return unexpected


def check_installed_instruction_files(review: RuntimeReview, errors: list[str]) -> None:
    check_instruction_inventory(review, errors)
    for name, expected in sorted(review.source.items()):
        path = review.installer.SCOPE.physical(review.runtime / name)
        if not path.exists():
            errors.append(f"Missing installed instruction: {name}")
        elif read_managed(review, name, errors) != expected:
            errors.append(
                f"Installed instruction differs from canonical source: {name}"
            )


def check_root_settings(
    canonical: dict, observed: dict, compat, errors: list[str]
) -> None:
    for key in ROOT_INSTRUCTION_KEYS:
        if not compat.equal(
            compat.get(canonical, (key,)), compat.get(observed, (key,))
        ):
            errors.append(
                f"Installed instruction setting differs from canonical source: {key}"
            )
    if skill_instruction_override(canonical) != skill_instruction_override(observed):
        errors.append(
            "Installed instruction setting differs from canonical source: skills.include_instructions"
        )


def load_root_config(review: RuntimeReview, errors: list[str]):
    observed = tomllib.loads(
        read_managed(review, "config.toml", errors).decode("utf-8")
    )
    if "profile" in observed:
        errors.append("Installed root configuration uses a retired profile selector")
    if "profiles" in observed:
        errors.append(
            "Installed legacy embedded profiles are outside the managed policy"
        )
    compat_path = review.root / "codex/scripts/desktop_compatibility.py"
    compat = review.installer.module("guidance_profile_comparison", compat_path)
    check_root_settings(review.bundle["config"], observed, compat, errors)
    return observed, compat


def reference_path(reference: object) -> Path:
    if (
        not isinstance(reference, dict)
        or set(reference) != {"schema_version", "state_dir"}
        or type(reference["schema_version"]) is not int
        or reference["schema_version"] != 1
        or not isinstance(reference["state_dir"], str)
    ):
        raise ValueError("Installed package reference is malformed")
    return Path(reference["state_dir"])


def bound_package_state(reference_bytes: bytes, review: RuntimeReview) -> Path:
    scope = review.installer.SCOPE
    reference = json.loads(reference_bytes, object_pairs_hook=scope.unique)
    state = scope.physical(reference_path(reference))
    home = review.runtime.parent
    if (
        state == home
        or not state.is_relative_to(home)
        or state.is_relative_to(review.runtime)
    ):
        raise ValueError("Installed package reference leaves its private boundary")
    return state


def read_verified_package(review: RuntimeReview, compat, reference_bytes: bytes):
    state = bound_package_state(reference_bytes, review)
    package = state / "payload/codex"
    marker = review.installer.sealed_state(state, review.runtime.parent)
    scope = review.installer.SCOPE
    installed_map = json.loads(
        read_runtime_file(package / "projection-map.json"),
        object_pairs_hook=scope.unique,
    )
    if not compat.equal(installed_map, review.projection):
        raise ValueError("Deployment map differs from reviewed source")
    scope.validate_inventory(marker, review.projection)
    if read_runtime_file(package / ".runtime-source.json") != reference_bytes:
        raise ValueError("Installed package reference differs from its sealed copy")
    return package, marker


def check_selected_prompt(
    review: RuntimeReview, observed: dict, package: Path, errors: list[str]
) -> None:
    choice = observed.get("experimental_compact_prompt_file")
    selected = review.installer.selected_compact_prompt(choice, package)
    if "compact_prompt" in observed:
        errors.append("Installed inline compact prompt shadows the active package")
    if selected is None:
        errors.append("Installed compact prompt does not select the active package")
        return
    canonical = package / "instructions/compact-prompt.md"
    expected = review.source["instructions/compact-prompt.md"]
    if not prompt_matches(canonical, selected, expected):
        errors.append("Active package compact prompt differs from canonical source")


def prompt_matches(canonical: Path, selected: Path, expected: bytes) -> bool:
    return read_runtime_file(canonical) == expected and (
        selected == canonical or read_runtime_file(selected) == expected
    )


def installed_desktop_errors(
    review: RuntimeReview, observed: dict, compat, marker, reference: bytes
) -> list[str]:
    if not isinstance(observed.get("desktop", {}), dict):
        raise ValueError("Installed Desktop instruction configuration is malformed")
    rows = []
    installer = review.installer
    if any(row["path"] == installer.MACHINE_POLICY for row in marker["files"]):
        policy, _ = installer.installed_machine_policy(
            review.runtime.parent, verified_reference=reference
        )
        rows = policy["desktop"]
    return compat.desktop_instruction_errors(
        review.bundle["config"], observed, rows, installer.STUDIO_INSTRUCTION_PATHS
    )


def load_installed_profile(
    runtime: Path, filename: str, errors: list[str]
) -> dict | None:
    try:
        return tomllib.loads(read_runtime_file(runtime / filename).decode("utf-8"))
    except (OSError, ValueError):
        errors.append(f"Cannot verify installed standalone profile: {filename}")
        return None


def check_profile_layout(filename: str, installed: dict, errors: list[str]) -> None:
    if "profile" in installed:
        errors.append(
            f"Installed standalone profile uses a retired selector: {filename}"
        )
    if not isinstance(installed.get("desktop", {}), dict):
        raise ValueError(
            "Installed profile Desktop instruction configuration is malformed"
        )


def check_profile_settings(
    filename: str, profile: dict, installed: dict, paths, compat, errors: list[str]
) -> None:
    check_profile_layout(filename, installed, errors)
    prefix = f"Installed instruction setting differs from canonical source: {filename}"
    if skill_instruction_override(profile) != skill_instruction_override(installed):
        errors.append(f"{prefix} (skills.include_instructions)")
    for path in paths:
        if not compat.equal(compat.get(profile, path), compat.get(installed, path)):
            errors.append(f"{prefix} ({'.'.join(path)})")


def check_profiles(review: RuntimeReview, compat, errors: list[str]) -> None:
    overrides = (*MODEL_OVERRIDES, "compact_prompt", "experimental_compact_prompt_file")
    paths = (*review.installer.INSTRUCTION_PROMPTS, *((key,) for key in overrides))
    for name, profile in review.bundle.items():
        if name == "config":
            continue
        filename = f"{name}.config.toml"
        installed = load_installed_profile(review.runtime, filename, errors)
        if installed is not None:
            check_profile_settings(filename, profile, installed, paths, compat, errors)


def compare_installed(review: RuntimeReview, errors: list[str]) -> list[str]:
    check_installed_instruction_files(review, errors)
    observed, compat = load_root_config(review, errors)
    reference = read_managed(review, ".dots-package.json", errors)
    package, marker = read_verified_package(review, compat, reference)
    check_selected_prompt(review, observed, package, errors)
    errors.extend(installed_desktop_errors(review, observed, compat, marker, reference))
    check_profiles(review, compat, errors)
    return errors


def load_runtime_review(root: Path, runtime: Path) -> RuntimeReview:
    installer = load_module(
        "guidance_installer", root / "codex/scripts/install-codex.py"
    )
    runtime = installer.SCOPE.physical(runtime.absolute())
    source, bundle, projection = reviewed_instructions(root, installer)
    if runtime.name != ".codex" or not runtime.is_dir():
        raise ValueError("Installed Dots Codex directory is missing")
    return RuntimeReview(root, runtime, installer, source, bundle, projection)


def check_runtime_instructions(
    root: Path, runtime: Path, *, errors: list[str] | None = None
) -> list[str]:
    """Compare managed files and prompt settings without displaying runtime content."""
    review = load_runtime_review(root, runtime)
    with ExitStack() as stack:
        try:
            stack.enter_context(
                review.installer.installation_lock(
                    review.runtime.parent, existing_only=True
                )
            )
        except BlockingIOError:
            return [PACKAGE_BUSY]
        return compare_installed(review, [] if errors is None else errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--runtime-home",
        type=Path,
        help="check a deployed Codex directory against HEAD instead of auditing source guidance",
    )
    args = parser.parse_args()
    if args.runtime_home is None:
        failures = check_tree(ROOT)
    else:
        failures = []
        try:
            failures = check_runtime_instructions(
                ROOT, args.runtime_home.expanduser(), errors=failures
            )
        except SOURCE_GUIDANCE.MissingPermissionMapping as error:
            failures.append(str(error))
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            failures.append(
                "Cannot verify installed instructions from the selected Codex directory"
            )
    if failures:
        print("\n".join(failures))
        raise SystemExit(1)
    if args.runtime_home is None:
        print(
            "PASS: public instruction provenance, scope safeguards and local Context Pointers"
        )
    else:
        print(
            "PASS: managed instruction file contents and prompt settings each matched checkout HEAD when read"
        )
