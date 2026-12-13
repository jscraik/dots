"""Runtime configuration repair toml."""
from __future__ import annotations

import copy
import json
import re
import tomllib

# Each invocation uses its own checked runtime and policy bindings.
api = None


def _toml_value(value: object) -> str:
    return json.dumps(value)

def _table_pattern(table_name: str) -> re.Pattern[str]:
    escaped = re.escape(table_name)
    return re.compile(f'(?ms)^\\[{escaped}\\][ \\t]*(?:#[^\\n]*)?(?:\\n|\\Z)(?P<body>.*?)(?=^\\[[^\\n]+\\][ \\t]*(?:#[^\\n]*)?(?:\\n|\\Z)|\\Z)')

def _loads_toml(text: str) -> tuple[dict[str, object] | None, str | None]:
    try:
        return (tomllib.loads(text), None)
    except tomllib.TOMLDecodeError as exc:
        return (None, str(exc))

def _ensure_managed_assignment(text: str, key: str, value: object, *, table: str | None=None) -> tuple[str, bool, str | None]:
    """Prove the full parsed result because instruction strings can contain apparent TOML headers."""
    config, error = _loads_toml(text)
    label = f'{table}.{key}' if table else key
    if not isinstance(value, str) and (not (table is None and isinstance(value, list) and all(isinstance(item, str) for item in value))):
        return (text, False, f'{label} requires a string or root string list')
    if config is None:
        return (text, False, f'{label} cannot parse config: {error}')
    expected = copy.deepcopy(config)
    owner = _assignment_owner(expected, table)
    if owner is None:
        return (text, False, f'{table} must be a table')
    return _apply_assignment(text, table, key, value, owner, expected)


def _assignment_owner(config: dict, table: str | None) -> dict | None:
    owner = config
    for part in table.split('.') if table else ():
        owner = owner.setdefault(part, {})
        if not isinstance(owner, dict):
            return None
    return owner


def _apply_assignment(text, table, key, value, owner, expected) -> tuple[str, bool, str | None]:
    label = f'{table}.{key}' if table else key
    if owner.get(key) == value:
        return (text, False, None)
    missing = key not in owner
    old = owner.get(key)
    if not missing and not _compatible_assignment(old, value):
        return (text, False, f'{label} must retain its managed value type')
    owner[key] = value
    if missing:
        return _insert_assignment(text, table, key, value, expected)
    return _replace_assignment(text, label, key, old, value, expected)


def _compatible_assignment(old: object, value: object) -> bool:
    return type(old) is type(value) and (not isinstance(old, list) or all(isinstance(item, str) for item in old))


def _insert_assignment(text, table, key, value, expected) -> tuple[str, bool, str | None]:
    if table is None:
        candidate = f'{key} = {_toml_value(value)}\n' + text
    else:
        candidate, _, _ = _ensure_table_string(text, table, key, value)
    parsed, _ = _loads_toml(candidate)
    if api._same_toml_values(parsed, expected):
        return (candidate, True, None)
    label = f'{table}.{key}' if table else key
    return (text, False, f'{label} cannot be inserted without changing other fields')


def _replace_assignment(text, label, key, old, value, expected) -> tuple[str, bool, str | None]:
    lines = text.splitlines(keepends=True)
    assignment = re.compile(rf"""^[ \t]*(?:{re.escape(key)}|"{re.escape(key)}"|'{re.escape(key)}')[ \t]*=""")
    for start, line in enumerate(lines):
        if not assignment.match(line):
            continue
        candidate = _assignment_candidate(lines, start, key, old, value)
        if candidate is not None and api._same_toml_values(_loads_toml(candidate)[0], expected):
            return (candidate, True, None)
    return (text, False, f'{label} cannot be replaced without changing other fields')


def _assignment_candidate(lines: list[str], start: int, key: str, old: object, value: object) -> str | None:
    for end in range(start + 1, len(lines) + 1):
        existing = ''.join(lines[start:end])
        parsed, _ = _loads_toml(existing)
        if parsed is None:
            continue
        if not api._same_toml_values(parsed, {key: old}):
            return None
        replacement = _render_assignment(existing, 'assignment', key, old, value)
        return ''.join(lines[:start]) + replacement + ''.join(lines[end:])
    return None


def _render_assignment(existing: str, table: str, key: str, old: object, value: object) -> str:
    comment = _trailing_toml_comment(existing, table, key, old)
    indent = existing[:len(existing) - len(existing.lstrip())]
    tail = ' ' + comment if comment is not None else ''
    newline = '\n' if existing.endswith('\n') else ''
    return f'{indent}{key} = {_toml_value(value)}{tail}{newline}'

def _ensure_root_string(text: str, key: str, value: str) -> tuple[str, bool]:
    """Set one root TOML string without reserializing unrelated runtime state."""
    lines = text.splitlines(keepends=True)
    root_end = next((i for i, line in enumerate(lines) if line.lstrip().startswith('[')), len(lines))
    for index, line in enumerate(lines[:root_end]):
        raw_key, equals, raw_value = line.partition('=')
        if equals and raw_key.strip() == key:
            lines[index] = _root_line(line, raw_value, key, value)
            return (''.join(lines), lines[index] != line)
    lines.insert(root_end, f'{key} = {_toml_value(value)}\n')
    return (''.join(lines), True)


def _root_line(line: str, raw_value: str, key: str, value: str) -> str:
    _, marker, tail = raw_value.partition('#')
    comment = f' #{tail}' if marker else ''
    newline = '\n' if line.endswith('\n') else ''
    indent = line[:len(line) - len(line.lstrip())]
    return f'{indent}{key} = {_toml_value(value)}{comment}{newline}'


def _ensure_table_scalar(text: str, table_name: str, key: str, value: object) -> tuple[str, bool, str | None]:
    """Set one scalar in an existing TOML table without reserializing it."""
    table_match = _table_pattern(table_name).search(text)
    if table_match is None:
        separator = '' if not text or text.endswith('\n\n') else '\n'
        return (f'{text}{separator}[{table_name}]\n{key} = {_toml_value(value)}\n', True, None)
    body = table_match.group('body')
    new_body = _scalar_body(body, key, value)
    return _replace_table_body(text, table_match, new_body)


def _replace_table_body(text: str, table_match: re.Match[str], new_body: str) -> tuple[str, bool, None]:
    if table_match.group('body') == new_body:
        return (text, False, None)
    return (text[:table_match.start('body')] + new_body + text[table_match.end('body'):], True, None)


def _scalar_body(body: str, key: str, value: object) -> str:
    key_pattern = re.compile(f'(?m)^(?P<indent>[ \\t]*){re.escape(key)}[ \\t]*=[ \\t]*(?P<value>[^#\\n]+?)[ \\t]*(?P<tail>#.*)?$')
    key_match = key_pattern.search(body)
    rendered = f'{key} = {_toml_value(value)}'
    if key_match is not None:
        replacement = f"{key_match.group('indent')}{rendered}"
        if key_match.group('tail'):
            replacement = f"{replacement} {key_match.group('tail')}"
        return key_pattern.sub(replacement, body, count=1)
    return f'{rendered}\n{body}'

def _trailing_toml_comment(assignment: str, table_name: str, key: str, parsed_value: object) -> str | None:
    """Return a trailing comment only when it is outside the parsed TOML value."""
    without_newline = assignment.removesuffix('\n')
    for candidate in re.finditer('#', without_newline):
        uncommented = without_newline[:candidate.start()].rstrip()
        try:
            parsed = tomllib.loads(f'[{table_name}]\n{uncommented}\n')
        except tomllib.TOMLDecodeError:
            continue
        if parsed[table_name].get(key) == parsed_value:
            return without_newline[candidate.start():]
    return None

def _ensure_table_string(text: str, table_name: str, key: str, value: str) -> tuple[str, bool, str | None]:
    """Set one string in an existing TOML table without reserializing it."""
    table_match = _table_pattern(table_name).search(text)
    rendered = f'{key} = {_toml_value(value)}\n'
    if table_match is None:
        separator = '' if not text or text.endswith('\n\n') else '\n'
        return (f'{text}{separator}[{table_name}]\n{rendered}', True, None)
    body = table_match.group('body')
    match, error = _string_assignment(body, key)
    if match is None:
        return _replace_table_body(text, table_match, rendered + body)
    return _replace_table_string(text, table_name, table_match, match, key, value, error)


def _string_assignment(body: str, key: str):
    multiline_pattern = re.compile(f"""(?ms)^(?P<indent>[ \\t]*){re.escape(key)}[ \\t]*=[ \\t]*(?P<quote>'''|\\"\\"\\").*?(?P=quote)[ \\t]*(?:#[^\\n]*)?(?:\\n|\\Z)""")
    multiline_match = multiline_pattern.search(body)
    if multiline_match is not None:
        return multiline_match, 'invalid TOML'
    assignment_pattern = re.compile(f'(?m)^(?P<indent>[ \\t]*){re.escape(key)}[ \\t]*=.*(?:\\n|\\Z)')
    return assignment_pattern.search(body), 'unsupported layout'


def _replace_table_string(text, table_name, table_match, match, key, value, error) -> tuple[str, bool, str | None]:
    existing = match.group(0)
    try:
        parsed = tomllib.loads(f'[{table_name}]\n{existing}')
    except tomllib.TOMLDecodeError:
        return (text, False, f'{table_name}.{key} has {error}')
    old = parsed[table_name].get(key)
    if not isinstance(old, str):
        return (text, False, f'{table_name}.{key} must be a string')
    if old == value:
        return (text, False, None)
    replacement = _render_assignment(existing, table_name, key, old, value)
    body = table_match.group('body')
    return _replace_table_body(text, table_match, body[:match.start()] + replacement + body[match.end():])


def _remove_complete_table(text: str, table_name: str) -> tuple[str, bool]:
    """Remove one exact TOML table while leaving all neighboring tables intact."""
    table_match = _table_pattern(table_name).search(text)
    if table_match is None:
        return (text, False)
    return (text[:table_match.start()] + text[table_match.end():], True)

def _remove_retired_context_management(text: str) -> tuple[str, bool, str | None]:
    """Remove the retired opt-in only when every unrelated parsed value survives."""
    parsed, error = _loads_toml(text)
    if parsed is None:
        return (text, False, f'toml_parse_error:{error}')
    features = parsed.get('features')
    if not isinstance(features, dict) or 'context_management' not in features:
        return (text, False, None)
    expected = copy.deepcopy(parsed)
    expected_features = expected['features']
    assert isinstance(expected_features, dict)
    del expected_features['context_management']
    return _checked_context_removal(text, expected)


def _checked_context_removal(text, expected) -> tuple[str, bool, str | None]:
    candidates = [_remove_complete_table(text, 'features.context_management')[0], api._remove_table_key(text, 'features', 'context_management')[0]]
    for candidate in candidates:
        candidate_parsed, _ = _loads_toml(candidate)
        if api._same_toml_values(candidate_parsed, expected):
            return (candidate, True, None)
    return (text, False, 'features.context_management cannot be removed without changing other fields')

def _ensure_auto_review_policy(text: str, expected_policy: str | None) -> tuple[str, bool, str | None]:
    """Prepare a selective policy edit before the CLI's full canonical sync."""
    if expected_policy is None:
        return _remove_review_policy(text)
    if "'''" in expected_policy:
        return (text, False, 'canonical auto_review.policy cannot be rendered safely')
    table_match = _table_pattern('auto_review').search(text)
    rendered = f"policy = '''{expected_policy}'''\n"
    if table_match is None:
        separator = '' if not text or text.endswith('\n\n') else '\n'
        return (f'{text}{separator}[auto_review]\n{rendered}', True, None)
    return _update_review_policy(text, table_match, expected_policy, rendered)


def _remove_review_policy(text: str) -> tuple[str, bool, str | None]:
    parsed, parse_error = _loads_toml(text)
    if parsed is None:
        return (text, False, f'toml_parse_error:{parse_error}')
    auto_review = parsed.get('auto_review')
    if 'auto_review' in parsed and (not isinstance(auto_review, dict)):
        return (text, False, 'auto_review must be a table')
    if not isinstance(auto_review, dict) or 'policy' not in auto_review:
        return (text, False, None)
    table_match = _table_pattern('auto_review').search(text)
    if table_match is None:
        return (text, False, 'auto_review.policy has unsupported layout')
    return _checked_review_removal(text, table_match, parsed)


def _checked_review_removal(text, table_match, expected) -> tuple[str, bool, str | None]:
    body = table_match.group('body')
    pattern = re.compile('(?ms)^[ \\t]*policy[ \\t]*=[ \\t]*(?:(?P<quote>\'\'\'|\\"\\"\\").*?(?P=quote)|[^\\n]*)[ \\t]*(?:#.*)?(?:\\n|\\Z)')
    new_body, count = pattern.subn('', body, count=1)
    candidate = text[:table_match.start('body')] + new_body + text[table_match.end('body'):]
    del expected['auto_review']['policy']
    try:
        actual = tomllib.loads(candidate)
    except tomllib.TOMLDecodeError:
        return (text, False, 'auto_review.policy has unsupported layout')
    if count != 1 or actual != expected:
        return (text, False, 'auto_review.policy removal changed unrelated settings')
    return (candidate, True, None)


def _update_review_policy(text, table_match, expected_policy, rendered) -> tuple[str, bool, str | None]:
    body = table_match.group('body')
    policy_pattern = re.compile('(?ms)^[ \\t]*policy[ \\t]*=[ \\t]*(?P<quote>\'\'\'|\\"\\"\\").*?(?P=quote)[ \\t]*(?:#.*)?(?:\\n|\\Z)')
    policy_match = policy_pattern.search(body)
    if policy_match is None:
        if re.search('(?m)^[ \\t]*policy[ \\t]*=', body):
            return (text, False, 'auto_review.policy has unsupported layout')
        return _replace_table_body(text, table_match, rendered + body)
    return _replace_review_policy(text, table_match, policy_match, expected_policy, rendered)


def _replace_review_policy(text, table_match, policy_match, expected_policy, rendered) -> tuple[str, bool, str | None]:
    existing = policy_match.group(0)
    try:
        parsed_existing = tomllib.loads(f'[auto_review]\n{existing}')
    except tomllib.TOMLDecodeError:
        return (text, False, 'auto_review.policy has invalid TOML')
    if parsed_existing['auto_review']['policy'] == expected_policy:
        return (text, False, None)
    body = table_match.group('body')
    new_body = policy_match.re.sub(rendered, body, count=1)
    return _replace_table_body(text, table_match, new_body)


def _remove_features_js_repl(text: str) -> tuple[str, bool]:
    pattern = _table_pattern('features')
    match = pattern.search(text)
    if match is None:
        return (text, False)
    body = match.group('body')
    new_body, count = re.subn('(?m)^[ \\t]*js_repl[ \\t]*=.*(?:\\n|\\Z)', '', body)
    if count == 0:
        return (text, False)
    return (text[:match.start('body')] + new_body + text[match.end('body'):], True)
