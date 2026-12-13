"""Validate canonical public guidance and read its reviewed Git inventory."""

import hashlib
import json
import re
import tomllib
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


def verify_provenance_file(root: Path, row: dict) -> str | None:
    path = root / row["path"]
    if (
        path.is_symlink()
        or not path.resolve().is_relative_to(root)
        or not path.is_file()
    ):
        return "Missing or outside public source: " + row["path"]
    if hashlib.sha256(path.read_bytes()).hexdigest() != row.get("candidate_sha256"):
        return "Guidance provenance drift: " + row["path"]
    return None


def check_provenance(root: Path) -> list[str]:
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
        if failure := verify_provenance_file(root, row):
            errors.append(failure)
    return errors


def check_pointer(root: Path, path: Path, href: object) -> str | None:
    if href is not None and not isinstance(href, str):
        return f"Invalid link attribute in {path.relative_to(root)}"
    parsed = urlsplit(href or "")
    if parsed.scheme or parsed.netloc:
        return None
    target = (path.parent / unquote(parsed.path)).resolve() if parsed.path else path
    if not target.is_relative_to(root) or not target.is_file():
        return f"{path.relative_to(root)}: missing local Context Pointer {href}"
    if parsed.fragment and unquote(parsed.fragment) not in anchors(target.read_text()):
        return f"{path.relative_to(root)}: missing heading {href}"
    return None


def context_pointer_errors(root: Path, path: Path, text: str):
    for token in MARKDOWN.parse(text):
        for child in token.children or []:
            if child.type not in {"link_open", "image"}:
                continue
            href = child.attrGet("href" if child.type == "link_open" else "src")
            if failure := check_pointer(root, path, href):
                yield failure


def check_guidance_document(root: Path, path: Path) -> list[str]:
    if path.is_symlink() or not path.resolve().is_relative_to(root):
        return ["Guidance must be a canonical local file"]
    text = path.read_text()
    errors: list[str] = []
    if re.search(r"/Users/[^/\s]+|JSC-\d+", text):
        errors.append(
            "Private path or operational identifier: "
            + path.relative_to(root).as_posix()
        )
    errors.extend(context_pointer_errors(root, path, text))
    return errors


PORTABLE_SAFEGUARDS = (
    "Permission availability is capability, not task authorization",
    "Preserve hooks and permissions",
    "stale-head, unauthenticated, failed or missing",
    "current-head receipt",
    "runtime databases",
    "outgoing owner",
    "instructions/agents/16-git-and-release.md",
)
RELEASE_SAFEGUARDS = (
    "current full head",
    "write-receipt",
    "full review",
    "informational",
    "quorum",
)


def check_safeguards(root: Path) -> list[str]:
    baseline = (root / "codex/AGENTS.md").read_text()
    errors = [
        "Portable baseline lost a safeguard: " + item
        for item in PORTABLE_SAFEGUARDS
        if item not in baseline
    ]
    release = (root / "codex/instructions/agents/16-git-and-release.md").read_text()
    errors.extend(
        "Release contract lost a safeguard: " + item
        for item in RELEASE_SAFEGUARDS
        if item not in release
    )
    return errors


def check_tree(root: Path) -> list[str]:
    root = root.resolve()
    errors = check_provenance(root)
    documents = [
        root / "AGENTS.md",
        root / "codex/AGENTS.md",
        *sorted((root / "codex/instructions").rglob("*.md")),
    ]
    for path in documents:
        errors.extend(check_guidance_document(root, path))
    errors.extend(check_safeguards(root))
    return errors


POLICY_BUNDLE = "codex/templates/policy-bundle.json"
PROJECTION_MAP = "codex/templates/projection-map.json"
REVIEWED_SOURCE_PATHS = (
    "codex/AGENTS.md",
    "codex/instructions",
    "codex/config.toml",
    "codex/templates/policy-provenance.json",
    POLICY_BUNDLE,
    PROJECTION_MAP,
)


def reviewed_inventory(root: Path, installer):
    commit = installer.git_output(
        root, "rev-parse", "--verify", "HEAD^{commit}"
    ).strip()
    if not installer.git_object_id(commit):
        raise ValueError("Invalid source commit")
    args = ("ls-tree", "-rz", "--full-tree", commit, "--", *REVIEWED_SOURCE_PATHS)
    inventory = installer.git_output(root, *args, text=False)
    return parse_reviewed_inventory(inventory, commit, installer)


def parse_reviewed_inventory(
    inventory: bytes, commit: str, installer
) -> list[dict[str, str]]:
    return [
        read_reviewed_entry(entry, commit, installer)
        for entry in inventory.split(b"\0")
        if entry
    ]


def read_reviewed_entry(entry: bytes, commit: str, installer) -> dict[str, str]:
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


def reviewed_instructions(root: Path, installer) -> tuple[dict[str, bytes], dict, dict]:
    """Read the same immutable source bytes that the normal installer packages."""
    rows = reviewed_inventory(root, installer)
    contents = {
        row["path"]: blob for row, blob in zip(rows, installer.source_blobs(root, rows))
    }
    if "codex/AGENTS.md" not in contents:
        raise ValueError("Reviewed AGENTS.md is missing")
    bundle, projection = reviewed_policy_metadata(root, installer, contents)
    return (
        {name.removeprefix("codex/"): data for name, data in contents.items()},
        bundle,
        projection,
    )


def check_reviewed_bundle(bundle: object, names: tuple[str, ...]) -> None:
    if (
        not isinstance(bundle, dict)
        or set(bundle) != set(names)
        or any(not isinstance(profile, dict) for profile in bundle.values())
    ):
        raise ValueError("Incomplete reviewed policy/profile bundle")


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


def reviewed_policy_metadata(
    root: Path, installer, contents: dict[str, bytes]
) -> tuple[dict, dict]:
    source = root / "scripts/generate-codex-policy.py"
    renderer = installer.module("guidance_policy_renderer", source)
    bundle = json.loads(
        contents.pop(POLICY_BUNDLE), object_pairs_hook=renderer.unique_object
    )
    check_reviewed_bundle(bundle, renderer.NAMES)
    bind_shared(contents, renderer, bundle)
    raw = contents.pop(PROJECTION_MAP)
    projection = json.loads(raw, object_pairs_hook=renderer.unique_object)
    return bundle, installer.installation_projection(projection)
