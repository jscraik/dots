"""Read the structural Markdown fields needed by the PR body-only gate."""

from collections import Counter
from collections.abc import Iterator
import re


Field = tuple[str, str, str]
FieldKey = tuple[str, str]
CONDITIONAL_FIELDS_MARKER = "Complete the following fields only when their admission conditions apply."


def _comment_state(stripped: str, opened: bool) -> tuple[bool, bool]:
    start = stripped.find("<!--")
    if start >= 0:
        return True, "-->" not in stripped[start + 4:]
    if opened:
        return True, "-->" not in stripped
    return False, False


def _fence_state(stripped: str, marker: str | None) -> tuple[bool, str | None]:
    if marker is not None:
        return True, None if stripped.startswith(marker) else marker
    if stripped.startswith(("```", "~~~")):
        return True, stripped[:3]
    return False, None


def _markdown_lines(lines: list[str], *, hide_comments: bool = True) -> Iterator[str]:
    comment_open = False
    fence: str | None = None
    for line in lines:
        stripped = line.strip()
        if hide_comments:
            hidden, comment_open = _comment_state(stripped, comment_open)
            if hidden:
                continue
        hidden, fence = _fence_state(stripped, fence)
        if not hidden:
            yield line


def _heading(line: str) -> str | None:
    if line.startswith("## "):
        return line[3:].strip() or None
    return None


def _field_key(label: str) -> str:
    normalized = label.strip()
    if normalized.startswith("[") and "]" in normalized:
        return normalized.split("]", 1)[1].strip()
    return normalized


def _field(line: str) -> tuple[str, str] | None:
    if not line.startswith("- ") or ":" not in line:
        return None
    label, _, value = line[2:].partition(":")
    key = _field_key(label)
    return (key, value.strip()) if key else None


def section_names(lines: list[str]) -> list[str]:
    headings = (_heading(line.strip()) for line in _markdown_lines(lines))
    return list(dict.fromkeys(heading for heading in headings if heading))


def _fields(lines: list[str]) -> Iterator[Field]:
    section = None
    for line in _markdown_lines(lines):
        stripped = line.strip()
        heading = _heading(stripped)
        if heading is not None:
            section = heading
            continue
        field = _field(stripped)
        if section is not None and field is not None:
            yield section, *field


def _section_lines(lines: list[str]) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    section = None
    for line in _markdown_lines(lines):
        heading = _heading(line.strip())
        if heading is not None:
            section = heading
            sections.setdefault(section, [])
        elif section is not None:
            sections[section].append(line)
    return sections


def _conditional_fields(lines: list[str]) -> set[FieldKey]:
    # The marker itself can live in a comment. It applies only to its section.
    section, conditional = None, False
    fields: set[FieldKey] = set()
    for line in _markdown_lines(lines, hide_comments=False):
        stripped = line.strip()
        if (heading := _heading(stripped)) is not None:
            section, conditional = heading, False
        elif CONDITIONAL_FIELDS_MARKER in stripped:
            conditional = True
        elif conditional and section is not None and (field := _field(stripped)) is not None:
            fields.add((section, field[0]))
    return fields


def field_names(lines: list[str]) -> list[str]:
    return list(dict.fromkeys(label for _section, label, _value in _fields(lines)))


def _supplied_values(lines: list[str]) -> dict[FieldKey, list[str]]:
    supplied: dict[FieldKey, list[str]] = {}
    for section, label, value in _fields(lines):
        supplied.setdefault((section, label), []).append(value)
    return supplied


def _is_template_placeholder(value: str, template_value: str) -> bool:
    template = " ".join(template_value.split())
    return bool(template) and " ".join(value.split()) == template


def _field_is_missing(field: Field, supplied: str, conditional: set[FieldKey]) -> bool:
    section, label, template_value = field
    if not supplied:
        return (section, label) not in conditional
    return section.casefold() != "checklist" and _is_template_placeholder(supplied, template_value)


def _next_field_value(
    key: FieldKey, supplied: dict[FieldKey, list[str]], occurrences: Counter[FieldKey],
) -> str:
    occurrence = occurrences[key]
    occurrences[key] += 1
    values = supplied.get(key, [])
    return values[occurrence] if occurrence < len(values) else ""


def missing_fields(template: list[str], body: list[str]) -> list[str]:
    fields = list(_fields(template))
    supplied = _supplied_values(body)
    label_counts = Counter(label for _section, label, _value in fields)
    conditional = _conditional_fields(template)
    occurrences: Counter[FieldKey] = Counter()
    missing = []
    for field in fields:
        section, label, _ = field
        value = _next_field_value((section, label), supplied, occurrences)
        if _field_is_missing(field, value, conditional):
            missing.append(label if label_counts[label] == 1 else f"{section}: {label}")
    return missing


COMMAND_EVIDENCE_PATTERN = re.compile(
    "^-\\s*Command:\\s*(?P<command>`[^\\n`]+`|(?=\\S).*?\\S)\\s*->\\s*(?P<status>`?(?:pass|fail|not run|n\\.a\\.|n/a|blocked)`?)(?P<reason>.*)$",
    re.IGNORECASE,
)
COMMAND_PLACEHOLDER_PATTERN = re.compile("^(?:<[^>\\n]+>|\\.\\.\\.)$")



def _parentheses_are_balanced(text: str) -> bool:
    depth = 0
    for character in text:
        if character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _balanced_reason(value: str, *, required: bool) -> bool:
    reason = value.strip()
    if not reason:
        return not required
    if reason.endswith(".") and reason[:-1].rstrip().endswith(")"):
        reason = reason[:-1].rstrip()
    if not (reason.startswith("(") and reason.endswith(")")):
        return False
    return (not required or bool(reason[1:-1].strip())) and _parentheses_are_balanced(reason)


def _valid_command_evidence(line: str) -> bool:
    match = COMMAND_EVIDENCE_PATTERN.fullmatch(line)
    if match is None:
        return False
    command = match.group("command").strip()
    if command.startswith("`") and command.endswith("`"):
        command = command[1:-1].strip()
    if not command or COMMAND_PLACEHOLDER_PATTERN.fullmatch(command):
        return False
    status = match.group("status").strip("`").lower()
    return _balanced_reason(match.group("reason"), required=status in {"blocked", "not run", "n.a.", "n/a"})


def evidence_section(sections: list[str]) -> str | None:
    conventional = next((name for name in ("Testing", "Validation") if name in sections), None)
    if conventional is not None:
        return conventional
    if {"Evidence", "Impact and risk", "Readiness"} <= set(sections):
        return "Evidence"
    return None


def _normalize_evidence_bullet(line: str) -> str:
    return re.sub(r"^-\s+\*\*Validation:\*\*\s*(?:-\s*)?(?=Command:)", "- ", line, flags=re.IGNORECASE)


def command_errors(lines: list[str], section: str) -> list[str]:
    candidates = [line.strip() for line in _section_lines(lines).get(section, [])]
    if section == "Evidence":
        candidates = [_normalize_evidence_bullet(line) for line in candidates]
    commands = [line for line in candidates if line.lower().startswith("- command:")]
    if not commands:
        return [f"{section} section must include at least one Command evidence line."]
    return [f"Command evidence has invalid format at {section.lower()} line {position}."
            for position, command in enumerate(commands, start=1) if not _valid_command_evidence(command)]
