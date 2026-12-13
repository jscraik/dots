"""Materialize the pinned, complete hook runtime without installing it."""

import argparse
import hashlib
import json
import os
import platform as host_platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

LOCK = Path(__file__).resolve().parents[1] / "templates/hook-toolchain-lock.json"


NATIVE_PLATFORMS = {
    ("darwin", "arm64"): "darwin-arm64",
    ("darwin", "x86_64"): "darwin-amd64",
    ("linux", "x86_64"): "linux-amd64",
}


def member_path(root, name):
    parts = Path(name).parts
    if Path(name).is_absolute() or ".." in parts:
        raise ValueError("Archive member leaves the payload")
    target = root.joinpath(*parts)
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError("Archive member traverses an external link")
    return target


def extract_file(stream, item, target):
    source = stream.extractfile(item)
    if source is None:
        raise ValueError("Archive file has no content")
    with source, target.open("xb") as output:
        shutil.copyfileobj(source, output)
    target.chmod(0o755 if item.mode & stat.S_IXUSR else 0o644)


def extract_member(stream, item, root):
    target = member_path(root, item.name)
    if item.isdir():
        target.mkdir(parents=True, exist_ok=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    if item.issym():
        link = Path(item.linkname)
        if link.is_absolute() or not (target.parent / link).resolve().is_relative_to(root.resolve()):
            raise ValueError("Archive symlink leaves the payload")
        target.symlink_to(item.linkname)
    elif item.isfile():
        extract_file(stream, item, target)
    else:
        raise ValueError("Archive contains an unsupported entry")


def extract(archive, root):
    """Extract regular files and internal symlinks, rejecting special entries."""
    with tarfile.open(archive) as stream:
        for item in stream:
            extract_member(stream, item, root)


def fetch_artifact(name, artifact, staging):
    archive = staging / name
    # GitHub release redirects expire even when a proxy still caches them.
    url = f"{artifact['url']}?download={time.time_ns()}"
    with urllib.request.urlopen(url, timeout=60) as response, archive.open("xb") as target:
        shutil.copyfileobj(response, target)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != artifact["sha256"]:
        raise ValueError("Pinned artifact digest mismatch: " + name)
    return archive


def extract_macos_gh(archive, executable):
    with zipfile.ZipFile(archive) as stream:
        members = [item for item in stream.infolist() if item.filename.endswith("/bin/gh")]
        if len(members) != 1:
            raise ValueError("GitHub CLI archive has ambiguous executables")
        with stream.open(members[0]) as source, executable.open("xb") as target:
            shutil.copyfileobj(source, target)
        executable.chmod(0o755)


def unpack(name, platform, archive, payload):
    if name == "jq":
        shutil.copyfile(archive, payload / "bin/jq")
        (payload / "bin/jq").chmod(0o755)
    elif name == "gh" and platform.startswith("darwin"):
        extract_macos_gh(archive, payload / "bin/gh")
    else:
        extract(archive, payload)
        if name == "gh":
            matches = list(payload.glob("gh_*/bin/gh"))
            if len(matches) != 1:
                raise ValueError("GitHub CLI archive has ambiguous executables")
            shutil.copyfile(matches[0], payload / "bin/gh")
            (payload / "bin/gh").chmod(0o755)


def install_dependencies(payload):
    python = payload / "python/bin/python3.12"
    if not python.is_file():
        raise ValueError("Standalone Python payload is incomplete")
    dependency_lock = LOCK.parents[2] / "requirements/hook-toolchain.lock"
    subprocess.run([
        str(python), "-I", "-m", "pip", "--isolated", "install", "--require-hashes",
        "--only-binary=:all:", "--no-cache-dir", "-r", str(dependency_lock),
    ], check=True, timeout=300)
    (payload / "bin/python3").symlink_to("../python/bin/python3.12")


def prepare_payload(staging, lock, platform, artifacts):
    payload = staging / "payload"
    payload.mkdir()
    (payload / "bin").mkdir()
    for name, artifact in artifacts.items():
        archive = fetch_artifact(name, artifact, staging)
        unpack(name, platform, archive, payload)
    install_dependencies(payload)
    (payload / "toolchain.json").write_text(json.dumps({
        "version": lock["version"], "platform": platform, "artifacts": artifacts,
    }, indent=2) + "\n")
    return payload


def build(platform, output):
    system = "linux" if sys.platform.startswith("linux") else sys.platform
    native = NATIVE_PLATFORMS.get((system, host_platform.machine()))
    if platform != native:
        raise ValueError("Prepare the payload on its native platform")
    lock = json.loads(LOCK.read_text())
    artifacts = lock["platforms"][platform]
    if output.exists() or output.is_symlink():
        raise ValueError("Output must be a new directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        payload = prepare_payload(Path(directory), lock, platform, artifacts)
        os.rename(payload, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=tuple(NATIVE_PLATFORMS.values()), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build(args.platform, args.output.absolute())
