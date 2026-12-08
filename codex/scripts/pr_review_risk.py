"""Classify complete committed-path records for the readiness review gate.

This pure helper neither collects a diff nor grants readiness. Its caller must
supply every record from a validated committed diff, including deletions and
both sides of renames, then enforce independent reviews and all other gates.
The readiness consumer collects committed records and enforces this quorum.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Callable
from fnmatch import fnmatchcase

HIGH_RISK_COMPONENTS = frozenset({
    ".agents", ".agent", ".codex", ".github", ".circleci", "agents", "codex",
    "auth", "authentication", "authorization", "security", "permissions",
    "policy", "policies", "governance", "instructions", "hooks", "rules",
    "migrations", "deploy", "deployment", "infra", "automations", "requirements", "constraints",
})
HIGH_RISK_NAMES = frozenset({
    "agents.md", "claude.md", "gemini.md", "codestyle.md", "contributing.md",
    "security.md", "codeowners", "makefile", "dockerfile", "harness.contract.json",
    "package.json", "package-lock.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "yarn.lock",
    "pyproject.toml", "uv.lock", "poetry.lock", "cargo.toml", "cargo.lock",
    "go.mod", "go.sum", "gemfile", "gemfile.lock", ".env", "mise.toml", ".mise.toml",
    "package.swift", "package.resolved", "composer.json", "composer.lock",
    "setup.py", "setup.cfg", "build.gradle", "build.gradle.kts", "pom.xml",
    ".coderabbit.yaml", ".coderabbit.yml",
})
HIGH_RISK_PATH_SUFFIXES = ("mise/config.toml", "scripts/link-configs.sh")
HIGH_RISK_WORDS = HIGH_RISK_COMPONENTS | frozenset({
    "permission", "readiness", "review", "approval", "credential", "credentials",
    "secret", "secrets", "credential", "credentials",
    "workflow", "signing", "cryptography", "identity", "privilege", "privileges",
    "release", "publish", "deployment", "runner",
    "oauth", "oauth2", "login", "password", "jwt",
    "claude", "gemini",
})
ORDINARY_PATTERNS = (
    "*.md", "*.rst", "*.adoc", "*.png", "*.jpg", "*.jpeg",
    "*.webp", "*.gif", "*.ico",
    "*.py", "*.js", "*.jsx", "*.ts", "*.tsx", "*.mjs", "*.cjs",
    "*.swift", "*.rs", "*.go", "*.java", "*.kt", "*.kts", "*.rb",
    "*.c", "*.h", "*.cc", "*.cpp", "*.hpp", "*.cs", "*.php",
    "*.sh", "*.bash", "*.zsh", "*.sql", "*.html", "*.css", "*.scss",
    "*.vue", "*.svelte", "*.json", "*.yaml", "*.yml", "*.toml", "*.txt",
)
GIT_FILE_MODES = frozenset({"000000", "100644", "100755", "120000", "160000"})
PUBLIC_DOCS = frozenset({
    "README.md", "MIGRATION.md", "ARCHITECTURE.md", "GLOSSARY.md",
    "docs/installation.md", "docs/policy-reference.md", "docs/validation.md",
})
DOC_PROVENANCE = frozenset({
    "codex/templates/reconciliation-provenance.json",
    "codex/templates/guidance-provenance.json",
    "codex/templates/helper-provenance.json",
})
GUIDE_ROUTES = {
    "README.md#verify-locally": "validation",
    "README.md#local-checks": "validation",
    "docs/validation.md#local-checks": "validation",
    "README.md#first-machine-installation-candidate": "installation",
    "docs/installation.md#first-machine-installation-candidate": "installation",
}
LOCAL_LINK = re.compile(r"(?<![!\\])\[([^\[\]\n]+)\]\(([A-Za-z0-9_./-]+\.md#[a-z0-9-]+)\)")
BlobPair = Callable[[str], tuple[bytes, bytes] | None]
GuideExists = Callable[[str], bool]


def has_guide_heading(source: str, anchor: str) -> bool:
    """Verify the narrow ATX heading form used by Dots public guides."""
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    if any(char not in "\t\n" and unicodedata.category(char) in {"Cc", "Cf", "Zl", "Zp"} for char in source):
        return False
    fence = ""
    headings = 0
    for line in source.split("\n"):
        marker = re.fullmatch(r" {0,3}(`{3,}|~{3,})(.*)", line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip(" \t"):
                fence = ""
            continue
        if marker:
            if marker[1].startswith("`") and "`" in marker[2]:
                return False
            fence = marker[1]
            continue
        if "<" in line or re.fullmatch(r" {0,3}(?:=+|-+)[ \t]*", line):
            return False  # Leave HTML and Setext headings under full review.
        heading = re.fullmatch(r" {0,3}#{1,6}[ \t]+(.*?)[ \t]*", line)
        if heading:
            title = re.sub(r"[ \t]+#+$", "", heading[1])
            if not re.fullmatch(r"[A-Za-z0-9 ,:.-]+", title):
                return False
            slug = re.sub(r"[^a-z0-9 -]", "", title.lower()).replace(" ", "-")
            if slug == anchor and not line.startswith("#"):
                return False
            headings += slug == anchor
    return headings == 1 and not fence


def _pointer_only(before: bytes, after: bytes, guide_exists: GuideExists) -> bool:
    def normalized(blob: bytes) -> tuple[tuple[list[tuple[str, str, str]], str], list[str]]:
        text = blob.decode("utf-8")
        spans = []
        guides = []
        offset = 0
        for match in LOCAL_LINK.finditer(text):
            if route := GUIDE_ROUTES.get(match[2]):
                spans.append((text[offset:match.start()], match[1], route))
                guides.append(match[2])
                offset = match.end()
        return (spans, text[offset:]), guides

    try:
        old_text, old_guides = normalized(before)
        new_text, new_guides = normalized(after)
    except UnicodeDecodeError:
        return False
    return before != after and old_text == new_text and all(
        old == new or guide_exists(new) for old, new in zip(old_guides, new_guides, strict=True)
    )


def _unique_json(fields: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(fields)
    if len(result) != len(fields):
        raise ValueError("Duplicate provenance key")
    return result


def _document_hash_refresh(before: bytes, after: bytes, documents: dict[str, tuple[bytes, bytes]]) -> bool:
    try:
        old = json.loads(before, object_pairs_hook=_unique_json)
        new = json.loads(after, object_pairs_hook=_unique_json)
        changed = False
        for previous, current in zip(old["files"], new["files"], strict=True):
            if previous == current:
                continue
            name = current["path"]
            source_before, source_after = documents[name]
            old_digest = hashlib.sha256(source_before).hexdigest()
            new_digest = hashlib.sha256(source_after).hexdigest()
            if (previous["candidate_sha256"] != old_digest or current["candidate_sha256"] != new_digest
                    or previous != (current | {"candidate_sha256": old_digest})):
                return False
            current["candidate_sha256"] = old_digest
            changed = True
        return changed and json.dumps(old, sort_keys=True) == json.dumps(new, sort_keys=True)
    except (KeyError, TypeError, ValueError, RecursionError):
        return False


def _docs_allowlist_only(before: bytes, after: bytes, added_docs: set[str]) -> bool:
    allowed = {f"!/{name}".encode() for name in added_docs}
    original = before.splitlines(keepends=True)
    proposed = after.splitlines(keepends=True)
    additions = {entry for entry in proposed if entry not in original}
    return bool(additions) and all(entry.endswith(b"\n") and entry[:-1] in allowed for entry in additions) and (
        [entry for entry in proposed if entry not in additions] == original
        and len(proposed) == len(original) + len(additions)
    )


def _balanced_operator_markup(section: bytes) -> bool:
    fence = b""
    # Only unambiguous top-level fences qualify for the documentation exception.
    for prefix, marker, rest in re.findall(rb"(?m)^([^\r\n]*?)(`{3,}|~{3,})([^\r\n]*)$", section):
        if not fence:
            if prefix or (marker.startswith(b"`") and b"`" in rest):
                return False
            fence = marker
        elif not prefix and marker.startswith(fence) and not rest.strip(b" \t"):
            fence = b""
    inside_comment = False
    for marker in re.findall(rb"<!--|--!?>", section):
        if (marker == b"<!--") == inside_comment:
            return False
        inside_comment = not inside_comment
    return not fence and not inside_comment


def _hook_operator_docs_only(before: bytes, after: bytes) -> bool:
    """Keep normative sections and the PR authority footer byte-identical."""
    headings = re.compile(rb"(?m)^(## [^\r\n]+\n)")
    old, new = headings.split(before), headings.split(after)
    names = old[1::2]
    if (before == after or b"\r" in before or b"\r" in after
            or names != new[1::2] or len(set(names)) != len(names) or old[0] != new[0]):
        return False
    operator_headings = {
        b"## Files\n", b"## Runtime install\n",
        b"## Runtime validation modes\n", b"## Testing\n",
    }
    authority = b"\n\nProtected PR mutations require one direct operation per tool call."
    # Incomplete HTML openers can also change the meaning of later sections.
    html_lines = re.compile(rb"(?m)^.*<[/!?A-Za-z].*$")
    for heading, previous, current in zip(names, old[2::2], new[2::2], strict=True):
        if heading in operator_headings and (
            not all(map(_balanced_operator_markup, (previous, current)))
            or html_lines.findall(previous) != html_lines.findall(current)
        ):
            return False
        if heading == b"## Testing\n":
            if previous.count(authority) != 1 or current.count(authority) != 1:
                return False
            previous_prose, previous_footer = previous.split(authority, 1)
            current_prose, current_footer = current.split(authority, 1)
            if previous_footer != current_footer or not all(map(_balanced_operator_markup, (previous_prose, current_prose))):
                return False
        elif heading not in operator_headings and previous != current:
            return False
    return bool(names)


def _documentation_paths(records: list[dict[str, str]], read_pair: BlobPair,
                         guide_exists: GuideExists | None) -> set[str]:
    plain = {row["path"] for row in records if row["old_mode"] == row["new_mode"] == "100644"}
    added_docs = {row["path"] for row in records if row["old_mode"] == "000000" and row["new_mode"] == "100644"} & PUBLIC_DOCS
    exceptions = (plain | added_docs) & PUBLIC_DOCS
    hook_readme = "codex/hooks/README.md"
    if hook_readme in plain and (pair := read_pair(hook_readme)) and _hook_operator_docs_only(*pair):
        exceptions.add(hook_readme)
    if guide_exists and "AGENTS.md" in plain and (pair := read_pair("AGENTS.md")) and _pointer_only(*pair, guide_exists):
        exceptions.add("AGENTS.md")
    for name in plain & DOC_PROVENANCE:
        documents = {path: pair for path in exceptions & plain if (pair := read_pair(path)) is not None}
        if (pair := read_pair(name)) and _document_hash_refresh(*pair, documents):
            exceptions.add(name)
    if ".gitignore" in plain and (pair := read_pair(".gitignore")) and _docs_allowlist_only(*pair, added_docs):
        exceptions.add(".gitignore")
    return exceptions


def committed_review_requirement(records: object, *, read_document_pair: BlobPair | None = None,
                                 guide_exists: GuideExists | None = None) -> dict[str, object]:
    """Validate transport records and classify risk without reviewing content.

    Empty input is high risk. Malformed records fail closed rather than being
    discarded. Known source, tests, documentation and configuration are ordinary
    unless a consequential path, dependency manifest or mode change escalates
    them. This path classifier does not replace the independent content review.
    """
    if not isinstance(records, list):
        raise TypeError("committed-path records must be an array")
    seen: set[str] = set()
    high_risk: dict[str, list[str]] = {}
    for record in records:
        if not isinstance(record, dict) or set(record) != {"path", "old_mode", "new_mode"}:
            raise ValueError("committed-path record must contain path and both modes")
        path = record["path"]
        old_mode, new_mode = record["old_mode"], record["new_mode"]
        if not isinstance(path, str) or not path or any(part in {"", ".", ".."} for part in path.split("/")) or "\0" in path:
            raise ValueError("committed path must be a normalized repository-relative path")
        path.encode("utf-8", errors="strict")
        if path in seen:
            raise ValueError("duplicate committed path")
        seen.add(path)
        if not isinstance(old_mode, str) or not isinstance(new_mode, str) or old_mode not in GIT_FILE_MODES or new_mode not in GIT_FILE_MODES or old_mode == new_mode == "000000":
            raise ValueError("committed path has invalid file modes")
        lowered = path.casefold()
        components = lowered.split("/")
        separated = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", path)
        # After an acronym, prefer a whole OAuth or OAuth2 token before
        # falling back to the usual capital-plus-lowercase boundary.
        acronym_split = re.sub(r"([A-Z]+?)(OAuth2?(?![A-Za-z0-9])|[A-Z][a-z])", r"\1 \2", separated)
        words = set(re.split(r"[^a-z0-9]+", f"{separated} {acronym_split}".casefold()))
        if any('JWT' in run for run in re.findall(r'[A-Z]{2,}', path)):
            words.add('jwt')
        regular_modes = {"000000", "100644", "100755"}
        special = old_mode not in regular_modes or new_mode not in regular_modes
        special = special or (new_mode == "100755" and old_mode != "100755")
        ordinary = any(fnmatchcase(lowered, pattern) for pattern in ORDINARY_PATTERNS)
        misleading = any(unicodedata.category(char) in {"Cc", "Cf", "Zl", "Zp"} for char in path)
        reasons = [reason for reason, matches in (
            ("protected_path", bool(set(components) & HIGH_RISK_COMPONENTS)
             or components[-1] in HIGH_RISK_NAMES
             or any(lowered == suffix or lowered.endswith("/" + suffix) for suffix in HIGH_RISK_PATH_SUFFIXES)),
            ("protected_keyword", bool(words & HIGH_RISK_WORDS)),
            ("dependency_or_environment_file", any(fnmatchcase(components[-1], pattern) for pattern in (
                "requirements*.txt", "constraints*.txt", "*.lock", ".env.*",
            ))),
            ("special_file_mode", special),
            ("unclassified_file_type", not ordinary),
            ("ambiguous_path_characters", "\\" in path or misleading),
        ) if matches]
        if reasons:
            high_risk[path] = reasons
    documentary = _documentation_paths(records, read_document_pair, guide_exists) if read_document_pair else set()
    for path in documentary:
        high_risk.pop(path, None)
    high = bool(high_risk) or not records
    return {
        "risk_tier": "high" if high else "ordinary",
        "required_bot_review_count": 2 if high else 1,
        "high_risk_paths": sorted(high_risk),
        "high_risk_reasons": dict(sorted(high_risk.items())),
        "documentary_paths": sorted(documentary),
        "documentation_only": bool(records) and len(documentary) == len(records),
        "risk_basis": ("complete committed diff; protected and unclassified changes require two bots unless proved documentary"
                       if records else "no committed paths established; two bots required"),
    }
