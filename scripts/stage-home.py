"""Stage reviewed defaults in a disposable home; never modify the live home."""

import argparse
import hashlib
import os
import pwd
import re
import stat
import tomllib
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MISE = "home/private_dot_config/mise"
FILES = {
    "home/dot_Brewfile": ".Brewfile",
    f"{MISE}/config.toml": ".config/mise/config.toml",
    f"{MISE}/mise.lock": ".config/mise/mise.lock",
    "home/private_dot_config/ghostty/config": ".config/ghostty/config",
    "home/private_dot_config/zellij/config.kdl": ".config/zellij/config.kdl",
    "home/dot_local/bin/env": ".local/bin/env",
    "home/dot_zshenv": ".zshenv",
    "codex/policy.md": ".codex/AGENTS.md",
}


def open_directory(path):
    """Open each component without following symlinks, including ancestors."""
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in path.parts[1:]:
            child = os.open(
                component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
            )
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_regular_at(
    parent_fd, name, *, non_regular_error="Only regular files are supported"
):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError(non_regular_error)
        return stream.read()


def read_regular(path):
    parent = open_directory(path.parent)
    try:
        return read_regular_at(parent, path.name)
    finally:
        os.close(parent)


def disposable_target(target):
    target = Path(os.path.abspath(target))
    temporary_root = Path("/tmp").resolve()
    if target == temporary_root or not target.is_relative_to(temporary_root):
        raise ValueError(
            "Target must be a disposable directory under the system temporary directory"
        )
    exclude_live_paths(target)
    return target


def exclude_live_paths(target):
    # Resolve only for the exclusion check; actual access never follows symlinks.
    resolved = target.resolve()
    account_home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    if (
        resolved.is_relative_to(account_home)
        or resolved == Path.home().resolve()
        or resolved == ROOT
        or ROOT.is_relative_to(resolved)
    ):
        raise ValueError("Live home and source directories are not staging targets")


LOCK_FILES = {
    "aube": ("aube-lock.yaml", "package.json"),
    "uv": ("uv.lock", "pyproject.toml"),
}


def locked_pair(kind, reference):
    folder = reference["path"]
    if not re.fullmatch(
        r"\.mise/locks/[\w-]+/[\w-]+(?:\.[\w-]+)*(?:~[0-9a-f]{8})?", folder
    ):
        raise ValueError("Invalid mise dependency path")
    lock, project = LOCK_FILES[kind]
    # chezmoi stores the hidden .mise folder as dot_mise.
    source = ROOT / MISE / folder.replace(".mise/", "dot_mise/", 1)
    payload = read_regular(source / lock)
    if "sha256:" + hashlib.sha256(payload).hexdigest() != reference["digest"]:
        raise ValueError("Dependency lock digest mismatch: " + folder)
    yield f".config/mise/{folder}/{lock}", payload
    yield f".config/mise/{folder}/{project}", read_regular(source / project)


def mise_dependencies(raw):
    lock = tomllib.loads(raw.decode())
    if lock.get("lockfile_version") != 5:
        raise ValueError("Expected mise lockfile version 5")
    rows = (row for group in lock["tools"].values() for row in group)
    for row in rows:
        for kind in LOCK_FILES.keys() & row.keys():
            yield from locked_pair(kind, row[kind])


def locked_versions(rows):
    """Collect pinned versions before loading their dependency files."""
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Invalid mise lock entries")
    versions = set()
    for row in rows:
        if not isinstance(row.get("version"), str):
            raise ValueError("Invalid mise lock version")
        versions.add(row["version"])
    return versions


def verify_mise_pair(config_bytes, lock_bytes):
    """Check the exact bytes about to be staged, before any target writes."""
    config = tomllib.loads(config_bytes.decode()).get("tools")
    lock = tomllib.loads(lock_bytes.decode()).get("tools")
    if not isinstance(config, dict) or not config or not isinstance(lock, dict):
        raise ValueError("Expected mise tool tables")
    versions = {name: locked_versions(rows) for name, rows in lock.items()}
    for name, request in config.items():
        pin = request.get("version") if isinstance(request, dict) else request
        if (
            not isinstance(pin, str)
            or pin == "latest"
            or pin not in versions.get(name, ())
        ):
            raise ValueError("Missing or inconsistent mise lock pin: " + name)


def stage_payloads(preview):
    """Load every source before starting any writes to the target."""
    sources = {name: read_regular(ROOT / name) for name in FILES}
    verify_mise_pair(sources[f"{MISE}/config.toml"], sources[f"{MISE}/mise.lock"])
    payloads = [(relative, sources[name]) for name, relative in FILES.items()]
    payloads.extend(mise_dependencies(sources[f"{MISE}/mise.lock"]))
    if preview is not None:
        if not isinstance(preview, bytes):
            raise ValueError("Preview must be validated bytes")
        # Never project an experimental template over real Codex configuration.
        payloads.append((".dots-preview/codex-config.toml", preview))
    return payloads


def preflight(target, relative, payload):
    candidate = target / relative
    for parent in [candidate, *candidate.parents]:
        if parent == target:
            break
        if parent.is_symlink():
            raise ValueError("Symlink target rejected")
        if parent != candidate and parent.exists() and not parent.is_dir():
            raise ValueError("Non-directory target ancestor rejected")
    if candidate.exists() and read_regular(candidate) != payload:
        raise ValueError("Existing different file preserved: " + relative)


def open_child(fd, component):
    """Return a directory handle even when another stager created the directory."""
    try:
        os.mkdir(component, mode=0o700, dir_fd=fd)
    except FileExistsError:
        pass
    return os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)


@contextmanager
def output_parent(root_fd, relative):
    """Keep the selected parent directory open through creation or revalidation."""
    parts = Path(relative).parts
    fd = os.dup(root_fd)
    try:
        for component in parts[:-1]:
            child = open_child(fd, component)
            os.close(fd)
            fd = child
        yield fd, parts[-1]
    finally:
        os.close(fd)


def write_default(fd, name, payload):
    """Create a private file exclusively or verify an existing identical copy."""
    try:
        output = os.open(
            name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd
        )
    except FileExistsError:
        # Revalidate the anchored file after preflight, avoiding a replacement race.
        conflict = "Concurrent target conflict preserved"
        if read_regular_at(fd, name, non_regular_error=conflict) != payload:
            raise ValueError(conflict)
    else:
        with os.fdopen(output, "wb") as stream:
            stream.write(payload)


def stage(target, *, preview=None):
    """Preflight the entire set. A write failure can leave partial disposable output."""
    target = disposable_target(target)
    root_fd = open_directory(target)
    try:
        payloads = stage_payloads(preview)
        for relative, payload in payloads:
            preflight(target, relative, payload)
        for relative, payload in payloads:
            with output_parent(root_fd, relative) as (parent, name):
                write_default(parent, name, payload)
    finally:
        os.close(root_fd)
    return len(payloads)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="A write error can leave partial output in the disposable directory.",
    )
    parser.add_argument("--target-home", required=True, type=Path)
    args = parser.parse_args()
    try:
        print(
            f"Staged {stage(args.target_home)} defaults; no packages installed and no secrets loaded."
        )
    except (ValueError, OSError) as error:
        parser.exit(1, f"Staging failed: {error}\n")


if __name__ == "__main__":
    main()
