"""Prepare or check the attribution on a Codex-assisted squash message."""

import argparse
import re
import subprocess
import sys

CODEX_TRAILER = "Co-authored-by: Codex <noreply@openai.com>"
CODEX_LINE = re.compile(
    r"co-authored-by[ \t]*:[ \t]*codex[ \t]+<noreply@openai\.com>[ \t]*",
    re.IGNORECASE | re.ASCII,
)


def ends_with_trailers(message: str) -> bool:
    """Let Git identify the footer, including mixed trailer paragraphs."""
    result = subprocess.run(
        ["git", "interpret-trailers", "--parse", "--no-divider"],
        input=f"Squash commit\n\n{message}\n",
        text=True,
        capture_output=True,
        check=True,
        timeout=5,
    )
    return bool(result.stdout)


def normalize(message: str) -> str:
    """Preserve other content and put the sole canonical Codex line last."""
    retained = [line for line in message.split("\n") if not CODEX_LINE.fullmatch(line)]
    body = "\n".join(retained).rstrip()
    if not body:
        return CODEX_TRAILER + "\n"
    separator = "\n" if ends_with_trailers(body) else "\n\n"
    return body + separator + CODEX_TRAILER + "\n"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="verify the message without rewriting it"
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    message = sys.stdin.read()
    try:
        normalized = normalize(message)
    except (OSError, subprocess.SubprocessError):
        print("Git could not identify the commit message trailers.", file=sys.stderr)
        return 1
    if not args.check:
        sys.stdout.write(normalized)
        return 0
    return check_message(message, normalized)


def check_message(message: str, normalized: str) -> int:
    if message.rstrip("\n") == normalized.rstrip("\n"):
        return 0
    print(
        "Expected exactly one canonical Codex trailer as the final trailer.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
