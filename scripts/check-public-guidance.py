"""Check the public instruction provenance, scopes and local CommonMark pointers."""

import argparse
from contextlib import ExitStack, contextmanager
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import tomllib
from pathlib import Path
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[1]
REVISION = "cfd2e591c1e9439363955ffa93b6f396afc7a4ad"
MARKDOWN = MarkdownIt("commonmark")


def anchors(text: str) -> set[str]:
    counts: dict[str, int] = {}
    result = set()
    tokens = MARKDOWN.parse(text)
    for index, token in enumerate(tokens):
        if token.type != "heading_open":
            continue
        title = tokens[index + 1].content
        title = re.sub(r"<[^>]+>", "", title).lower()
        slug = re.sub(r"[^\w\- ]", "", title).replace(" ", "-")
        count = counts.get(slug, 0)
        counts[slug] = count + 1
        result.add(slug + (f"-{count}" if count else ""))
    return result


def check_provenance(root, errors):
    provenance = json.loads(
        (root / "codex/templates/guidance-provenance.json").read_text()
    )
    if (
        provenance.get("schema_version") != 1
        or provenance.get("source_revision") != REVISION
    ):
        errors.append("Guidance provenance revision or schema changed")
    for row in provenance["files"]:
        check_source_row(root, row, errors)


def check_source_row(root, row, errors):
    path = root / row["path"]
    if (
        path.is_symlink()
        or not path.resolve().is_relative_to(root)
        or not path.is_file()
    ):
        errors.append("Missing or outside public source: " + row["path"])
    elif hashlib.sha256(path.read_bytes()).hexdigest() != row.get("candidate_sha256"):
        errors.append("Guidance provenance drift: " + row["path"])


def check_pointer(root, path, href, errors):
    parsed = urlsplit(href or "")
    if parsed.scheme or parsed.netloc:
        return
    target = (path.parent / unquote(parsed.path)).resolve() if parsed.path else path
    if not target.is_relative_to(root) or not target.is_file():
        errors.append(f"{path.relative_to(root)}: missing local Context Pointer {href}")
    elif parsed.fragment and unquote(parsed.fragment) not in anchors(
        target.read_text()
    ):
        errors.append(f"{path.relative_to(root)}: missing heading {href}")


def check_document(root, path, errors):
    if path.is_symlink() or not path.resolve().is_relative_to(root):
        errors.append("Guidance must be a canonical local file")
        return
    text = path.read_text()
    if re.search(r"/Users/[^/\s]+|JSC-\d+", text):
        errors.append(
            "Private path or operational identifier: "
            + path.relative_to(root).as_posix()
        )
    check_links(root, path, text, errors)


def check_links(root, path, text, errors):
    for token in MARKDOWN.parse(text):
        for child in token.children or []:
            if child.type not in {"link_open", "image"}:
                continue
            href = child.attrGet("href" if child.type == "link_open" else "src")
            if href is not None and not isinstance(href, str):
                errors.append(f"Invalid link attribute in {path.relative_to(root)}")
                continue
            check_pointer(root, path, href, errors)


def check_baseline(root, errors):
    baseline = (root / "codex/AGENTS.md").read_text()
    for required in (
        "Permission availability is capability, not task authorization",
        "Preserve hooks and permissions",
        "stale-head, unauthenticated, failed or missing",
        "current-head receipt",
        "runtime databases",
        "outgoing owner",
        "instructions/agents/16-git-and-release.md",
    ):
        if required not in baseline:
            errors.append("Portable baseline lost a safeguard: " + required)


def check_release(root, errors):
    release = (root / "codex/instructions/agents/16-git-and-release.md").read_text()
    for required in (
        "current full head",
        "write-receipt",
        "full review",
        "informational",
        "quorum",
    ):
        if required not in release:
            errors.append("Release contract lost a safeguard: " + required)


def check_tree(root: Path) -> list[str]:
    root = root.resolve()
    errors: list[str] = []
    check_provenance(root, errors)
    documents = [
        root / "AGENTS.md",
        root / "codex/AGENTS.md",
        *sorted((root / "codex/instructions").rglob("*.md")),
    ]
    for path in documents:
        check_document(root, path, errors)
    check_baseline(root, errors)
    check_release(root, errors)
    return errors


def inventory_rows(inventory, installer, commit):
    entries = filter(None, inventory.split(b"\0"))
    return [inventory_row(entry, installer, commit) for entry in entries]


def inventory_row(entry, installer, commit):
    metadata, name = entry.split(b"\t", 1)
    mode, kind, oid = metadata.decode("ascii").split(" ")
    path = name.decode("utf-8")
    if (
        mode not in {"100644", "100755"}
        or kind != "blob"
        or not installer.git_object_id(oid)
        or len(oid) != len(commit)
        or not path.isprintable()
        or any(part in {"", ".", ".."} for part in path.split("/"))
    ):
        raise ValueError("Invalid reviewed instruction inventory")
    return {"path": path, "git_object": oid}


def reviewed_contents(root, installer, names):
    revision = ("rev-parse", "--verify", "HEAD^{commit}")
    commit = installer.git_output(root, *revision).strip()
    if not installer.git_object_id(commit):
        raise ValueError("Invalid source commit")
    paths = ("codex/AGENTS.md", "codex/instructions", *names)
    args = ("ls-tree", "-rz", "--full-tree", commit, "--", *paths)
    inventory = installer.git_output(root, *args, text=False)
    rows = inventory_rows(inventory, installer, commit)
    contents = {
        row["path"]: blob for row, blob in zip(rows, installer.source_blobs(root, rows))
    }
    if "codex/AGENTS.md" not in contents:
        raise ValueError("Reviewed AGENTS.md is missing")
    return contents


class MissingPermissionMapping(ValueError):
    """Reviewed shared policy needs its permission path mapping."""


def bind_shared(contents, renderer, bundle):
    shared = contents.pop("codex/config.toml", None)
    slots = contents.pop("codex/templates/policy-provenance.json", None)
    if shared is None:
        return
    if slots is None:
        raise MissingPermissionMapping(
            "Reviewed shared config is missing its permission path mapping"
        )
    provenance = json.loads(slots, object_pairs_hook=renderer.unique_object)
    bundle["config"] = renderer.config_template(
        tomllib.loads(shared.decode()),
        bundle["config"],
        provenance["permission_path_slots"],
    )


def reviewed_bundle(contents, renderer, config_name):
    bundle = json.loads(
        contents.pop(config_name), object_pairs_hook=renderer.unique_object
    )
    if (
        not isinstance(bundle, dict)
        or set(bundle) != set(renderer.NAMES)
        or any(not isinstance(profile, dict) for profile in bundle.values())
    ):
        raise ValueError("Incomplete reviewed policy/profile bundle")
    bind_shared(contents, renderer, bundle)
    return bundle


def reviewed_instructions(root: Path, installer) -> tuple[dict[str, bytes], dict, dict]:
    """Read the same immutable source bytes that the normal installer packages."""
    config_name = "codex/templates/policy-bundle.json"
    map_name = "codex/templates/projection-map.json"
    names = (
        config_name,
        map_name,
        "codex/config.toml",
        "codex/templates/policy-provenance.json",
    )
    contents = reviewed_contents(root, installer, names)
    renderer = installer.module(
        "guidance_policy_renderer", root / "scripts/generate-codex-policy.py"
    )
    bundle = reviewed_bundle(contents, renderer, config_name)
    projection = installer.installation_projection(
        json.loads(contents.pop(map_name), object_pairs_hook=renderer.unique_object)
    )
    source = {name.removeprefix("codex/"): data for name, data in contents.items()}
    return source, bundle, projection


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


def validate_owned_file(before, limit):
    if (
        not stat.S_ISREG(before.st_mode)
        or before.st_nlink != 1
        or before.st_uid != os.getuid()
        or before.st_mode & 0o022
        or before.st_size > limit
    ):
        raise ValueError("Installed input must be an owned unshared regular file")


def read_owned_stream(stream, limit):
    before = os.fstat(stream.fileno())
    validate_owned_file(before, limit)
    data = stream.read(limit + 1)
    after = os.fstat(stream.fileno())
    if len(data) > limit or (
        before.st_size,
        before.st_mtime_ns,
        before.st_ctime_ns,
    ) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError("Installed input changed while reading")
    return data, after


def check_named_file(path, after):
    with runtime_parent(path) as current:
        named = os.stat(path.name, dir_fd=current, follow_symlinks=False)
    if (named.st_dev, named.st_ino, named.st_ctime_ns) != (
        after.st_dev,
        after.st_ino,
        after.st_ctime_ns,
    ):
        raise ValueError("Installed input changed while reading")


def read_runtime_file(path: Path) -> bytes:
    """Read an owned file without following symlinks in any path component."""
    limit = 16 * 1024 * 1024
    with runtime_parent(path) as directory:
        fd = os.open(
            path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
        )
        with os.fdopen(fd, "rb") as stream:
            data, after = read_owned_stream(stream, limit)
            check_named_file(path, after)
            return data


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


MODEL_OVERRIDES = (
    "instructions",
    "model_instructions_file",
    "include_permissions_instructions",
    "include_apps_instructions",
    "include_collaboration_mode_instructions",
)


def read_managed(runtime, name, errors):
    try:
        return read_runtime_file(runtime / name)
    except (OSError, ValueError):
        errors.append(f"Cannot verify installed input: {name}")
        raise


def check_directory(runtime, scope, source, errors):
    directories = runtime / "instructions"
    scope.physical(directories)
    if not directories.is_dir():
        raise ValueError("Installed instruction directory is missing")
    override = runtime / "AGENTS.override.md"
    if override.is_symlink() or override.exists():
        errors.append(
            "Installed AGENTS.override.md can override the canonical instructions"
        )
    check_extra_files(runtime, directories, scope, source, errors)


def check_extra_files(runtime, directories, scope, source, errors):
    unexpected = 0
    for path in directories.rglob("*"):
        scope.physical(path)
        if not path.is_dir() and path.relative_to(runtime).as_posix() not in source:
            unexpected += 1
    if unexpected:
        errors.append(
            f"Unexpected entries in the installed instruction directory: {unexpected}"
        )


def check_installed_sources(runtime, scope, source, errors):
    check_directory(runtime, scope, source, errors)
    for name, expected in sorted(source.items()):
        path = scope.physical(runtime / name)
        if not path.exists():
            errors.append(f"Missing installed instruction: {name}")
        elif read_managed(runtime, name, errors) != expected:
            errors.append(
                f"Installed instruction differs from canonical source: {name}"
            )


def check_settings(canonical, observed, compat, errors):
    if "profile" in observed:
        errors.append("Installed root configuration uses a retired profile selector")
    if "profiles" in observed:
        errors.append(
            "Installed legacy embedded profiles are outside the managed policy"
        )
    compare_settings(canonical, observed, compat, errors)


def compare_settings(canonical, observed, compat, errors):
    for key in ROOT_SETTINGS:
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


ROOT_SETTINGS = (
    "developer_instructions",
    "project_doc_max_bytes",
    "project_doc_fallback_filenames",
    "project_root_markers",
    *MODEL_OVERRIDES,
)


def reference_state(reference):
    if (
        not isinstance(reference, dict)
        or set(reference) != {"schema_version", "state_dir"}
        or type(reference["schema_version"]) is not int
        or reference["schema_version"] != 1
        or not isinstance(reference["state_dir"], str)
    ):
        raise ValueError("Installed package reference is malformed")
    return Path(reference["state_dir"])


def package_state(scope, runtime, reference_bytes):
    reference = json.loads(reference_bytes, object_pairs_hook=scope.unique)
    state = scope.physical(reference_state(reference))
    if (
        state == runtime.parent
        or not state.is_relative_to(runtime.parent)
        or state.is_relative_to(runtime)
    ):
        raise ValueError("Installed package reference leaves its private boundary")
    return state


def checked_package(installer, runtime, projection, reference_bytes, compat):
    scope = installer.SCOPE
    state = package_state(scope, runtime, reference_bytes)
    package = state / "payload/codex"
    marker = installer.sealed_state(state, runtime.parent)
    installed_map = json.loads(
        read_runtime_file(package / "projection-map.json"),
        object_pairs_hook=scope.unique,
    )
    if not compat.equal(installed_map, projection):
        raise ValueError("Deployment map differs from reviewed source")
    scope.validate_inventory(marker, projection)
    if read_runtime_file(package / ".runtime-source.json") != reference_bytes:
        raise ValueError("Installed package reference differs from its sealed copy")
    return package, marker


def check_prompt(installer, package, observed, source, errors):
    selected = installer.selected_compact_prompt(
        observed.get("experimental_compact_prompt_file"), package
    )
    if "compact_prompt" in observed:
        errors.append("Installed inline compact prompt shadows the active package")
    if selected is None:
        errors.append("Installed compact prompt does not select the active package")
    else:
        compare_prompt(package, selected, source, errors)


def compare_prompt(package, selected, source, errors):
    canonical_prompt = package / "instructions/compact-prompt.md"
    expected_prompt = source["instructions/compact-prompt.md"]
    if (
        read_runtime_file(canonical_prompt) != expected_prompt
        or selected != canonical_prompt
        and read_runtime_file(selected) != expected_prompt
    ):
        errors.append("Active package compact prompt differs from canonical source")


def check_desktop(
    installer, runtime, canonical, observed, marker, reference_bytes, compat, errors
):
    desktop = observed.get("desktop", {})
    if not isinstance(desktop, dict):
        raise ValueError("Installed Desktop instruction configuration is malformed")
    rows = desktop_rows(installer, runtime, marker, reference_bytes)
    errors.extend(
        compat.desktop_instruction_errors(
            canonical, observed, rows, installer.STUDIO_INSTRUCTION_PATHS
        )
    )


def desktop_rows(installer, runtime, marker, reference_bytes):
    if any(row["path"] == installer.MACHINE_POLICY for row in marker["files"]):
        policy, _ = installer.installed_machine_policy(
            runtime.parent, verified_reference=reference_bytes
        )
        return policy["desktop"]
    return []


def validate_profile(filename, installed, errors):
    if "profile" in installed:
        errors.append(
            f"Installed standalone profile uses a retired selector: {filename}"
        )
    if not isinstance(installed.get("desktop", {}), dict):
        raise ValueError(
            "Installed profile Desktop instruction configuration is malformed"
        )


def compare_profile(filename, profile, installed, paths, compat, errors):
    validate_profile(filename, installed, errors)
    if skill_instruction_override(profile) != skill_instruction_override(installed):
        errors.append(
            f"Installed instruction setting differs from canonical source: {filename} (skills.include_instructions)"
        )
    for path in paths:
        if not compat.equal(compat.get(profile, path), compat.get(installed, path)):
            errors.append(
                f"Installed instruction setting differs from canonical source: {filename} ({'.'.join(path)})"
            )


def profile_paths(installer):
    profile_overrides = (
        *MODEL_OVERRIDES,
        "compact_prompt",
        "experimental_compact_prompt_file",
    )
    return (*installer.INSTRUCTION_PROMPTS, *((key,) for key in profile_overrides))


def check_profiles(installer, runtime, bundle, compat, errors):
    paths = profile_paths(installer)
    for name, profile in bundle.items():
        if name == "config":
            continue
        filename = f"{name}.config.toml"
        try:
            installed = tomllib.loads(
                read_runtime_file(runtime / filename).decode("utf-8")
            )
        except (OSError, ValueError):
            errors.append(f"Cannot verify installed standalone profile: {filename}")
            continue
        compare_profile(filename, profile, installed, paths, compat, errors)


def check_locked(root, installer, runtime, reviewed, errors):
    source, bundle, projection = reviewed
    canonical = bundle["config"]
    check_installed_sources(runtime, installer.SCOPE, source, errors)
    observed = tomllib.loads(
        read_managed(runtime, "config.toml", errors).decode("utf-8")
    )
    compat = installer.module(
        "guidance_profile_comparison", root / "codex/scripts/desktop_compatibility.py"
    )
    check_settings(canonical, observed, compat, errors)
    check_package(installer, runtime, reviewed, observed, compat, errors)
    check_profiles(installer, runtime, bundle, compat, errors)
    return errors


def check_package(installer, runtime, reviewed, observed, compat, errors):
    source, bundle, projection = reviewed
    canonical = bundle["config"]
    reference = read_managed(runtime, ".dots-package.json", errors)
    package, marker = checked_package(installer, runtime, projection, reference, compat)
    check_prompt(installer, package, observed, source, errors)
    check_desktop(
        installer, runtime, canonical, observed, marker, reference, compat, errors
    )


def load_installer(root):
    spec = importlib.util.spec_from_file_location(
        "guidance_installer", root / "codex/scripts/install-codex.py"
    )
    if spec is None or spec.loader is None:
        raise ImportError("Cannot load the selected installer")
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    return installer


def check_runtime_instructions(
    root: Path, runtime: Path, *, errors: list[str] | None = None
) -> list[str]:
    """Compare managed files and prompt settings without displaying runtime content."""
    installer = load_installer(root)
    runtime = installer.SCOPE.physical(runtime.absolute())
    reviewed = reviewed_instructions(root, installer)
    if runtime.name != ".codex" or not runtime.is_dir():
        raise ValueError("Installed Dots Codex directory is missing")
    if errors is None:
        errors = []
    return with_installation_lock(root, installer, runtime, reviewed, errors)


def with_installation_lock(root, installer, runtime, reviewed, errors):
    with ExitStack() as stack:
        try:
            stack.enter_context(
                installer.installation_lock(runtime.parent, existing_only=True)
            )
        except BlockingIOError:
            return [
                "Installation is busy. Retry the freshness check after it finishes."
            ]
        return check_locked(root, installer, runtime, reviewed, errors)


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
        except MissingPermissionMapping as error:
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
