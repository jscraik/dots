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


ROOT = Path(__file__).resolve().parents[1]
BODY = ROOT / ".tmp/pr-description.md"
STAMP = BODY.with_suffix(".sha256")
TEMPLATE = ROOT / "codex/instructions/PULL_REQUEST_TEMPLATE.md"
COMMAND = re.compile(
    r"^- Command: `([^`]+)` -> (pass|fail|blocked|not run)(?: \((.+)\))?$"
)
EMPTY = re.compile(
    r"(?i)^(?:[-* .…_]*|todo|tbd|n\.?a\.?|pending|<[^>]+>|\[[ x]?\])[\s.]*$"
)


def git(*args):
    return subprocess.check_output(
        ["git", *args], cwd=ROOT, text=True, timeout=20
    ).strip()


def local_text(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 65536:
        raise ValueError(f"Expected a regular local file at {path}")
    return path.read_text(encoding="utf-8")


def visible(text):
    fence = ""
    for line in re.sub(r"<!--.*?(?:-->|\Z)", "", text, flags=re.S).splitlines():
        marker = line.strip()[:3]
        if marker in {"```", "~~~"}:
            if not fence or marker == fence:
                fence = "" if fence else marker
        elif not fence and line.strip():
            yield line.strip()


def sections(text):
    result = {}
    lines = []
    for line in visible(text):
        if line.startswith("## "):
            name = line[3:].strip()
            if name in result:
                raise ValueError(f"Duplicate heading {name}")
            lines = result[name] = []
        else:
            lines.append(line)
    return result


def fields(lines):
    result = {}
    for line in lines:
        match = re.match(r"^- \*\*(.+?):\*\*\s*(.*)$", line)
        if match:
            name, value = match.groups()
            if name in result:
                raise ValueError(f"Duplicate field {name}")
            result[name] = value
    return result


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


def validate(body):
    actual = sections(body)
    for name, source in sections(TEMPLATE.read_text(encoding="utf-8")).items():
        lines = actual.get(name, [])
        if not lines or EMPTY.fullmatch(" ".join(lines)):
            raise ValueError(f"Complete the {name} section")
        supplied = fields(lines)
        for label in fields(source):
            if EMPTY.fullmatch(supplied.get(label, "").strip()):
                raise ValueError(f"Complete {name} / {label}")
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
    body = local_text(BODY)
    validate(body)
    return body


def review_digest(branch, tree, body):
    """Bind the reviewed text to this branch and the exact staged snapshot."""
    return hashlib.sha256(f"{branch}\0{tree}\0{body}".encode()).hexdigest()


def check(stage):
    body = read_description()
    branch = git("symbolic-ref", "--short", "HEAD")
    tree = candidate(stage)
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
