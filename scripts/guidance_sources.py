"""Validate public guidance files and read their immutable Git inventory."""

import hashlib
import json
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt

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
