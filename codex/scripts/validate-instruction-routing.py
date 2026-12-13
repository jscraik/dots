"""Validate codestyle-routing enforcement across active docs and hooks."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt


def _fixture_scope():
    import importlib.util
    from pathlib import Path

    directory = Path(__file__).resolve().parent
    if directory.name == "hook-governance":
        directory = directory.parent
    spec = importlib.util.spec_from_file_location(
        "dots_helper_scope", directory / "helper_fixture_scope.py"
    )
    scope = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scope)
    return scope


def _fixture_args(arguments):
    return _fixture_scope().admit_file(__file__, arguments)


def _fixture_resource(value):
    return _fixture_scope().resource(value)


def _fixture_text(text):
    from pathlib import Path

    directory = Path(__file__).resolve().parent
    if directory.name == "hook-governance":
        directory = directory.parent
    policy = directory.parent
    return (
        text.replace("@POLICY_SOURCE@", str(policy))
        .replace("@REPO@", str(policy.parent))
        .replace("@HOME@", str(Path.home()))
    )


def _fixture_open(*args, **kwargs):
    return _fixture_scope().fixture_open(*args, **kwargs)


SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_ROOT = _fixture_scope().SCOPE.policy_source_root(SCRIPT_DIR.parent)


@dataclass(frozen=True)
class ContainsCheck:
    path: str
    needles: tuple[str, ...]


DOC_CHECKS = (
    ContainsCheck("AGENTS.md", ("instructions/CODESTYLE.md",)),
    ContainsCheck("instructions/README.md", ("[CODESTYLE.md](./CODESTYLE.md)",)),
    ContainsCheck(
        "instructions/README.md",
        ("active repository's", "Discover skills", "checkout-relative"),
    ),
    ContainsCheck(
        "../AGENTS.md",
        (
            "codex/instructions/README.md#start-here",
            "$config-drift-guard",
            "$validation-contract-check",
            "$mcp-startup-triage",
            "$ci-check-name-parity",
            "codex/scripts/verify-work.sh --fast",
            ".harness/memory/LEARNINGS.md",
            "codex/FORJAMIE.md",
        ),
    ),
    ContainsCheck(
        "instructions/agents/01-instruction-map.md",
        ("[../CODESTYLE.md](../CODESTYLE.md)",),
    ),
)
HOOK_CHECKS = (
    ContainsCheck(
        "hooks/hook-runtime-lib.sh",
        ("skip codestyle", "instructions/CODESTYLE.md first"),
    ),
    ContainsCheck(
        "hooks/session-start.sh", ("CODESTYLE.md before deeper instruction modules",)
    ),
    ContainsCheck(
        "scripts/validate-codex-hooks.sh",
        ("user_codestyle_block_output", "instructions/CODESTYLE.md"),
    ),
)


def check_contains(root: Path, check: ContainsCheck) -> list[str]:
    """Report missing required text from a fixture-admitted file."""
    target = root / check.path
    if not target.is_file():
        return [f"missing file: {check.path}"]
    text = _fixture_resource(target).read_text(encoding="utf-8")
    return [f"{check.path}: missing required text: {needle!r}" for needle in check.needles if needle not in text]


def resolve_instruction_root(root: Path) -> Path:
    """Prefer the Codex subtree when the validator receives the repository root."""
    codex_root = root / "codex"
    if (codex_root / "AGENTS.md").is_file() and (codex_root / "hooks").is_dir():
        return codex_root
    return root


def active_link_destinations(text: str) -> list[str]:
    """Return active CommonMark link destinations, excluding code and comments."""
    return [
        str(child.attrGet("href"))
        for token in MarkdownIt("commonmark").parse(text)
        if token.type == "inline"
        for child in token.children or []
        if child.type == "link_open" and child.attrGet("href") is not None
    ]


def has_active_delivery_link(text: str) -> bool:
    """Recognize parsed CommonMark links, not comment or code contents."""
    destinations = {
        "instructions/agents/16-git-and-release.md",
        "./instructions/agents/16-git-and-release.md",
    }
    return bool(destinations.intersection(active_link_destinations(text)))


def has_active_governance_link(text: str) -> bool:
    """Accept equivalent checkout-relative links to the governance reference."""
    destinations = {
        "instructions/agents/07b-agent-governance.md",
        "./instructions/agents/07b-agent-governance.md",
    }
    return bool(destinations.intersection(active_link_destinations(text)))


def checkout_file(path: Path, repository: Path) -> bool:
    try:
        return path.resolve().is_relative_to(repository) and path.is_file()
    except (OSError, RuntimeError):
        return False


def check_governance_references(root: Path, repository: Path) -> list[str]:
    failures: list[str] = []
    delivery = root / "instructions/agents/16-git-and-release.md"
    valid_delivery = checkout_file(delivery, repository)
    if not valid_delivery:
        failures.append("missing or foreign Git delivery reference")
    agents_text = _fixture_resource(root / "AGENTS.md").read_text(encoding="utf-8")
    if not has_active_delivery_link(agents_text):
        failures.append("missing Git delivery link in AGENTS.md")
    governance = root / "instructions/agents/07b-agent-governance.md"
    if not checkout_file(governance, repository):
        failures.append("missing or foreign agent governance reference")
    if not has_active_governance_link(agents_text):
        failures.append("missing agent governance link in AGENTS.md")
    return failures + (check_review_reply_reference(delivery, repository) if valid_delivery else [])


def check_review_reply_reference(delivery: Path, repository: Path) -> list[str]:
    failures: list[str] = []
    name = "16a-review-reply-parsing.md"
    if not checkout_file(delivery.parent / name, repository):
        failures.append("missing or foreign review-reply parsing reference")
    try:
        delivery_text = _fixture_resource(delivery).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        failures.append("unreadable Git delivery reference")
    else:
        if not {name, "./" + name}.intersection(active_link_destinations(delivery_text)):
            failures.append("missing review-reply parsing link in Git governance")
    return failures


def check_pointer(link: str, canonical: Path, repository: Path) -> str | None:
    parsed = urlsplit(link)
    if parsed.scheme or parsed.netloc or not parsed.path:
        return None
    try:
        target = (canonical.parent / unquote(parsed.path)).resolve()
    except (OSError, RuntimeError, ValueError):
        return f"invalid instruction pointer target: {link}"
    if not target.is_relative_to(repository):
        return f"instruction pointer escapes owning checkout: {link}"
    if not target.is_file():
        return f"missing instruction pointer target: {link}"
    return None


def check_front_door_links(canonical: Path, repository: Path) -> list[str]:
    content = _fixture_resource(canonical).read_text(encoding="utf-8")
    return [failure for link in active_link_destinations(content)
            if (failure := check_pointer(link, canonical, repository)) is not None]


def check_checkout_routes(repository: Path) -> list[str]:
    failures: list[str] = []
    for relative in (".codex/skills/README.md", "codex/instructions/CODESTYLE.md"):
        target = (repository / relative).resolve()
        if not target.is_relative_to(repository) or not target.is_file():
            failures.append(f"missing or foreign checkout route: {relative}")
    return failures


def check_context_pointers(root: Path) -> list[str]:
    """Resolve active links from the front door's canonical checkout location."""
    front = root / "instructions/README.md"
    if not front.is_file():
        return ["missing instruction front door"]
    canonical = front.resolve()
    repository = root.resolve().parent
    if not canonical.is_relative_to(repository):
        return ["instruction front door escapes owning checkout"]
    failures = check_governance_references(root, repository)
    failures.extend(check_front_door_links(canonical, repository))
    failures.extend(check_checkout_routes(repository))
    return failures


def parse_root() -> Path:
    parser = argparse.ArgumentParser(
        description="Validate codestyle instruction-routing enforcement"
    )
    parser.add_argument(
        "--root",
        default=str(DEFAULT_ROOT),
        help="Repository root path (defaults to configs repo root)",
    )
    args = _fixture_args(parser.parse_args())
    return Path(args.root).expanduser().resolve()


def has_checkout_contract(root: Path) -> bool:
    return (root.parent / "harness.contract.json").is_file()


def input_escape(root: Path) -> str | None:
    if has_checkout_contract(root):
        if not (root / "instructions/README.md").resolve().is_relative_to(root.parent):
            return "instruction front door escapes owning checkout"
    if has_checkout_contract(root):
        for check in (*DOC_CHECKS, *HOOK_CHECKS):
            if not (root / check.path).resolve().is_relative_to(root.parent):
                return f"routing input escapes owning checkout: {check.path}"
    return None


def routing_failures(instruction_root: Path) -> list[str]:
    failures: list[str] = []
    for check in DOC_CHECKS:
        if check.path == "../AGENTS.md" and (
            instruction_root.name != "codex" or not has_checkout_contract(instruction_root)
        ):
            continue
        failures.extend(check_contains(instruction_root, check))
    for check in HOOK_CHECKS:
        failures.extend(check_contains(instruction_root, check))
    if has_checkout_contract(instruction_root):
        failures.extend(check_context_pointers(instruction_root))
    failures.extend(check_global_guidance(instruction_root))
    return failures


LOCAL_GUIDANCE = (
    "$config-drift-guard", "$validation-contract-check",
    "scripts/validate-codex-config.py", "codex/FORJAMIE.md",
    ".harness/memory/LEARNINGS.md", "## Discovery order",
)


def check_global_guidance(instruction_root: Path) -> list[str]:
    global_guidance = (
        _fixture_resource(instruction_root / "AGENTS.md").read_text(encoding="utf-8")
        if (instruction_root / "AGENTS.md").is_file()
        else ""
    )
    return [f"AGENTS.md: Configs-only guidance belongs in repository scope: {text}"
            for text in LOCAL_GUIDANCE if text in global_guidance]


def print_result(failures: list[str]) -> int:
    if failures:
        print("[validate-instruction-routing] validation failed:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("[validate-instruction-routing] OK: codestyle routing enforcement is present")
    return 0


def main() -> int:
    root = parse_root()
    if not root.is_dir():
        print(f"[validate-instruction-routing] root not found: {root}")
        return 1
    instruction_root = resolve_instruction_root(root)
    escape = input_escape(instruction_root)
    if escape:
        print(f"[validate-instruction-routing] {escape}")
        return 1
    return print_result(routing_failures(instruction_root))


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
