"""Resolve executable positions through supported literal shell wrappers."""

import re

SHELL_SEPARATORS = {";", "&&", "||", "|", "|&", "&", "(", ")", "{", "}"}
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=.*", re.DOTALL)
_REDIRECTIONS = {">", ">>", "<", ">&", "<&"}


def unsafe_git_environment(token, bare=False):
    if not ASSIGNMENT.fullmatch(token) and not bare:
        return False
    name = token.split("=", 1)[0].rstrip("+")
    return name in {"GIT_CONFIG_PARAMETERS", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_PAGER", "PAGER", "GIT_EXTERNAL_DIFF",
                    "GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_SSH_COMMAND", "GIT_SSH"} or bool(
        re.fullmatch(r"GIT_CONFIG_(?:COUNT|KEY_[0-9]+|VALUE_[0-9]+)", name))


def _nice(tokens, index, limit):
    while index < limit and tokens[index].startswith('-'):
        token = tokens[index]
        if token == '--':
            return index + 1
        if token in {'-n', '--adjustment'}:
            if index + 1 >= limit or not re.fullmatch(r'[+-]?[0-9]+', tokens[index + 1]):
                raise ValueError('Unsupported nice adjustment')
            index += 2
        elif re.fullmatch(r'(?:-n|--adjustment=)[+-]?[0-9]+|-[0-9]+', token):
            index += 1
        else:
            raise ValueError('Unsupported nice option')
    return index


def _caffeinate_flags(token, tokens, index, limit):
    for offset, option in enumerate(token[1:], 1):
        if option in 'dimsu':
            continue
        if option not in 'tw':
            raise ValueError('Unsupported caffeinate option')
        if offset == len(token) - 1:
            if index >= limit or not tokens[index].isdigit():
                raise ValueError('Missing caffeinate option value')
            index += 1
        elif not token[offset + 1:].isdigit():
            raise ValueError('Unsupported caffeinate option value')
        break
    return index


def _exec_flags(token, tokens, index, limit):
    if token == '-':
        raise ValueError('Unsupported exec option')
    for offset, option in enumerate(token[1:], 1):
        if option in 'cl':
            continue
        if option != 'a':
            raise ValueError('Unsupported exec option')
        if offset == len(token) - 1:
            if index >= limit or tokens[index] in SHELL_SEPARATORS:
                raise ValueError('Missing exec argument zero')
            index += 1
        break
    return index


def _flags(tokens, index, limit, parse):
    while index < limit and tokens[index].startswith('-'):
        token = tokens[index]
        index += 1
        if token == '--':
            break
        index = parse(token, tokens, index, limit)
    return index


def _caffeinate(tokens, index, limit):
    return _flags(tokens, index, limit, _caffeinate_flags)


def _exec(tokens, index, limit):
    index = _flags(tokens, index, limit, _exec_flags)
    if index >= limit:
        raise ValueError('Missing exec command')
    return index


def _timeout(tokens, index, limit):
    while index < limit and tokens[index].startswith("-"):
        index += 2 if tokens[index] in {"-k", "-s", "--kill-after", "--signal"} else 1
    if index >= limit or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?[smhd]?", tokens[index]):
        raise ValueError("Unsupported timeout duration")
    return index + 1


def _env_option(token):
    if token.startswith(("-S", "--split-string")):
        raise ValueError("Unsupported env split-string payload")
    if token.startswith(('-C', '--chdir=')) or token == '--chdir':
        raise ValueError('Directory-changing wrapper requires separate inspection')
    if token in {"-u", "--unset"}:
        return 2
    if token.startswith(('--unset=', '-u')):
        return 1
    if token.startswith("-") and token not in {'-i', '--ignore-environment', '-0', '--null', '-v', '--debug'}:
        raise ValueError('Unsupported env option')
    return int(token.startswith("-"))


def _env(tokens, index, limit):
    while index < limit:
        token = tokens[index]
        if token == "--":
            return index + 1
        if ASSIGNMENT.fullmatch(token):
            if unsafe_git_environment(token):
                raise ValueError('Sensitive Git environment assignment')
            index += 1
            continue
        width = _env_option(token)
        if not width:
            break
        index += width
    return index


_SUDO_VALUES = {
    "-C", "-D", "-R", "-g", "-h", "-p", "-u", "-T", "-r", "-t", "-U",
    "--chdir", "--chroot", "--close-from", "--group",
    "--host", "--prompt", "--user", "--command-timeout", "--role", "--type", "--other-user",
}
_SUDO_FLAGS = {'-n', '-E', '-H', '-k', '-K', '-S', '-b', '-P', '-v', '-l',
                         '--non-interactive', '--preserve-env', '--set-home', '--reset-timestamp',
                         '--remove-timestamp', '--stdin', '--background', '--preserve-groups',
                         '--validate', '--list'}


def _sudo_option(token):
    if token.startswith(('-D', '-R', '--chdir', '--chroot')):
        raise ValueError('Directory-changing wrapper requires separate inspection')
    if token in {'-i', '-s', '--login', '--shell'}:
        raise ValueError('Sudo shell payload requires separate inspection')
    if token in _SUDO_VALUES:
        return 2
    if token.split('=', 1)[0] in _SUDO_VALUES or token[:2] in _SUDO_VALUES:
        return 1
    if token.startswith("-") and token not in _SUDO_FLAGS:
        raise ValueError('Unsupported sudo option')
    return int(token.startswith("-"))


def _sudo(tokens, index, limit):
    while index < limit:
        if tokens[index] == "--":
            return index + 1
        width = _sudo_option(tokens[index])
        if not width:
            break
        index += width
    return index


def _applet(tokens, index, limit):
    if index >= limit or tokens[index].startswith('-'):
        raise ValueError('Multicall utility needs a literal applet')
    return index


def _nohup(tokens, index, limit):
    return index + int(index < limit and tokens[index] == "--")


_WRAPPERS = {
    "busybox": _applet, "toybox": _applet, "nohup": _nohup,
    "nice": _nice, "caffeinate": _caffeinate, "timeout": _timeout,
    "gtimeout": _timeout, "exec": _exec, "env": _env, "sudo": _sudo,
}
_PREFIX_OPTIONS = {
    "time": {"--", "-p", "-l", "-c"},
    "command": {"--", "-p"},
    "builtin": {"--", "-p"},
}


def _after_wrapper(tokens, index, limit):
    executable = tokens[index].rsplit("/", 1)[-1].lower()
    if executable in {"eval", "xargs", "source", ".", "trap", "alias", "unalias", "coproc"}:
        raise ValueError("Unsupported command-producing wrapper")
    if executable in _WRAPPERS:
        return _WRAPPERS[executable](tokens, index + 1, limit)
    if executable in _PREFIX_OPTIONS:
        index += 1
        while index < limit and tokens[index] in _PREFIX_OPTIONS[executable]:
            index += 1
    return index


def _advance(tokens, index, limit):
    if ASSIGNMENT.fullmatch(tokens[index]):
        return index + 1
    if tokens[index].isdigit() and index + 1 < limit and tokens[index + 1] in _REDIRECTIONS:
        index += 1
    if tokens[index] in _REDIRECTIONS:
        if index + 1 >= limit:
            raise ValueError("Missing redirection target")
        return index + 2
    return _after_wrapper(tokens, index, limit)


def wrapper_command_index(tokens, start, limit):
    index = start
    while index < limit:
        following = _advance(tokens, index, limit)
        if following == index:
            break
        index = following
    return index


_EXPANSION = '$`*?[]{}'
_SHELL_FLAGS = {'--noprofile', '--norc', '--posix', '--restricted', '--verbose',
                          '--login', '--debugger', '--noediting', '--dump-po-strings', '--dump-strings'}


def _option_values(tokens, index, count):
    end = index + count + 1
    if end > len(tokens):
        raise ValueError("Shell option requires a value")
    if any(char in value for value in tokens[index + 1:end] for char in _EXPANSION):
        raise ValueError("Dynamic shell option value requires separate inspection")
    return end


def _shell_flag(tokens, index):
    option = tokens[index]
    if any(char in option for char in _EXPANSION):
        raise ValueError("Dynamic shell option requires separate inspection")
    if option in {"-o", "-O", "+o", "+O", "--rcfile", "--init-file"}:
        return _option_values(tokens, index, 1), False
    if option.startswith(("-o", "-O", "+o", "+O")):
        return index + 1, False
    if option.startswith("--"):
        if option not in _SHELL_FLAGS:
            raise ValueError("Unknown shell invocation option requires separate inspection")
        return index + 1, False
    values = option.count("o") + option.count("O")
    return _option_values(tokens, index, values), option.startswith("-") and "c" in option


def shell_payload_index(tokens, start=0, *, file_operand=False):
    index = start + 1
    command_string = False
    while index < len(tokens):
        option = tokens[index]
        if option == '--':
            index += 1
            break
        if not option.startswith(("-", "+")) or option in SHELL_SEPARATORS:
            break
        index, command = _shell_flag(tokens, index)
        command_string = command_string or command
    return _payload(tokens, index, command_string, file_operand)


def _payload(tokens, index, command_string, file_operand):
    if command_string:
        if index < len(tokens) and tokens[index] not in SHELL_SEPARATORS:
            return index
        raise ValueError("Shell command payload is missing")
    return index if file_operand and index < len(tokens) else None


_SEARCH_MARKERS = dict(zip('$`*?[]{}', (chr(value) for value in range(0xE200, 0xE208))))


def _escaped_search(command, index, quote):
    following = command[index + 1]
    if following not in _SEARCH_MARKERS:
        return command[index:index + 2]
    # Double quotes suppress globbing even when a backslash is
    # retained literally before the glob character by the shell.
    prefix = '\\' if quote == '"' and following not in '$`' else ''
    return prefix + _SEARCH_MARKERS[following]


def _search_char(command, index, quote):
    char = command[index]
    following = command[index + 1:index + 2]
    # Admit known literal boundaries, rather than enumerating expansion
    # prefixes across shells. A backslash is safe only before a known
    # regex glyph: backslash-newline could join a parameter name to '$'.
    literal_dollar = (char == '$' and (not following
        or quote == '"' and following == '"'
        or following in ' \t\r\n.:/|,;)'
        or following == '\\' and command[index + 2:index + 3] in {'.', '|', ':'}))
    if char in _SEARCH_MARKERS and (quote == "'" or quote == '"' and char not in '$`' or literal_dollar):
        return _SEARCH_MARKERS[char]
    return char


def protect_search_literals(command):
    if any(marker in command for marker in _SEARCH_MARKERS.values()):
        raise ValueError('Reserved search-analysis marker in command')
    output, quote, index = [], None, 0
    while index < len(command):
        char = command[index]
        if char == '\\' and quote != "'" and index + 1 < len(command):
            output.append(_escaped_search(command, index, quote))
            index += 2
            continue
        if char in "'\"":
            quote = None if quote == char else char if quote is None else quote
        output.append(_search_char(command, index, quote))
        index += 1
    return ''.join(output)


def _search_values(fd_search):
    return ({'--extension', '--exclude', '--type', '--max-depth', '--min-depth',
        '--exact-depth', '--threads', '--color', '--size', '--changed-within', '--changed-before',
        '--ignore-file', '--max-results', '--batch-size', '--base-directory', '--path-separator',
        '--search-path', '--and', '-e', '-E', '-t', '-d', '-j', '-c', '-S'} if fd_search else {
        '-name', '-iname', '-path', '-ipath', '-wholename', '-iwholename', '-regex', '-iregex',
        '-type', '-xtype', '-maxdepth', '-mindepth', '-newer', '-anewer', '-cnewer', '-newermt',
        '-mtime', '-mmin', '-ctime', '-cmin', '-atime', '-amin', '-size', '-user', '-group',
        '-uid', '-gid', '-perm', '-links', '-inum', '-samefile', '-fstype', '-lname', '-ilname'})


def _search_option(token, fd_search, value_options):
    if not fd_search:
        if token in {'-exec', '-execdir', '-ok', '-okdir'}:
            raise ValueError('Search utility command execution requires separate inspection')
    elif token.startswith('--'):
        if token.split('=', 1)[0] in {'--exec', '--exec-batch'}:
            raise ValueError('Search utility command execution requires separate inspection')
    elif token.startswith('-'):
        for index, option in enumerate(token[1:], 1):
            if option in 'xX':
                raise ValueError('Search utility command execution requires separate inspection')
            if '-' + option in value_options:
                return index == len(token) - 1
        return False
    return token in value_options


def inspect_search_arguments(executable, operands):
    """Keep search option values distinct from command-producing options."""
    if executable not in {'find', 'gfind', 'fd', 'fdfind'}:
        return
    fd_search = executable in {'fd', 'fdfind'}
    value_options = _search_values(fd_search)
    consume_value = False
    for token in operands:
        if fd_search and not consume_value and token == '--':
            return
        if any(char in token for char in '$`*?[]{}'):
            raise ValueError('Expandable search operands require separate inspection')
        consume_value = not consume_value and _search_option(token, fd_search, value_options)


_RG_VALUES = {'--regexp', '--file', '--pre-glob', '--dfa-size-limit', '--encoding',
    '--engine', '--max-count', '--regex-size-limit', '--threads', '--glob', '--iglob',
    '--ignore-file', '--max-depth', '--max-filesize', '--type', '--type-not',
    '--type-add', '--type-clear', '--after-context', '--before-context', '--color',
    '--colors', '--context', '--context-separator', '--field-context-separator',
    '--field-match-separator', '--hyperlink-format', '--max-columns',
    '--path-separator', '--replace', '--sort', '--sortr', '--generate'}


def _rg_option(operand):
    if operand.split('=', 1)[0] in {'--pre', '--hostname-bin'}:
        raise ValueError('Search utility command execution requires separate inspection')
    if operand in _RG_VALUES:
        return True
    if operand.startswith('-') and not operand.startswith('--'):
        for position, flag in enumerate(operand[1:], 1):
            if flag in 'efEmjgdtTABCMr':
                return position == len(operand) - 1
    return False


def inspect_rg(operands):
    consume_value = False
    for operand in operands:
        if not consume_value and operand == '--':
            break
        if any(char in operand for char in _EXPANSION):
            raise ValueError('Expandable search operands require separate inspection')
        consume_value = not consume_value and _rg_option(operand)
    if consume_value:
        raise ValueError('Missing search option value')
