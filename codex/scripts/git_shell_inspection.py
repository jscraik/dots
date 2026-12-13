"""Parse shell literals and substitutions without evaluating command text."""

import re
import runpy
import shlex
from pathlib import Path
from typing import NamedTuple

_ROOT = Path(__file__).resolve().parent
SHELL = runpy.run_path(str(_ROOT / 'pr-reconciliation.py'))
OPTIONS = runpy.run_path(str(_ROOT / 'git_shell_options.py'))
wrapper_command_index = OPTIONS["wrapper_command_index"]
unsafe_git_environment = OPTIONS["unsafe_git_environment"]
ASSIGNMENT = OPTIONS["ASSIGNMENT"]
QUOTED_SEPARATOR_PREFIX = "\x1e"
_SHELLS = {'bash', 'sh', 'zsh', 'dash', 'ksh'}
_SEARCH = {'rg', 'find', 'gfind', 'fd', 'fdfind'}
_ESCAPES = dict(zip("abefnrtv\\'\"", "\a\b\x1b\f\n\r\t\v\\'\""))


def _escape(command, index):
    char = command[index]
    if char in _ESCAPES:
        return _ESCAPES[char], index + 1
    if char in {'x', 'u', 'U'}:
        count = {'x': 2, 'u': 4, 'U': 8}[char]
        match = re.match('[0-9a-fA-F]{1,' + str(count) + '}', command[index + 1:])
        if not match:
            raise ValueError('Invalid ANSI-C hex escape')
        return chr(int(match[0], 16)), index + 1 + len(match[0])
    if char in '01234567':
        match = re.match('[0-7]{1,3}', command[index:])
        return chr(int(match[0], 8)), index + len(match[0])
    raise ValueError('Unsupported ANSI-C escape')


def ansi_literal(command, start):
    result, index = [], start + 2
    while index < len(command):
        char = command[index]
        if char == "'":
            return shlex.quote(''.join(result).split('\0', 1)[0]), index + 1
        if char != "\\":
            result.append(char)
            index += 1
            continue
        if index + 1 >= len(command):
            break
        value, index = _escape(command, index + 1)
        result.append(value)
    raise ValueError('Unclosed ANSI-C quote')


def _delimiter_end(command, start):
    end, delimiter_quote, quoted = start, None, False
    while end < len(command):
        current = command[end]
        if current == '\\' and delimiter_quote != "'":
            quoted, end = True, end + 2
            continue
        if current in "'\"":
            quoted = True
            delimiter_quote = None if delimiter_quote == current else current if delimiter_quote is None else delimiter_quote
        elif delimiter_quote is None and current in ' \t\r\n;&|<>()':
            break
        end += 1
    return end, delimiter_quote, quoted


def _delimiter(command, start, end, delimiter_quote):
    delimiter_word = command[start:end]
    if delimiter_word.startswith("$'"):
        delimiter_word, consumed = ansi_literal(delimiter_word, 0)
        if consumed != end - start:
            raise ValueError('Mixed ANSI-C heredoc delimiter requires separate inspection')
    elif "$'" in delimiter_word and not delimiter_word.startswith(("'", '"')):
        raise ValueError('Mixed ANSI-C heredoc delimiter requires separate inspection')
    values = shlex.split(delimiter_word)
    if len(values) != 1 or not values[0] or delimiter_quote is not None:
        raise ValueError('Unsupported heredoc delimiter')
    return values[0]


def _header(command, index, prefix):
    executable = wrapper_command_index(prefix, 0, len(prefix))
    if executable >= len(prefix) or prefix[executable].rsplit('/', 1)[-1] not in {'cat', 'tee', 'printf'}:
        raise ValueError('Heredoc consumer may execute its input')
    start = index + 2
    strip_tabs = command[start:start + 1] == '-'
    start += int(strip_tabs)
    while start < len(command) and command[start] in ' \t':
        start += 1
    end, quote, quoted = _delimiter_end(command, start)
    return end, (_delimiter(command, start, end, quote), quoted, strip_tabs)


def _body(command, index, delimiter, quoted, strip_tabs):
    body = []
    while index < len(command):
        line, index = _line(command, index)
        if not quoted and '\\\n' in line:
            raise ValueError('Continued unquoted heredoc requires separate inspection')
        if (line.lstrip('\t') if strip_tabs else line).rstrip('\n') == delimiter:
            break
        body.append(line)
    else:
        raise ValueError('Unclosed heredoc')
    if not quoted and re.search(r'\$\(|`', ''.join(body).replace('\\\n', '')):
        raise ValueError('Unquoted heredoc command expansion requires inspection')
    return index


class _Literals:
    """Track the current simple command so heredoc data stays with its consumer."""

    def __init__(self, command, opaque_transport):
        self.command = command
        self.opaque = opaque_transport
        self.output = []
        self.pending = []
        self.frames = []
        self.quote = None
        self.word_start = True
        self.simple_start = 0

    def emit(self, value, end, word_start=False):
        self.output.append(value)
        self.word_start = word_start
        return end

    def redirect(self, index):
        if self.opaque is not None:
            self.opaque[0] = True
        if self.command.startswith('<<<', index):
            return self.emit('<<<', index + 3, True)
        prefix = shell_split(''.join(self.output[self.simple_start:]))
        end, header = _header(self.command, index, prefix)
        self.pending.append(header)
        self.output.append(' ')
        return end

    def group(self, index, char):
        self.frames[-1][1] += 1 if char == '(' else -1
        if self.frames[-1][1] == 0:
            self.quote = self.frames.pop()[0]
        return self.emit(char, index + 1)

    def pipeline(self, index):
        if not self.command.startswith(('&&', '||'), index):
            raise ValueError('Heredoc pipeline requires separate inspection')
        self.simple_start = len(self.output) + 1
        return self.emit(self.command[index:index + 2], index + 2, True)

    def ordinary(self, index, char):
        if char in {"'", '"'}:
            self.quote = None if self.quote == char else self.quote or char
        self.output.append(char)
        index += 1
        if char == '\n' and self.quote is None:
            for header in self.pending:
                index = _body(self.command, index, *header)
            self.pending.clear()
        self.word_start = self.quote is None and char in ' \t\r\n;&|<>()'
        if self.quote is None and char in '\n;&|':
            self.simple_start = len(self.output)
        return index

    def comment(self, index):
        end = self.command.find('\n', index)
        end = len(self.command) if end < 0 else end
        return self.emit(self.command[index:end], end, True)

    def unquoted(self, index, char):
        command = self.command
        if char == '#' and self.word_start:
            return self.comment(index)
        if command.startswith("$'", index):
            value, end = ansi_literal(command, index)
            return self.emit(value, end)
        if self.frames and char in '()':
            return self.group(index, char)
        if command.startswith('<<', index):
            return self.redirect(index)
        if self.pending and char in '|&':
            return self.pipeline(index)
        return self.ordinary(index, char)

    def step(self, index):
        command, char = self.command, self.command[index]
        if self.quote != "'" and char == '\\' and index + 1 < len(command):
            return self.emit(command[index:index + 2], index + 2)
        if self.quote != "'" and command.startswith('$((', index):
            raise ValueError('Arithmetic shell syntax requires separate inspection')
        if self.quote != "'" and command.startswith('$(', index):
            self.frames.append([self.quote, 1])
            self.quote, self.simple_start = None, len(self.output) + 1
            return self.emit('$(', index + 2, True)
        if self.quote is None:
            _check_expansion(command, index, char)
            return self.unquoted(index, char)
        return self.ordinary(index, char)


def _check_expansion(command, index, char):
    if command.startswith(('<(', '>('), index):
        raise ValueError('Process substitution requires separate inspection')
    if command.startswith('((', index):
        raise ValueError('Arithmetic shell syntax requires separate inspection')
    if char == '{':
        close = command.find('}', index + 1)
        if close >= 0 and (',' in command[index + 1:close] or '..' in command[index + 1:close]):
            raise ValueError('Brace expansion requires separate inspection')


def prepare_literals(command, opaque_transport=None):
    """Remove literal heredoc data before shell quote/substitution analysis."""
    state = _Literals(command, opaque_transport)
    index = 0
    while index < len(command):
        index = state.step(index)
    if state.pending:
        raise ValueError('Heredoc body is missing')
    return ''.join(state.output)


def shell_split(command, keep_redirections=False):
    """Reuse the packaged lexical boundary contract; retain literal markers."""
    protected = SHELL["protect_quoted_punctuation"](command)
    protected = re.sub(r'(?<![^\s;&|()])\d+(?=[<>])', '', protected)
    lexer = shlex.shlex(protected,
                        posix=True, punctuation_chars=";&|<>(){}")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    tokens = [_decode(token) for token in lexer]
    if keep_redirections:
        return tokens
    _check_input(tokens)
    return _arguments(tokens)


def _decode(token):
    decoded = SHELL["decode_protected_punctuation"](token)
    if token != decoded and (decoded and all(char in ';&|<>(){}' for char in decoded) or "\ue100" in token):
        decoded = QUOTED_SEPARATOR_PREFIX + decoded
    return decoded


def _check_input(tokens):
    executable = wrapper_command_index(tokens, 0, len(tokens))
    if executable < len(tokens) and tokens[executable].rsplit('/', 1)[-1] in {'bash', 'sh', 'zsh', 'dash', 'ksh'} and any(
            token in {'<', '<<<', '<&'} for token in tokens):
        raise ValueError('Shell input redirection requires separate inspection')


def _arguments(tokens):
    arguments, index = [], 0
    while index < len(tokens):
        token = tokens[index]
        if token in {'<', '>', '>>', '>|', '<&', '>&', '&>', '&>>', '<<<'}:
            if index + 1 >= len(tokens):
                raise ValueError('Missing redirection target')
            index += 2
            continue
        if token and all(char in '<>' for char in token):
            raise ValueError('Unsupported redirection syntax')
        arguments.append(token)
        index += 1
    return arguments


def _line(command, index):
    end = command.find('\n', index)
    end = len(command) if end < 0 else end + 1
    return command[index:end], end


def _check_pipeline(prepared, opaque_transport):
    if any(token in {'>', '>>', '>|', '&>', '&>>', '<<<'}
           for token in shell_split(prepared, keep_redirections=True)):
        opaque_transport[0] = True
    lexical_tokens = shell_split(prepared)
    if SHELL['declared_functions'](lexical_tokens):
        raise ValueError('Shell function execution requires separate inspection')
    for index, token in enumerate(lexical_tokens):
        if token in {'|', '|&'}:
            executable = wrapper_command_index(lexical_tokens, index + 1, len(lexical_tokens))
            if executable < len(lexical_tokens) and lexical_tokens[executable].rsplit('/', 1)[-1].lower() in {
                    'bash', 'sh', 'zsh', 'dash', 'ksh'}:
                raise ValueError('Pipeline-fed shell requires separate inspection')


def _contexts(command, depth, budget, opaque_transport):
    prepared = prepare_literals(command, opaque_transport)
    budget[0] += len(prepared)
    if depth >= 12 or budget[0] > 262144:
        raise ValueError("Shell inspection budget exceeded")
    _check_pipeline(prepared, opaque_transport)
    contexts = SHELL["command_contexts"](prepared)
    if contexts is None:
        raise ValueError("Unsupported shell syntax")
    return contexts


def _tokens(context, marker):
    return [token.replace(marker, "${__codex_substitution__}") for token in shell_split(context)]


def _command(context, marker):
    tokens = _tokens(context, marker)
    control_prefix = 0
    while tokens and tokens[0] in {"!", "if", "while", "until", "then", "do", "else", "elif"}:
        tokens.pop(0)
        control_prefix += 1
    if not tokens:
        return [], 0
    if ASSIGNMENT.fullmatch(tokens[0]) and any(unsafe_git_environment(token) for token in tokens
                                              if ASSIGNMENT.fullmatch(token)):
        raise ValueError('Sensitive Git environment assignment')
    return tokens, control_prefix


def _check_arguments(executable, tokens, executable_index):
    if executable not in {'git', 'printf', 'echo', 'cat', ':', 'true', 'false', 'test', '[',
            'find', 'gfind', 'fd', 'fdfind', 'bash', 'sh', 'zsh', 'dash', 'ksh',
            'export', 'declare', 'typeset', 'readonly', 'rg', 'grep', 'egrep', 'fgrep'} and any(
            re.search(r'(?i)(?:^|[\s/;|&()])(?:git|rm)(?:\s|$)', value)
            for value in tokens[executable_index + 1:]):
        raise ValueError('Unparsed utility with embedded Git command requires separate inspection')
    if executable in {"export", "declare", "typeset", "readonly"} and any(
            unsafe_git_environment(token, bare=True) for token in tokens[executable_index + 1:]):
        raise ValueError("Program-valued Git environment mutation")


def _check_file(protected_tokens, position, args, opaque):
    operand = OPTIONS["shell_payload_index"](protected_tokens, position, file_operand=True)
    if operand is not None and any(char in protected_tokens[operand] for char in '$`*?[]{}'):
        raise ValueError('Dynamic shell-file operand requires separate inspection')
    if opaque or any(re.search(r'(?i)(?:^|[\s/;|&()])git(?:\s|$)', value)
                                 for value in args):
        raise ValueError('File-backed shell after opaque data transport requires separate inspection')


def _inspect_payload(tokens, index, protected, position, state):
    depth, budget, opaque = state
    payload = OPTIONS["shell_payload_index"](tokens, index)
    if payload is None:
        _check_file(protected, position, tokens[index + 1:], opaque[0])
        return []
    return [*inspect_shell(tokens[payload], depth + 1, budget, opaque), ";"]


class _Inspection(NamedTuple):
    depth: int
    budget: list[int]
    opaque: list[bool]


def _inspect_command(tokens, prefix, context, marker, state):
    index = wrapper_command_index(tokens, 0, len(tokens))
    if index >= len(tokens):
        return []
    if any(char in tokens[index] for char in '$`*?[{~'):
        raise ValueError('Dynamic executable requires separate inspection')
    executable = tokens[index].rsplit("/", 1)[-1].lower()
    if executable == "tee":
        state.opaque[0] = True
    _check_arguments(executable, tokens, index)
    if executable in _SEARCH or executable in _SHELLS:
        protected = _tokens(OPTIONS["protect_search_literals"](context), marker)
        return _inspect_operands(executable, tokens, index, protected, prefix + index, state)
    return []


def _inspect_operands(executable, tokens, index, protected, position, state):
    if executable in _SHELLS:
        return _inspect_payload(tokens, index, protected, position, state)
    if executable == "rg":
        OPTIONS["inspect_rg"](protected[position + 1:])
    else:
        OPTIONS["inspect_search_arguments"](executable, protected[position + 1:])
    return []


def inspect_shell(command, depth=0, budget=None, opaque_transport=None):
    """Inspect every executed shell/substitution with the same bounded pipeline."""
    state = _Inspection(depth, [0] if budget is None else budget, [False] if opaque_transport is None else opaque_transport)
    expanded = []
    for context, substitutions, marker in _contexts(command, *state):
        tokens, prefix = _command(context, marker)
        if not tokens:
            continue
        expanded.extend(_inspect_command(tokens, prefix, context, marker, state))
        expanded.extend([*tokens, ";"])
        for payload in substitutions:
            expanded.extend(inspect_shell(payload, depth + 1, state.budget, state.opaque))
            expanded.append(";")
    return expanded
