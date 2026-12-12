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


class MissingPermissionMapping(ValueError):
    """The reviewed split policy cannot be reconstructed."""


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


def check_tree(root: Path) -> list[str]:
    root = root.resolve()
    errors: list[str] = []
    provenance = json.loads(
        (root / "codex/templates/guidance-provenance.json").read_text()
    )
    if (
        provenance.get("schema_version") != 1
        or provenance.get("source_revision") != REVISION
    ):
        errors.append("Guidance provenance revision or schema changed")
    for row in provenance["files"]:
        path = root / row["path"]
        if (
            path.is_symlink()
            or not path.resolve().is_relative_to(root)
            or not path.is_file()
        ):
            errors.append("Missing or outside public source: " + row["path"])
            continue
        if hashlib.sha256(path.read_bytes()).hexdigest() != row.get("candidate_sha256"):
            errors.append("Guidance provenance drift: " + row["path"])
    documents = [
        root / "AGENTS.md",
        root / "codex/AGENTS.md",
        *sorted((root / "codex/instructions").rglob("*.md")),
    ]
    for path in documents:
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            errors.append("Guidance must be a canonical local file")
            continue
        text = path.read_text()
        if re.search(r"/Users/[^/\s]+|JSC-\d+", text):
            errors.append(
                "Private path or operational identifier: "
                + path.relative_to(root).as_posix()
            )
        for token in MARKDOWN.parse(text):
            for child in token.children or []:
                if child.type not in {"link_open", "image"}:
                    continue
                href = child.attrGet("href" if child.type == "link_open" else "src")
                if href is not None and not isinstance(href, str):
                    errors.append(f"Invalid link attribute in {path.relative_to(root)}")
                    continue
                parsed = urlsplit(href or "")
                if parsed.scheme or parsed.netloc:
                    continue
                target = (
                    (path.parent / unquote(parsed.path)).resolve()
                    if parsed.path
                    else path
                )
                if not target.is_relative_to(root) or not target.is_file():
                    errors.append(
                        f"{path.relative_to(root)}: missing local Context Pointer {href}"
                    )
                elif parsed.fragment and unquote(parsed.fragment) not in anchors(
                    target.read_text()
                ):
                    errors.append(f"{path.relative_to(root)}: missing heading {href}")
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
    return errors


def reviewed_instructions(root: Path, installer) -> tuple[dict[str, bytes], dict, dict]:
    """Read the same immutable source bytes that the normal installer packages."""
    commit = installer.git_output(
        root, "rev-parse", "--verify", "HEAD^{commit}"
    ).strip()
    if not installer.git_object_id(commit):
        raise ValueError("Invalid source commit")
    config_name = "codex/templates/policy-bundle.json"
    shared_name = "codex/config.toml"
    slots_name = "codex/templates/policy-provenance.json"
    map_name = "codex/templates/projection-map.json"
    inventory = installer.git_output(
        root,
        "ls-tree",
        "-rz",
        "--full-tree",
        commit,
        "--",
        "codex/AGENTS.md",
        "codex/instructions",
        config_name,
        shared_name,
        slots_name,
        map_name,
        text=False,
    )
    rows = []
    for entry in inventory.split(b"\0"):
        if not entry:
            continue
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
        rows.append({"path": path, "git_object": oid})
    contents = {
        row["path"]: blob for row, blob in zip(rows, installer.source_blobs(root, rows))
    }
    if "codex/AGENTS.md" not in contents:
        raise ValueError("Reviewed AGENTS.md is missing")
    renderer = installer.module(
        "guidance_policy_renderer", root / "scripts/generate-codex-policy.py"
    )
    bundle = json.loads(
        contents.pop(config_name), object_pairs_hook=renderer.unique_object
    )
    provenance_bytes = contents.pop(slots_name, None)
    if (
        not isinstance(bundle, dict)
        or set(bundle) != set(renderer.NAMES)
        or any(not isinstance(profile, dict) for profile in bundle.values())
    ):
        raise ValueError("Incomplete reviewed policy/profile bundle")
    if shared_name in contents:
        import tomllib

        if provenance_bytes is None:
            raise MissingPermissionMapping(
                "Reviewed shared config is missing its permission path mapping"
            )
        provenance = json.loads(
            provenance_bytes, object_pairs_hook=renderer.unique_object
        )
        shared = tomllib.loads(contents.pop(shared_name).decode())
        bundle["config"] = renderer.config_template(
            shared, bundle["config"], provenance["permission_path_slots"]
        )
    projection = installer.installation_projection(
        json.loads(contents.pop(map_name), object_pairs_hook=renderer.unique_object)
    )
    return (
        {name.removeprefix("codex/"): data for name, data in contents.items()},
        bundle,
        projection,
    )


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


def read_runtime_file(path: Path) -> bytes:
    """Read an owned file without following symlinks in any path component."""
    limit = 16 * 1024 * 1024
    with runtime_parent(path) as directory:
        fd = os.open(
            path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
        )
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(fd)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or before.st_uid != os.getuid()
                or before.st_mode & 0o022
                or before.st_size > limit
            ):
                raise ValueError(
                    "Installed input must be an owned unshared regular file"
                )
            data = stream.read(limit + 1)
            after = os.fstat(fd)
            if len(data) > limit or (
                before.st_size,
                before.st_mtime_ns,
                before.st_ctime_ns,
            ) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError("Installed input changed while reading")
            with runtime_parent(path) as current:
                named = os.stat(path.name, dir_fd=current, follow_symlinks=False)
            if (named.st_dev, named.st_ino, named.st_ctime_ns) != (
                after.st_dev,
                after.st_ino,
                after.st_ctime_ns,
            ):
                raise ValueError("Installed input changed while reading")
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


def check_runtime_instructions(
    root: Path, runtime: Path, *, errors: list[str] | None = None
) -> list[str]:
    """Compare managed files and prompt settings without displaying runtime content."""
    spec = importlib.util.spec_from_file_location(
        "guidance_installer", root / "codex/scripts/install-codex.py"
    )
    if spec is None or spec.loader is None:
        raise ImportError("Cannot load module from the selected source file")
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    scope = installer.SCOPE
    runtime = scope.physical(runtime.absolute())
    source, bundle, projection = reviewed_instructions(root, installer)
    canonical = bundle["config"]
    if runtime.name != ".codex" or not runtime.is_dir():
        raise ValueError("Installed Dots Codex directory is missing")
    if errors is None:
        errors = []

    def read_managed(name: str) -> bytes:
        try:
            return read_runtime_file(runtime / name)
        except (OSError, ValueError):
            errors.append(f"Cannot verify installed input: {name}")
            raise

    with ExitStack() as stack:
        try:
            stack.enter_context(
                installer.installation_lock(runtime.parent, existing_only=True)
            )
        except BlockingIOError:
            return [
                "Installation is busy. Retry the freshness check after it finishes."
            ]
        directories = runtime / "instructions"
        scope.physical(directories)
        if not directories.is_dir():
            raise ValueError("Installed instruction directory is missing")

        override = runtime / "AGENTS.override.md"
        if override.is_symlink() or override.exists():
            errors.append(
                "Installed AGENTS.override.md can override the canonical instructions"
            )
        unexpected = 0
        for path in directories.rglob("*"):
            scope.physical(path)
            if not path.is_dir() and path.relative_to(runtime).as_posix() not in source:
                unexpected += 1
        if unexpected:
            errors.append(
                f"Unexpected entries in the installed instruction directory: {unexpected}"
            )
        for name, expected in sorted(source.items()):
            path = scope.physical(runtime / name)
            if not path.exists():
                errors.append(f"Missing installed instruction: {name}")
            elif read_managed(name) != expected:
                errors.append(
                    f"Installed instruction differs from canonical source: {name}"
                )

        observed = tomllib.loads(read_managed("config.toml").decode("utf-8"))
        if "profile" in observed:
            errors.append(
                "Installed root configuration uses a retired profile selector"
            )
        if "profiles" in observed:
            errors.append(
                "Installed legacy embedded profiles are outside the managed policy"
            )
        compat = installer.module(
            "guidance_profile_comparison",
            root / "codex/scripts/desktop_compatibility.py",
        )
        model_overrides = (
            "instructions",
            "model_instructions_file",
            "include_permissions_instructions",
            "include_apps_instructions",
            "include_collaboration_mode_instructions",
        )
        for key in (
            "developer_instructions",
            "project_doc_max_bytes",
            "project_doc_fallback_filenames",
            "project_root_markers",
            *model_overrides,
        ):
            if not compat.equal(
                compat.get(canonical, (key,)), compat.get(observed, (key,))
            ):
                errors.append(
                    f"Installed instruction setting differs from canonical source: {key}"
                )
        if skill_instruction_override(canonical) != skill_instruction_override(
            observed
        ):
            errors.append(
                "Installed instruction setting differs from canonical source: skills.include_instructions"
            )
        reference_bytes = read_managed(".dots-package.json")
        reference = json.loads(reference_bytes, object_pairs_hook=scope.unique)
        if (
            not isinstance(reference, dict)
            or set(reference) != {"schema_version", "state_dir"}
            or type(reference["schema_version"]) is not int
            or reference["schema_version"] != 1
            or not isinstance(reference["state_dir"], str)
        ):
            raise ValueError("Installed package reference is malformed")
        state = scope.physical(Path(reference["state_dir"]))
        if (
            state == runtime.parent
            or not state.is_relative_to(runtime.parent)
            or state.is_relative_to(runtime)
        ):
            raise ValueError("Installed package reference leaves its private boundary")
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
        selected = installer.selected_compact_prompt(
            observed.get("experimental_compact_prompt_file"), package
        )
        if "compact_prompt" in observed:
            errors.append("Installed inline compact prompt shadows the active package")
        if selected is None:
            errors.append("Installed compact prompt does not select the active package")
        else:
            canonical_prompt = package / "instructions/compact-prompt.md"
            expected_prompt = source["instructions/compact-prompt.md"]
            if (
                read_runtime_file(canonical_prompt) != expected_prompt
                or selected != canonical_prompt
                and read_runtime_file(selected) != expected_prompt
            ):
                errors.append(
                    "Active package compact prompt differs from canonical source"
                )
        desktop = observed.get("desktop", {})
        if not isinstance(desktop, dict):
            raise ValueError("Installed Desktop instruction configuration is malformed")
        rows = []
        if any(row["path"] == installer.MACHINE_POLICY for row in marker["files"]):
            policy, _ = installer.installed_machine_policy(
                runtime.parent, verified_reference=reference_bytes
            )
            rows = policy["desktop"]
        errors.extend(
            compat.desktop_instruction_errors(
                canonical, observed, rows, installer.STUDIO_INSTRUCTION_PATHS
            )
        )
        profile_overrides = (
            *model_overrides,
            "compact_prompt",
            "experimental_compact_prompt_file",
        )
        paths = (*installer.INSTRUCTION_PROMPTS, *((key,) for key in profile_overrides))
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
            if "profile" in installed:
                errors.append(
                    f"Installed standalone profile uses a retired selector: {filename}"
                )
            if not isinstance(installed.get("desktop", {}), dict):
                raise ValueError(
                    "Installed profile Desktop instruction configuration is malformed"
                )
            if skill_instruction_override(profile) != skill_instruction_override(
                installed
            ):
                errors.append(
                    f"Installed instruction setting differs from canonical source: {filename} (skills.include_instructions)"
                )
            for path in paths:
                if not compat.equal(
                    compat.get(profile, path), compat.get(installed, path)
                ):
                    errors.append(
                        f"Installed instruction setting differs from canonical source: {filename} ({'.'.join(path)})"
                    )
        return errors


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
