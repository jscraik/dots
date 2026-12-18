"""Check the local Dots PR description against the reviewed Git tree."""

import argparse
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

try:
    from markdown_it import MarkdownIt
except ImportError as error:
    raise SystemExit(
        "PR description blocked. Use the Python environment in docs/validation.md."
    ) from error


ROOT = Path(__file__).resolve().parents[1]
BODY = ROOT / Path(".tmp/pr-description.md")
STAMP = BODY.with_suffix(".sha256")
TEMPLATE = Path("codex/instructions/PULL_REQUEST_TEMPLATE.md")
COMMAND = re.compile(
    r"^- Command: `([^`]+)` -> (pass|fail|blocked|not run)(?: \((.+)\))?$"
)
EMPTY = re.compile(
    r"(?i)^(?:[-* .…_]*|todo|tbd|n\.?a\.?|pending|<[^>]+>|\[[ x]?\])[\s.]*$"
)


def git(*args, strip=True):
    output = subprocess.check_output(
        ["git", *args], cwd=ROOT, encoding="utf-8", timeout=20
    )
    return output.strip() if strip else output


def local_text(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 65536:
        raise ValueError(f"Expected a regular local file at {path}")
    return path.read_text(encoding="utf-8")


def visible_inline(token):
    """Keep source spelling for command examples, excluding HTML comments."""
    text = token.content
    for child in token.children or ():
        if child.type == "html_inline" and child.content.startswith("<!--"):
            text = text.replace(child.content, "", 1)
    return " ".join(text.splitlines()).strip()


def direct_bullet(parent, item):
    return (
        parent.type == "paragraph_open"
        and parent.level == 2
        and item.type == "list_item_open"
        and item.markup == "-"
    )


def blocks(text):
    """Only root headings, paragraphs and direct bullet items provide evidence."""
    tokens = MarkdownIt("commonmark").parse(text)
    for index, token in enumerate(tokens):
        if token.type != "inline":
            continue
        parent = tokens[index - 1]
        if parent.type == "heading_open" and parent.level == 0 and parent.tag == "h2":
            yield True, visible_inline(token)
        elif parent.type == "paragraph_open" and parent.level == 0:
            yield False, visible_inline(token)
        elif direct_bullet(parent, tokens[index - 2]):
            yield False, "- " + visible_inline(token)


def sections(text):
    result = {}
    lines = []
    for heading, value in blocks(text):
        if heading:
            if value in result:
                raise ValueError(f"Duplicate heading {value}")
            lines = result[value] = []
        elif value:
            lines.append(value)
    return result


def fields(lines):
    result = {}
    for line in lines:
        match = re.fullmatch(r"- ([^:]+):\s*(.*)", line)
        if not match or match[1] == "Command":
            continue
        name, value = match.groups()
        if name in result:
            raise ValueError(f"Duplicate field {name}")
        result[name] = value
    return result


def layout(lines):
    """Keep field and checkbox order, permitting consecutive command evidence."""
    result = []
    for line in lines:
        if re.match(r"^- \[[ xX]\] ", line):
            result.append(("checkbox", line[6:]))
        elif line.startswith("- ") and ":" in line:
            item = ("field", line.partition(":")[0])
            if item != ("field", "- Command") or result[-1:] != [item]:
                result.append(item)
    return result


def check_section(name, lines, source):
    if not lines or EMPTY.fullmatch(" ".join(lines)):
        raise ValueError(f"Complete the {name} section")
    if name == "Evidence":
        optional = ("- PR structure:", "- Evidence categories:", "- PR artifacts:")
        lines = [line for line in lines if not line.startswith(optional)]
        source = [line for line in source if not line.startswith(optional)]
    supplied = fields(lines)
    if layout(lines) != layout(source):
        raise ValueError(f"Preserve the {name} fields and checklist in order")
    for label, value in supplied.items():
        if EMPTY.fullmatch(value.strip()):
            raise ValueError(f"Complete {name} / {label}")


def evidence(lines):
    commands = [line for line in lines if line.startswith("- Command:")]
    if not commands:
        raise ValueError(
            "Include an Evidence line like - Command: `git diff --check` -> pass"
        )
    for line in commands:
        match = COMMAND.fullmatch(line)
        if not match or EMPTY.fullmatch(match[1].strip()):
            raise ValueError("Give each validation command and its outcome")
        if match[2] != "pass" and EMPTY.fullmatch((match[3] or "").strip()):
            raise ValueError(
                "Explain each failed, blocked or unrun check in parentheses"
            )


def required_sections(template):
    required = sections(template)
    if "Evidence" not in required:
        raise ValueError("Template requires an Evidence heading")
    return required


def validate(body, template):
    actual = sections(body)
    required = required_sections(template)
    for name, source in required.items():
        check_section(name, actual.get(name, []), source)
    if list(actual) != list(required):
        raise ValueError("Follow the template section order")
    evidence(actual["Evidence"])


def candidate(stage):
    if stage != "push":
        return git("write-tree")
    ref = os.environ.get("PRE_COMMIT_TO_REF")
    if not ref:
        raise ValueError("Push requires the outgoing Git ref from prek")
    head = git("rev-parse", "--verify", "HEAD")
    if git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}") != head:
        raise ValueError("Review the branch being pushed from its own checkout")
    return git("rev-parse", "HEAD^{tree}")


def record(digest):
    with tempfile.NamedTemporaryFile(
        dir=STAMP.parent, mode="w", delete=False
    ) as output:
        output.write(digest + "\n")
    os.replace(output.name, STAMP)


def read_description():
    if BODY.parent.is_symlink() or not BODY.parent.is_dir():
        raise ValueError("Create .tmp as a real directory in this worktree")
    if git("ls-files", "--", str(BODY), str(STAMP)):
        raise ValueError("Keep the description and its review digest untracked")
    return local_text(BODY)


def review_digest(branch, tree, body):
    """Bind the reviewed text to this branch and the exact staged snapshot."""
    return hashlib.sha256(f"{branch}\0{tree}\0{body}".encode()).hexdigest()


def check(stage):
    branch = git("symbolic-ref", "--short", "HEAD")
    tree = candidate(stage)
    body = read_description()
    validate(body, git("show", f"{tree}:{TEMPLATE}", strip=False))
    digest = review_digest(branch, tree, body)
    if stage == "review":
        record(digest)
    elif local_text(STAMP).strip() != digest:
        raise ValueError("The branch, tree or description changed after review")
    print(f"PR description checked for {branch} tree {tree}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("review", "commit", "push"))
    try:
        check(parser.parse_args().stage)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"PR description blocked: {error}", file=sys.stderr)
        print(
            f"Complete {BODY}, review the diff, then run python3 scripts/check-pr-description.py review",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
