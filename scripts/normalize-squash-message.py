"""Prepare or check the attribution on a Codex-assisted squash message."""

import argparse
import re
import sys

CODEX_TRAILER = "Co-authored-by: Codex <noreply@openai.com>"
CODEX_LINE = re.compile(
    r"co-authored-by[ \t]*:[ \t]*codex[ \t]+<noreply@openai\.com>[ \t]*",
    re.IGNORECASE | re.ASCII,
)
TRAILER_LINE = re.compile(r"(?:[A-Za-z0-9-]+|BREAKING CHANGE)[ \t]*:")


def ends_with_trailers(message: str) -> bool:
    """Recognize the final trailer paragraph, including continuation lines."""
    footer = re.split(r"\n[ \t]*\n", message)[-1].split("\n")
    if not TRAILER_LINE.match(footer[0]):
        return False
    return all(TRAILER_LINE.match(line) or line.startswith((" ", "\t")) for line in footer)


def normalize(message: str) -> str:
    """Preserve other content and put the sole canonical Codex line last."""
    retained = [line for line in message.split("\n") if not CODEX_LINE.fullmatch(line)]
    body = "\n".join(retained).rstrip()
    if not body:
        return CODEX_TRAILER + "\n"
    separator = "\n" if ends_with_trailers(body) else "\n\n"
    return body + separator + CODEX_TRAILER + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the message without rewriting it")
    args = parser.parse_args()
    message = sys.stdin.read()
    normalized = normalize(message)
    if not args.check:
        sys.stdout.write(normalized)
        return 0
    if message.rstrip("\n") == normalized.rstrip("\n"):
        return 0
    print("Expected exactly one canonical Codex trailer as the final trailer.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
