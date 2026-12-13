"""Runtime configuration repair environment."""
from __future__ import annotations

import re

# Each invocation uses its own checked runtime and policy bindings.
api = None


def _table_bounds(lines: list[str], header: str) -> tuple[int, int] | None:
    start = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith('[') and stripped.endswith(']'):
            if start is not None:
                return start, index
            if stripped == header:
                start = index
    return None if start is None else (start, len(lines))


def _include_bounds(lines: list[str]) -> tuple[int, int]:
    in_policy = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith('[') and stripped.endswith(']'):
            in_policy = stripped == '[shell_environment_policy]'
        elif in_policy and stripped.startswith('include_only') and '=' in stripped:
            return index, _include_end(lines, index)
    raise ValueError('shell_environment_policy.include_only is missing')


def _include_end(lines: list[str], start: int) -> int:
    if '[' not in lines[start]:
        raise ValueError('shell_environment_policy.include_only has unsupported layout')
    if ']' in lines[start].split('[', 1)[1]:
        return start
    for index in range(start + 1, len(lines)):
        stripped = lines[index].strip()
        if stripped.startswith('[') and stripped.endswith(']'):
            break
        if ']' in stripped:
            return index
    raise ValueError('shell_environment_policy.include_only is missing')


def _included_names(text: str) -> list[str]:
    parsed, error = api._loads_toml(text)
    if parsed is None:
        raise ValueError(f'toml_parse_error:{error}')
    policy = parsed.get('shell_environment_policy')
    include_only = policy.get('include_only') if isinstance(policy, dict) else None
    if not isinstance(include_only, list) or not all(isinstance(value, str) for value in include_only):
        raise ValueError('shell_environment_policy.include_only must be a string list')
    if any(re.match('[A-Za-z_]', value) is None for value in include_only):
        raise ValueError('shell_environment_policy.include_only permits unrestricted inheritance')
    if any(api._has_protected_shell_env_pattern(value) for value in include_only):
        raise ValueError('shell_environment_policy.include_only matches protected runtime variables')
    return include_only


def _render_includes(lines: list[str], bounds: tuple[int, int], retained: list[str]) -> str:
    list_start, list_end = bounds
    if list_start == list_end:
        line = lines[list_start]
        indent = line[:len(line) - len(line.lstrip())]
        newline = '\n' if line.endswith('\n') else ''
        lines[list_start] = f'{indent}include_only = {api._toml_value(retained)}{newline}'
    else:
        lines[list_start + 1:list_end] = [f'  {api._toml_value(key)},\n' for key in retained]
    return ''.join(lines)


def _repair_shell_environment_policy(text: str) -> tuple[str, bool, bool, str | None]:
    """Keep required shell keys and remove the retired Node REPL environment."""
    lines = text.splitlines(keepends=True)
    try:
        bounds = _include_bounds(lines)
        include_only = _included_names(text)
    except ValueError as exc:
        return (text, False, False, str(exc))
    removed_legacy = any(value in api.LEGACY_NODE_REPL_ENV_KEYS and value not in api.DESKTOP_RUNTIME_ENV_NAMES for value in include_only)
    restored_required = any(key not in include_only for key in api.REQUIRED_SHELL_ENV_INCLUDE_ONLY)
    retained = [value for value in include_only if value not in api.LEGACY_NODE_REPL_ENV_KEYS or value in api.DESKTOP_RUNTIME_ENV_NAMES]
    retained.extend(key for key in api.REQUIRED_SHELL_ENV_INCLUDE_ONLY if key not in retained)
    repaired = text if retained == include_only else _render_includes(lines, bounds, retained)
    repaired, removed = _remove_legacy_settings(repaired)
    return (repaired, removed_legacy or removed, restored_required, None)


def _remove_legacy_settings(repaired: str) -> tuple[str, bool]:
    changed = False
    for key in dict.fromkeys((*api.LEGACY_NODE_REPL_ENV_KEYS, *api.DESKTOP_RUNTIME_ENV_NAMES)):
        repaired, removed = _remove_table_key(repaired, 'shell_environment_policy.set', key)
        changed = changed or removed
    return repaired, changed


def _remove_inherited_signing_agent_socket(text: str) -> tuple[str, bool, str | None]:
    """Remove SSH_AUTH_SOCK from include_only without reserializing the file."""
    parsed, parse_error = api._loads_toml(text)
    if parsed is None:
        return (text, False, f'toml_parse_error:{parse_error}')
    shell_policy = parsed.get('shell_environment_policy')
    include_only = shell_policy.get('include_only') if isinstance(shell_policy, dict) else None
    if not isinstance(include_only, list):
        return (text, False, 'shell_environment_policy.include_only is missing')
    if 'SSH_AUTH_SOCK' not in include_only:
        return (text, False, None)
    lines = text.splitlines(keepends=True)
    return _remove_socket_entry(text, lines, include_only)


def _remove_socket_entry(text: str, lines: list[str], include_only: list[str]) -> tuple[str, bool, str | None]:
    try:
        list_start, list_end = _include_bounds(lines)
    except ValueError as exc:
        return (text, False, str(exc))
    if list_start == list_end:
        return _remove_inline_socket(text, lines, list_start, include_only)
    return _remove_socket_line(text, lines, list_start, list_end)


def _remove_inline_socket(text, lines, list_start, include_only) -> tuple[str, bool, str | None]:
    line = lines[list_start]
    equals = line.index('=')
    value_start = line.find('[', equals)
    value_end = line.rfind(']')
    if value_start < 0 or value_end < value_start:
        return (text, False, 'shell_environment_policy.include_only has unsupported layout')
    tail = line[value_end + 1:]
    values = [value for value in include_only if value != 'SSH_AUTH_SOCK']
    lines[list_start] = f'{line[:equals + 1]} {api._toml_value(values)}{tail}'
    return (''.join(lines), True, None)


def _remove_socket_line(text, lines, list_start, list_end) -> tuple[str, bool, str | None]:
    for index in range(list_start + 1, list_end):
        stripped = lines[index].strip()
        if '"SSH_AUTH_SOCK"' not in stripped:
            continue
        if stripped.rstrip(',') != '"SSH_AUTH_SOCK"':
            return (text, False, 'shell_environment_policy.include_only has unsupported layout')
        del lines[index]
        return (''.join(lines), True, None)
    return (text, False, 'shell_environment_policy.include_only.SSH_AUTH_SOCK could not be removed')


def _ensure_shell_environment_set_string(text: str, key: str, value: str) -> tuple[str, bool, str | None]:
    """Set one shell_environment_policy.set string while preserving other text."""
    parsed, parse_error = api._loads_toml(text)
    if parsed is None:
        return (text, False, f'toml_parse_error:{parse_error}')
    shell_policy = parsed.get('shell_environment_policy')
    if not isinstance(shell_policy, dict):
        return (text, False, 'shell_environment_policy is missing')
    env_set = shell_policy.get('set')
    if isinstance(env_set, dict) and env_set.get(key) == value:
        return (text, False, None)
    return _set_shell_value(text, key, value)


def _set_shell_value(text: str, key: str, value: str) -> tuple[str, bool, None]:
    lines = text.splitlines(keepends=True)
    header = '[shell_environment_policy.set]'
    bounds = _table_bounds(lines, header)
    rendered = f'{key} = {api._toml_value(value)}\n'
    if bounds is None:
        separator = '' if not text or text.endswith('\n\n') else '\n'
        return (f'{text}{separator}{header}\n{rendered}', True, None)
    table_start, table_end = bounds
    for index in range(table_start + 1, table_end):
        if _line_has_key(lines[index], key):
            lines[index] = _shell_value_line(lines[index], key, value)
            return (''.join(lines), True, None)
    lines.insert(table_end, rendered)
    return (''.join(lines), True, None)


def _shell_value_line(line: str, key: str, value: str) -> str:
    indent = line[:len(line) - len(line.lstrip())]
    newline = '\n' if line.endswith('\n') else ''
    comment = ''
    if '#' in line.split('=', 1)[1]:
        comment = ' #' + line.split('#', 1)[1].rstrip('\n')
    return f'{indent}{key} = {api._toml_value(value)}{comment}{newline}'


def _line_has_key(line: str, key: str) -> bool:
    if '=' not in line:
        return False
    parsed, _ = api._loads_toml(line)
    return parsed is not None and key in parsed


def _remove_table_key(text: str, table_name: str, key: str) -> tuple[str, bool]:
    """Remove one exact TOML table key without reserializing mutable config."""
    lines = text.splitlines(keepends=True)
    header = f'[{table_name}]'
    in_table = False
    kept: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith('[') and stripped.endswith(']'):
            in_table = stripped == header
        elif in_table and _line_has_key(line, key):
            continue
        kept.append(line)
    return (''.join(kept), len(kept) != len(lines))


def _split_toml_comment(line: str) -> tuple[str, str]:
    """Split one TOML line at an unquoted comment delimiter."""
    quote: str | None = None
    escaped = False
    for index, character in enumerate(line):
        if quote is not None:
            if character == quote and not escaped:
                quote = None
            escaped = quote == '"' and character == '\\' and not escaped
        elif character in {"'", '"'}:
            quote = character
        elif character == '#':
            return (line[:index], line[index:])
    return (line, '')


def _remove_inline_table_entry(text: str, table_name: str, table_key: str, entry_key: str) -> tuple[str, bool]:
    """Remove one exact entry from an inline TOML table without reformatting it."""
    table_match = api._table_pattern(table_name).search(text)
    if table_match is None:
        return (text, False)
    lines = table_match.group('body').splitlines(keepends=True)
    for index, line in enumerate(lines):
        parsed_line, _ = api._loads_toml(line)
        inline_table = parsed_line.get(table_key) if parsed_line else None
        if not isinstance(inline_table, dict) or entry_key not in inline_table:
            continue
        remaining = {key: value for key, value in inline_table.items() if key != entry_key}
        lines[index] = _inline_table_line(line, table_key, remaining)
        return (text[:table_match.start('body')] + ''.join(lines) + text[table_match.end('body'):], True)
    return (text, False)


def _inline_table_line(line: str, table_key: str, remaining: dict) -> str:
    indent = line[:len(line) - len(line.lstrip())]
    newline = '\n' if line.endswith('\n') else ''
    content = line[:-1] if newline else line
    table_content, comment = _split_toml_comment(content)
    closing_brace = table_content.rfind('}')
    if closing_brace >= 0:
        trailing_whitespace = table_content[closing_brace + 1:]
        comment = f'{trailing_whitespace}{comment}'
    rendered_entries = ', '.join((f'{api._toml_value(key)} = {api._toml_value(value)}' for key, value in remaining.items()))
    rendered_table = f'{{ {rendered_entries} }}' if rendered_entries else '{}'
    return f'{indent}{table_key} = {rendered_table}{comment}{newline}'
