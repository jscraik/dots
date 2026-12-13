"""Recognise bounded review-thread requests and executable shell substitutions."""

from __future__ import annotations

import re
import shlex
import sys

shell_punctuation = frozenset(";&|<>(){}\n")
protected_punctuation = {
    char: chr(0xE000 + index) for index, char in enumerate(sorted(shell_punctuation))
}
protected_punctuation.update(
    {char: chr(0xE101 + index) for index, char in enumerate(" \t\r")}
)
unprotected_punctuation = {value: key for key, value in protected_punctuation.items()}

READ_ONLY_PR_SUBCOMMANDS = frozenset({"checks", "diff", "list", "status", "view"})
UPDATE_PR_SUBCOMMANDS = frozenset(
    {"comment", "edit", "merge", "review"}
)
LIFECYCLE_PR_SUBCOMMANDS = frozenset({'close', 'ready', 'reopen'})


def pr_command_phase(subcommand):
    """Classify direct gh pr verbs, protecting unknown operations by default."""
    if subcommand in READ_ONLY_PR_SUBCOMMANDS:
        return "read_only"
    if subcommand == "create":
        return "create"
    if subcommand in LIFECYCLE_PR_SUBCOMMANDS:
        return 'lifecycle'
    if subcommand in UPDATE_PR_SUBCOMMANDS:
        return "update"
    return "unsupported_command"


def _starts_command(tokens, position):
    controls = {"then", "do", "else", "elif", "!", "if", "while", "until", "time"}
    while position > 0:
        if tokens[position - 1] in controls:
            position -= 1
        elif position >= 2 and tokens[position - 2:position] == ["time", "-p"]:
            position -= 2
        else:
            break
    if not position:
        return True
    previous = tokens[position - 1]
    return bool(previous) and all(char in ";&|(){}\n" for char in previous)


def declared_functions(tokens):
    compound = re.compile(r"^(?:[({]|(?:if|for|while|until|case|select|\[\[)$)")
    names = set()
    for i, token in enumerate(tokens[:-1]):
        if not _starts_command(tokens, i):
            continue
        if tokens[i + 1].startswith("()") or tokens[i + 1:i + 3] == ["(", ")"]:
            names.add(token)
        if token == "function":
            body = next((part for part in tokens[i + 2:] if part.strip("\n")), "")
            if compound.match(body):
                names.add(tokens[i + 1])
    return names


_RESERVED = frozenset("! if while until then do else elif for select case function time".split())
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
_QUOTES = {"'", '"'}


class _Protection:
    """Keep shell syntax distinguishable from punctuation inside words."""

    def __init__(self, text, comments, scan):
        self.text = text
        self.comments = comments
        self.scan = scan
        self.parts = []
        self.frames = []
        self.quote = None
        self.at_start = True
        self.quoted = False
        self.start = 0

    def finish(self):
        if self.quoted:
            try:
                tokens = shlex.split("".join(self.parts[self.start:]))
            except ValueError:
                tokens = []
            if len(tokens) == 1 and tokens[0] in _RESERVED:
                self.parts.insert(self.start, "\ue100")
        self.start = len(self.parts)
        self.quoted = False

    def comment(self, i):
        self.finish()
        end = self.text.find("\n", i)
        if end < 0:
            end = len(self.text)
        if self.comments is not None:
            self.comments.append((i, end))
        return end

    def expansion(self, i, pair):
        if pair == "$(":
            self.finish()
            self.frames.append("substitution")
            self.start = len(self.parts) + 2
        else:
            self.frames.append("parameter")
        self.parts.extend(pair)
        self.at_start = pair == "$("
        return i + 2

    def escape(self, i):
        following = self.text[i + 1]
        if following != "\n":
            escaped = "\\" + following
            if following in shell_punctuation:
                escaped = protected_punctuation.get(following, escaped)
            self.parts.append(escaped)
            self.quoted = True
            self.at_start = False
        return i + 2

    def delimiter(self, char):
        assignment = char == "(" and _ASSIGNMENT.fullmatch("".join(self.parts[self.start:]))
        self.finish()
        if char == "(":
            process = self.parts and self.parts[-1] in "<>"
            self.frames.append("assignment" if assignment else "process" if process else "group")
        array = self.frames and self.frames[-1] == "assignment"
        self.parts.append(protected_punctuation[char] if array and char in "() \t\r\n" else char)
        self.start = len(self.parts)
        self.at_start = True
        if char == ")" and self.frames:
            frame = self.frames.pop()
            self.at_start = frame == "group"
            if frame == "substitution-double":
                self.quote = '"'

    def literal(self, char, frame):
        if char in _QUOTES:
            self.quote = char
            self.quoted = True
        if frame == "pattern":
            if char == "(":
                self.frames.append("pattern")
            elif char == ")":
                self.frames.pop()
            char = protected_punctuation.get(char, char)
        elif char in " \t\n;&|<>()":
            self.delimiter(char)
            return
        self.parts.append(char)
        self.at_start = False

    def open_pattern(self, i):
        self.parts.extend((self.text[i], protected_punctuation["("]))
        self.frames.append("pattern")
        self.at_start = False
        return i + 2

    def word(self, i, char, frame):
        if frame == "parameter" and char == "}":
            self.frames.pop()
        elif frame == "parameter" and char in protected_punctuation:
            char = protected_punctuation[char]
        elif char == "\\" and i + 1 < len(self.text):
            return self.escape(i)
        elif char in "?*+@!" and self.text.startswith("(", i + 1):
            return self.open_pattern(i)
        elif char == "\r" and frame == "assignment":
            char = protected_punctuation[char]
        self.literal(char, frame)
        return i + 1

    def step(self, i):
        char = self.text[i]
        if self.quote:
            return self.in_quote(i, char)
        pair = self.text[i:i + 2]
        frame = self.frames[-1] if self.frames else None
        if pair == "$'":
            # shlex cannot decode ANSI-C quotes without changing operands.
            raise ValueError("unsupported ANSI-C shell quote")
        if char == "#" and self.at_start and frame not in {"pattern", "parameter"}:
            return self.comment(i)
        if pair in {"$(", "${"}:
            return self.expansion(i, pair)
        return self.word(i, char, frame)

    def in_quote(self, i, char):
        if self.scan and self.quote == '"' and self.text.startswith("$(", i):
            self.parts.extend("$(")
            self.frames.append("substitution-double")
            self.quote, self.at_start = None, True
            return i + 2
        if char == self.quote:
            self.quote, self.at_start = None, False
        elif self.quote == '"' and char == "\\" and i + 1 < len(self.text):
            if self.text[i + 1] != "\n":
                self.parts.extend(self.text[i:i + 2])
            return i + 2
        self.parts.append(protected_punctuation[char] if char in shell_punctuation else char)
        return i + 1


def protect_quoted_punctuation(command_text, *, comment_ranges=None, scan_substitutions=False):
    if any(marker in command_text for marker in (*unprotected_punctuation, "\ue100")):
        raise ValueError("reserved shell-analysis marker in command")
    state = _Protection(command_text, comment_ranges, scan_substitutions)
    index = 0
    while index < len(command_text):
        index = state.step(index)
    state.finish()
    return "".join(state.parts)


def decode_protected_punctuation(token):
    return "".join(
        unprotected_punctuation.get(char, char) for char in token.replace("\ue100", "")
    )


def _toggle_quote(quote, char):
    if quote == char:
        return None
    return quote or char


def _closing_parenthesis(text, i, comments):
    quote, depth = None, 1
    while i < len(text) and depth:
        char = text[i]
        if i in comments:
            i = comments[i]
            continue
        if char == "\\" and quote != "'":
            i += 2
            continue
        quote = _toggle_quote(quote, char) if char in _QUOTES else quote
        if quote is None:
            depth += (char == "(") - (char == ")")
        i += 1
    return None if depth else i


def _substitution(text, i, comments):
    if text[i] == "`":
        end = text.find("`", i + 1)
        if end < 0:
            raise ValueError("unclosed backtick")
        return i, end + 1, text[i + 1:end]
    end = _closing_parenthesis(text, i + 2, comments)
    if end is None:
        raise ValueError("unclosed substitution")
    return i, end, text[i + 2:end - 1]


def _spans(text, comments):
    i, quote = 0, None
    while i < len(text):
        char = text[i]
        if i in comments:
            i = comments[i]
        elif char == "\\" and quote != "'":
            i += 2
        elif quote != "'" and text.startswith(("`", "$("), i):
            span = _substitution(text, i, comments)
            yield span
            i = span[1]
        else:
            quote = _toggle_quote(quote, char) if char in _QUOTES else quote
            i += 1


def _comments(text):
    comments = []
    protect_quoted_punctuation(text, comment_ranges=comments, scan_substitutions=True)
    return dict(comments)


def substitution_spans(command_text: str) -> list[tuple[int, int, str]] | None:
    try:
        return list(_spans(command_text, _comments(command_text)))
    except ValueError:
        return None


def substitution_commands(command_text: str) -> list[str] | None:
    spans = substitution_spans(command_text)
    return None if spans is None else [command for _, _, command in spans]


def _marker(text):
    marker = "__codex_substitution__"
    collision_text = text.replace("\\\n", "").translate(str.maketrans("", "", "'\"\\"))
    while marker in collision_text:
        marker += "_"
    return marker


class _Contexts:
    """Keep substitutions attached to their original outer command context."""

    def __init__(self, text):
        self.text = text
        self.marker = _marker(text)
        self.comments = _comments(text)
        self.spans = {i: (end, cmd) for i, end, cmd in _spans(text, self.comments)}
        self.parts = []
        self.nested = []
        self.contexts = []
        self.frames = []
        self.start = 0
        self.quote = None

    def flush(self):
        if self.parts:
            self.contexts.append(("".join(self.parts), self.nested, self.marker))
            self.parts, self.nested = [], []
        self.start = 0

    def brace_boundary(self, i):
        if self.text[i] not in "{}" or self.frames or self.start != len(self.parts):
            return False
        following = i + 1
        while self.text.startswith("\\\n", following):
            following += 2
        return following == len(self.text) or self.text[following] in " \t\n;&|(){}"

    def delimiter(self, char, pattern):
        if self.quote:
            return False
        if char == ")" and self.frames:
            _, self.start = self.frames.pop()
            return True
        if char != "(":
            return False
        if pattern:
            self.frames.append(("pattern", self.start))
            return True
        if _ASSIGNMENT.fullmatch("".join(self.parts[self.start:])):
            self.frames.append(("assignment", self.start))
            return True
        return False

    def append(self, i, char, pattern):
        delimiter = self.delimiter(char, pattern)
        separate = not (self.quote or pattern or delimiter or (char == "\n" and self.frames))
        if separate and (char in ";&|()\n" or self.brace_boundary(i)):
            self.flush()
            return
        self.parts.append(char)
        if not self.quote and (char in " \t\n" or delimiter and char == "("):
            self.start = len(self.parts)

    def syntax(self, i, char, pair):
        frame = self.frames[-1][0] if self.frames else None
        if not self.quote and pair in {">&", "<&", "&>", ">|", "${"}:
            if pair == "${":
                self.frames.append(("parameter", self.start))
            self.parts.append(pair)
            return i + 2
        if frame == "parameter":
            if not self.quote and char == "}":
                self.frames.pop()
            self.parts.append(char)
            return i + 1
        return self.pattern_or_word(i, char, frame)

    def pattern_or_word(self, i, char, frame):
        if not self.quote and char in "?*+@!" and self.text.startswith("(", i + 1):
            self.frames.append(("pattern", self.start))
            self.parts.extend((char, "("))
            return i + 2
        self.append(i, char, frame == "pattern")
        return i + 1

    def step(self, i):
        if i in self.comments:
            return self.comments[i]
        if i in self.spans:
            end, command = self.spans[i]
            self.parts.append(self.marker)
            self.nested.append(command)
            return end
        char, pair = self.text[i], self.text[i:i + 2]
        if char == "\\" and self.quote != "'":
            if pair != "\\\n":
                self.parts.append(pair)
            return i + 2
        self.quote = _toggle_quote(self.quote, char) if char in _QUOTES else self.quote
        return self.syntax(i, char, pair)


def command_contexts(command_text: str) -> list[tuple[str, list[str], str]] | None:
    try:
        state = _Contexts(command_text)
    except ValueError:
        return None
    i = 0
    while i < len(command_text):
        i = state.step(i)
    state.flush()
    return state.contexts


def _fields(tokens: list[str]) -> dict[str, str]:
    fields: dict[str, str] = {}
    tail = iter(tokens[3:])
    for option in tail:
        if option not in {"-f", "--raw-field"}:
            return {}
        field = next(tail, "")
        key, separator, value = field.partition("=")
        if not separator or key in fields or key not in {"query", "threadId", "body"}:
            return {}
        if "$(" in value or "`" in value:
            return {}
        fields[key] = value
    return fields


def _bound_thread(fields: dict[str, str]) -> str:
    thread = fields.get("threadId", "")
    if not re.fullmatch(r"PRRT_[A-Za-z0-9_-]+", thread):
        return ""
    query = re.sub(r"\s+", "", fields.get("query", ""))
    resolve = "mutation($threadId:ID!){resolveReviewThread(input:{threadId:$threadId}){thread{id}}}"
    reply = "mutation($threadId:ID!,$body:String!){addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$threadId,body:$body}){comment{id}}}"
    contracts = {resolve: {"query", "threadId"}, reply: {"query", "threadId", "body"}}
    return (
        thread
        if set(fields) == contracts.get(query)
        and ("body" not in fields or fields["body"])
        else ""
    )


def reconciliation_thread(tokens: list[str]) -> str:
    """Return the sole bound thread, or reject unsupported request grammar."""
    if (
        len(tokens) < 3
        or tokens[0].rsplit("/", 1)[-1] != "gh"
        or tokens[1:3] != ["api", "graphql"]
    ):
        return ""
    return _bound_thread(_fields(tokens))


if __name__ == "__main__":
    try:
        thread = reconciliation_thread(shlex.split(sys.argv[1]))
    except (ValueError, IndexError):
        thread = ""
    if thread:
        print(thread)
    raise SystemExit(0 if thread else 1)
