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


def _guide_prose_lines(source: str):
    fence = ""
    for line in source.split("\n"):
        marker = re.fullmatch(r" {0,3}(\x60{3,}|~{3,})(.*)", line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip(" \t"):
                fence = ""
        elif marker:
            if marker[1].startswith("\x60") and "\x60" in marker[2]:
                raise ValueError("ambiguous guide fence")
            fence = marker[1]
        else:
            yield line
    if fence:
        raise ValueError("unclosed guide fence")


def _guide_slug(line: str) -> str | None:
    if "<" in line or re.fullmatch(r" {0,3}(?:=+|-+)[ \t]*", line):
        raise ValueError("guide uses HTML or Setext syntax")
    heading = re.fullmatch(r" {0,3}#{1,6}[ \t]+(.*?)[ \t]*", line)
    if heading is None:
        return None
    title = re.sub(r"[ \t]+#+$", "", heading[1])
    if not re.fullmatch(r"[A-Za-z0-9 ,:.-]+", title):
        raise ValueError("ambiguous guide title")
    return re.sub(r"[^a-z0-9 -]", "", title.lower()).replace(" ", "-")


def _guide_anchor_matches(line: str, anchor: str) -> bool:
    slug = _guide_slug(line)
    if slug is None or slug != anchor:
        return False
    if not line.startswith("#"):
        raise ValueError("ambiguous guide heading indentation")
    return True


def has_guide_heading(source: str, anchor: str) -> bool:
    """Verify the narrow ATX heading form used by Dots public guides."""
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    if any(char not in "\t\n" and unicodedata.category(char) in {"Cc", "Cf", "Zl", "Zp"} for char in source):
        return False
    try:
        return sum(_guide_anchor_matches(line, anchor) for line in _guide_prose_lines(source)) == 1
    except ValueError:
        return False


def _normalized_route_links(blob: bytes) -> tuple[tuple[list[tuple[str, str, str]], str], list[str]]:
    text = blob.decode("utf-8")
    spans, guides = [], []
    offset = 0
    for match in LOCAL_LINK.finditer(text):
        if route := GUIDE_ROUTES.get(match[2]):
            spans.append((text[offset:match.start()], match[1], route))
            guides.append(match[2])
            offset = match.end()
    return (spans, text[offset:]), guides


def _pointer_only(before: bytes, after: bytes, guide_exists: GuideExists) -> bool:
    try:
        old_text, old_guides = _normalized_route_links(before)
        new_text, new_guides = _normalized_route_links(after)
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


def _reverse_document_refresh(previous: dict, current: dict, documents: dict[str, tuple[bytes, bytes]]) -> None:
    source_before, source_after = documents[current["path"]]
    old_digest = hashlib.sha256(source_before).hexdigest()
    new_digest = hashlib.sha256(source_after).hexdigest()
    if (previous["candidate_sha256"] != old_digest or current["candidate_sha256"] != new_digest
            or previous != (current | {"candidate_sha256": old_digest})):
        raise ValueError("provenance changes more than the documentary hash")
    current["candidate_sha256"] = old_digest


def _document_hash_refresh(before: bytes, after: bytes, documents: dict[str, tuple[bytes, bytes]]) -> bool:
    try:
        old = json.loads(before, object_pairs_hook=_unique_json)
        new = json.loads(after, object_pairs_hook=_unique_json)
        changed = False
        for previous, current in zip(old["files"], new["files"], strict=True):
            if previous == current:
                continue
            _reverse_document_refresh(previous, current, documents)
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


OPERATOR_HEADINGS = {
    b"## Files\n", b"## Runtime install\n", b"## Runtime validation modes\n", b"## Testing\n",
}
AUTHORITY_FOOTER = b"\n\nProtected PR mutations require one direct operation per tool call."
OPERATOR_HTML_LINES = re.compile(rb"(?m)^.*<[/!?A-Za-z].*$")


def _balanced_operator_fences(section: bytes) -> bool:
    fence = b""
    # Only unambiguous top-level fences qualify for the documentation exception.
    for prefix, marker, rest in re.findall(rb"(?m)^([^\r\n]*?)(\x60{3,}|~{3,})([^\r\n]*)$", section):
        if not fence:
            if prefix or (marker.startswith(b"\x60") and b"\x60" in rest):
                return False
            fence = marker
        elif not prefix and marker.startswith(fence) and not rest.strip(b" \t"):
            fence = b""
    return not fence


def _balanced_operator_markup(section: bytes) -> bool:
    if not _balanced_operator_fences(section):
        return False
    inside_comment = False
    for marker in re.findall(rb"<!--|--!?>", section):
        if (marker == b"<!--") == inside_comment:
            return False
        inside_comment = not inside_comment
    return not inside_comment


def _preserves_testing_footer(previous: bytes, current: bytes) -> bool:
    if previous.count(AUTHORITY_FOOTER) != 1 or current.count(AUTHORITY_FOOTER) != 1:
        return False
    old_prose, old_footer = previous.split(AUTHORITY_FOOTER, 1)
    new_prose, new_footer = current.split(AUTHORITY_FOOTER, 1)
    return old_footer == new_footer and all(map(_balanced_operator_markup, (old_prose, new_prose)))


def _qualified_hook_section(heading: bytes, previous: bytes, current: bytes) -> bool:
    if heading not in OPERATOR_HEADINGS:
        return previous == current
    if (not all(map(_balanced_operator_markup, (previous, current)))
            or OPERATOR_HTML_LINES.findall(previous) != OPERATOR_HTML_LINES.findall(current)):
        return False
    return heading != b"## Testing\n" or _preserves_testing_footer(previous, current)


def _hook_operator_docs_only(before: bytes, after: bytes) -> bool:
    """Keep normative sections and the PR authority footer byte-identical."""
    headings = re.compile(rb"(?m)^(## [^\r\n]+\n)")
    old, new = headings.split(before), headings.split(after)
    names = old[1::2]
    if (before == after or b"\r" in before or b"\r" in after
            or names != new[1::2] or len(set(names)) != len(names) or old[0] != new[0]):
        return False
    return bool(names) and all(
        _qualified_hook_section(heading, previous, current)
        for heading, previous, current in zip(names, old[2::2], new[2::2], strict=True)
    )


def _include_provenance_paths(plain: set[str], exceptions: set[str], read_pair: BlobPair) -> None:
    for name in plain & DOC_PROVENANCE:
        documents = {path: pair for path in exceptions & plain if (pair := read_pair(path)) is not None}
        if (pair := read_pair(name)) and _document_hash_refresh(*pair, documents):
            exceptions.add(name)


def _documentation_paths(records: list[dict[str, str]], read_pair: BlobPair,
                         guide_exists: GuideExists | None) -> set[str]:
    plain = {row["path"] for row in records if row["old_mode"] == row["new_mode"] == "100644"}
    added = {row["path"] for row in records if row["old_mode"] == "000000" and row["new_mode"] == "100644"} & PUBLIC_DOCS
    exceptions = (plain | added) & PUBLIC_DOCS
    hook_readme = "codex/hooks/README.md"
    if hook_readme in plain and (pair := read_pair(hook_readme)) and _hook_operator_docs_only(*pair):
        exceptions.add(hook_readme)
    if guide_exists and "AGENTS.md" in plain and (pair := read_pair("AGENTS.md")) and _pointer_only(*pair, guide_exists):
        exceptions.add("AGENTS.md")
    _include_provenance_paths(plain, exceptions, read_pair)
    if ".gitignore" in plain and (pair := read_pair(".gitignore")) and _docs_allowlist_only(*pair, added):
        exceptions.add(".gitignore")
    return exceptions


def _validate_committed_path(record: object, seen: set[str]) -> str:
    if not isinstance(record, dict) or set(record) != {"path", "old_mode", "new_mode"}:
        raise ValueError("committed-path record must contain path and both modes")
    path = record["path"]
    if not isinstance(path, str) or not path or any(part in {"", ".", ".."} for part in path.split("/")) or "\0" in path:
        raise ValueError("committed path must be a normalized repository-relative path")
    path.encode("utf-8", errors="strict")
    if path in seen:
        raise ValueError("duplicate committed path")
    seen.add(path)
    old, new = record["old_mode"], record["new_mode"]
    if not isinstance(old, str) or not isinstance(new, str) or old not in GIT_FILE_MODES or new not in GIT_FILE_MODES or old == new == "000000":
        raise ValueError("committed path has invalid file modes")
    return path


def _protected_words(path: str) -> set[str]:
    separated = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", path)
    # After an acronym, preserve a whole OAuth or OAuth2 token before the usual split.
    acronyms = re.sub(r"([A-Z]+?)(OAuth2?(?![A-Za-z0-9])|[A-Z][a-z])", r"\1 \2", separated)
    words = set(re.split(r"[^a-z0-9]+", f"{separated} {acronyms}".casefold()))
    if any("JWT" in run for run in re.findall(r"[A-Z]{2,}", path)):
        words.add("jwt")
    return words & HIGH_RISK_WORDS


def _protected_path(path: str, components: list[str]) -> bool:
    return (bool(set(components) & HIGH_RISK_COMPONENTS) or components[-1] in HIGH_RISK_NAMES
            or any(path == suffix or path.endswith("/" + suffix) for suffix in HIGH_RISK_PATH_SUFFIXES))


def _special_mode(old: str, new: str) -> bool:
    regular = {"000000", "100644", "100755"}
    return old not in regular or new not in regular or (new == "100755" and old != "100755")


def _risk_reasons(path: str, record: dict[str, str]) -> list[str]:
    lowered = path.casefold()
    components = lowered.split("/")
    dependency_patterns = ("requirements*.txt", "constraints*.txt", "*.lock", ".env.*")
    misleading = any(unicodedata.category(char) in {"Cc", "Cf", "Zl", "Zp"} for char in path)
    return [reason for reason, matched in (
        ("protected_path", _protected_path(lowered, components)),
        ("protected_keyword", bool(_protected_words(path))),
        ("dependency_or_environment_file", any(fnmatchcase(components[-1], pattern) for pattern in dependency_patterns)),
        ("special_file_mode", _special_mode(record["old_mode"], record["new_mode"])),
        ("unclassified_file_type", not any(fnmatchcase(lowered, pattern) for pattern in ORDINARY_PATTERNS)),
        ("ambiguous_path_characters", "\\" in path or misleading),
    ) if matched]


def _review_risk_report(records: list, high_risk: dict[str, list[str]], documentary: set[str]) -> dict[str, object]:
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


def _finder_only(records, read_pair):
    if records != [{"path": ".gitignore", "old_mode": "100644", "new_mode": "100644"}]:
        return False
    pair = read_pair(".gitignore")
    if not pair:
        return False
    before, after = pair
    return before.endswith(b"\n") and after in (before + b".DS_Store\n", before + b"\n.DS_Store\n")


def _path_risks(records):
    seen: set[str] = set()
    high_risk: dict[str, list[str]] = {}
    for record in records:
        path = _validate_committed_path(record, seen)
        if reasons := _risk_reasons(path, record):
            high_risk[path] = reasons
    return high_risk


def committed_review_requirement(records: object, *, read_document_pair: BlobPair | None = None,
                                 read_ignore_pair: BlobPair | None = None,
                                 guide_exists: GuideExists | None = None) -> dict[str, object]:
    """Classify validated, complete committed paths. Empty input requires the high-risk quorum."""
    if not isinstance(records, list):
        raise TypeError("committed-path records must be an array")
    high_risk = _path_risks(records)
    documentary = _documentation_paths(records, read_document_pair, guide_exists) if read_document_pair else set()
    for path in documentary:
        high_risk.pop(path, None)
    if read_ignore_pair and _finder_only(records, read_ignore_pair):
        high_risk.pop(".gitignore", None)
    return _review_risk_report(records, high_risk, documentary)
