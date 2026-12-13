"""PR readiness review identity."""

from __future__ import annotations

import json
import re
import signal
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()


def _review_login(review: dict[str, Any]) -> str:
    author = review.get("author") or review.get("user")
    if isinstance(author, dict):
        return str(author.get("login") or "").removesuffix("[bot]")
    return ""


def _human_review_login(review: dict[str, Any]) -> str | None:
    """Require REST User metadata; account operation remains a host trust boundary."""
    user = review.get("user")
    if not isinstance(user, dict) or user.get("type") != "User":
        return None
    login = user.get("login")
    if (not isinstance(login, str)
            or len(login) > 39
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*(?:_[A-Za-z0-9]{3,8})?", login)
            or login.casefold() in api.BOT_REVIEWERS):
        return None
    return login


def _review_sha(review: dict[str, Any]) -> str | None:
    commit = review.get("commit")
    value = commit.get("oid") if isinstance(commit, dict) else commit
    value = value or review.get("commitOid") or review.get("commitOID") or review.get("commit_id")
    return str(value) if value else None


def _review_submitted_at(review: dict[str, Any]) -> str:
    return str(review.get("submittedAt") or "")


def _review_body(review: dict[str, Any]) -> str:
    return str(review.get("body") or "")


def _body_has_current_head(body: str, head_sha: str) -> bool:
    """Require a full or conventional abbreviated current-head binding."""
    if not head_sha:
        return False
    current_head = head_sha.lower()
    if current_head in body.lower():
        return True
    return any(current_head.startswith(token.lower()) for token in api.EXPLICIT_SHA_BINDING_RE.findall(body))


def _body_has_other_head(body: str, head_sha: str) -> bool:
    """Detect an explicit SHA binding that belongs to another commit."""
    current_head = head_sha.lower()
    return any(not current_head.startswith(token.lower()) for token in api.EXPLICIT_SHA_BINDING_RE.findall(body))


def _bot_review_has_explicit_no_findings(body: str, head_sha: str, *, full_head: bool = False) -> bool:
    """Parse a complete clearance statement, not a phrase in arbitrary prose."""
    statement = re.fullmatch(
        r"\s*No\s+(?:actionable\s+)?(?:comments?|findings?)"
        r"(?:\s+(?:were\s+)?(?:generated|found|posted))?\s+for\s+"
        r"(?:(?:commit|head|sha)\s*[:=]?\s*)?`?([0-9a-f]{7,64})`?[.!]?\s*",
        body, re.IGNORECASE,
    )
    return bool(statement and (head_sha.lower() == statement[1].lower() if full_head
                               else head_sha.lower().startswith(statement[1].lower())))


@lru_cache(maxsize=128)
def _reply_statement_in_pinned_runtime(body: str, disclosure_only: bool=False) -> str:
    """Use the existing offline parser runtime without changing the caller's Python."""
    return ReplyStatementInPinnedRuntimeContext(body, disclosure_only).evaluate()


class ReplyStatementInPinnedRuntimeContext:
    def __init__(self, body, disclosure_only):
        self.body = body
        self.disclosure_only = disclosure_only

    def evaluate(self):
        self.script = Path(api.__file__).resolve()
        self.child = "import importlib.util,json,sys; sys.path.insert(0,str(__import__('pathlib').Path(sys.argv[1]).resolve().parent)); spec=importlib.util.spec_from_file_location('readiness',sys.argv[1]); module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module); print(json.dumps(module._coderabbit_reply_statement(sys.stdin.read(),allow_runtime=False,disclosure_only=sys.argv[2]=='1')))"
        try:
            if (decision := self.invoke_parser()) is not _NEXT:
                return decision
        except (OSError, api.subprocess.TimeoutExpired, ValueError):
            return ""
        return self.statement if isinstance(self.statement, str) else ""

    def invoke_parser(self):
        self.prepare_environment()
        if (decision := self.run_isolated()) is not _NEXT:
            return decision
        return _NEXT

    def prepare_environment(self):
        self.env = {
            key: value
            for key, value in api.os.environ.items()
            if key not in {"PYTHONPATH", "PYTHONHOME", "BASH_ENV", "ENV"}
        }
        self.env.update(UV_OFFLINE="1", UV_NO_CONFIG="1", UV_NO_PROJECT="1")

    def run_isolated(self):
        with tempfile.TemporaryDirectory(prefix='configs-review-parser-') as directory, api.subprocess.Popen(['bash', str(self.script.with_name('codex-validation-python-uv.sh')), '-I', '-c', self.child, str(self.script), '1' if self.disclosure_only else '0'], stdin=api.subprocess.PIPE, stdout=api.subprocess.PIPE, stderr=api.subprocess.PIPE, text=True, env=self.env, cwd=directory, start_new_session=True) as process:
            try:
                stdout, _ = process.communicate(self.body, timeout=api.REPLY_TIMEOUT)
            except api.subprocess.TimeoutExpired:
                try:
                    api.os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.communicate(timeout=5)
                return ''
            if process.returncode:
                return ''
        self.statement = json.loads(stdout)
        return _NEXT


def _coderabbit_reply_body(body: str) -> str:
    """Normalise only the two fixed provider header orders."""
    marker = "<!-- This is an auto-generated reply by CodeRabbit -->"
    if len(body) > 65536:
        return ""
    tip_prefix = "> [!TIP]\n> For best results, initiate chat on the files or code changes.\n\n"
    if body.startswith(tip_prefix + marker + "\n"):
        # The provider emits both header orders. Parse the same fixed layout
        # after moving only its complete leading tip behind the reply marker.
        body = marker + "\n\n" + tip_prefix + body[len(tip_prefix + marker):].lstrip("\n")
    return body if body.startswith(marker) else ""


def _completed_source_verdict(tokens: list[Any]) -> dict[str, str]:
    """Read the fixed completion clarification, never an attached failed action."""
    return CompletedSourceVerdictContext(tokens).evaluate()


class CompletedSourceVerdictContext:
    def __init__(self, tokens):
        self.tokens = tokens

    def evaluate(self):
        if (decision := self.parse_markdown()) is not _NEXT:
            return decision
        return self.match_shape()

    def shape(self, items: list[Any]) -> list[tuple[Any, ...]]:
        return [(token.type, token.level, token.content, token.markup) for token in items]

    def parse_markdown(self):
        from markdown_it import MarkdownIt
        self.MarkdownIt = MarkdownIt
        inline = [token.content for token in self.tokens if token.type == 'inline']
        words = ('one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'eleven', 'twelve', 'thirteen', 'fourteen', 'fifteen')
        if len(inline) != 6:
            return {}
        intro = re.fullmatch('`@[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})` Independent source inspection completed for `([0-9a-f]{40}(?:[0-9a-f]{24})?)`\\. The prior inspection covered all (' + '|'.join(words) + ') changed files against base `([0-9a-f]{40}(?:[0-9a-f]{24})?)`\\. It reported no remaining findings\\.', inline[0])
        if not intro:
            return {}
        self.head, self.count, self.base = (intro[1], str(words.index(intro[2]) + 1), intro[3])
        self.statement = f'No findings for {self.head}.'
        self.expected = self.MarkdownIt('commonmark').parse(f'{inline[0]}\n\n{self.statement}\n\nThe rate-limit notice applied to the separate automated review action. It did not invalidate the completed source inspection.\n\nThe inspection did not execute repository code or tests. It does not establish hosted-check success, runtime correctness, or merge readiness.\n\nI did not repeat inspection, enable paid services, change source, approve, merge, or resolve threads.\n\n_You are interacting with an AI system._')
        return _NEXT

    def match_shape(self):
        if self.shape(self.tokens) != self.shape(self.expected):
            return {}
        return {
            "base": self.base,
            "prior": self.head,
            "count": self.count,
            "source": "",
            "statement": self.statement,
        }


def _source_inspection_disclosure(tokens: list[Any]) -> dict[str, str]:
    """Recognise complete two-file source reports, not arbitrary positive prose."""
    return SourceInspectionDisclosureContext(tokens).evaluate()


class SourceInspectionDisclosureContext:
    def __init__(self, tokens):
        self.tokens = tokens

    def evaluate(self):
        if (decision := self.parse_disclosure()) is not _NEXT:
            return decision
        return self.read_source()

    def shape(self, items: list[Any]) -> list[tuple[Any, ...]]:
        return [(token.type, token.level, token.content, token.markup) for token in items]

    def parse_disclosure(self):
        from markdown_it import MarkdownIt
        self.MarkdownIt = MarkdownIt
        self.inline = [token.content for token in self.tokens if token.type == 'inline']
        if len(self.inline) < 2:
            return {}
        verdict = re.fullmatch('No findings for ([0-9a-f]{40}(?:[0-9a-f]{24})?)\\.', self.inline[1])
        intro = re.fullmatch('(`@[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})`) Independent source inspection completed(?: for the current PR diff\\.|, as recorded in \\[the referenced comment\\]\\((https://github\\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*#issuecomment-[1-9][0-9]*)\\)\\. That inspection reported no remaining source findings\\.)', self.inline[0])
        bases = [match[1] for text in self.inline if (match := re.fullmatch('Inspected both changed files against base `([0-9a-f]{40}(?:[0-9a-f]{24})?)`\\.', text))]
        if not verdict or not intro or len(bases) != 1:
            return {}
        self.head, self.base, self.source = (verdict[1], bases[0], intro[2] or '')
        return _NEXT

    def read_source(self):
        if self.source:
            evidence = '**Recorded inspection evidence**\n- Confirmed that the PR head and local checkout matched the requested commit.\n- Inspected both changed files against base `{base}`.\n- Parsed the memory configuration and checked its values against JSC-511 and the checked-in schema.\n- Inspected launcher override preservation, runtime isolation, hook trust checks, required-mode failures, canonical policy comparison, and Desktop-owned plugin preservation.\n- Reported successful hosted results for `config-governance` and `ci/circleci: test`.\n\n**Evidence limits**\nThe inspection did not independently execute repository checks or the Desktop launcher. Workstation runtime agreement and required-mode execution remain author-provided evidence. Memory model availability and execution quality were not independently tested. These are validation limits, not identified source defects.\n\nThis clarification read only the referenced comment. I did not repeat inspection, enable services, change source, approve, merge, or resolve threads.'
        else:
            evidence = '**Inspection evidence**\n- Confirmed the PR head and local checkout match the requested commit.\n- Inspected both changed files against base `{base}`.\n- Parsed `codex/config.toml`. The memory values match JSC-511 and the checked-in schema.\n- Verified that the launcher change preserves `CODEX_VALIDATION_CODEX_BIN`, runtime isolation, hook trust checks, and required-mode failures.\n- Inspected the existing canonical policy comparison and Desktop-owned plugin preservation code.\n\n**Validation limits**\nI did not execute repository code or the Desktop launcher. Actual workstation runtime agreement and required-mode execution remain author-provided evidence. Memory model availability and execution quality were not independently tested.\n\nCurrent hosted results report success for `config-governance` and `ci/circleci: test`. These results supersede the earlier reported timeout and failure.\n\nI did not change source, enable services, approve, merge, or resolve threads.\n\n[full_review]'
        statement = f'No findings for {self.head}.'
        expected = self.MarkdownIt('commonmark').parse(f'{self.inline[0]}\n\n{statement}\n\n{evidence.format(base=self.base)}\n\n_You are interacting with an AI system._')
        if self.shape(self.tokens) != self.shape(expected):
            return {}
        return {'base': self.base, 'prior': self.head, 'count': '2', 'source': self.source, 'statement': statement, 'paths': 'codex/config.toml,codex/scripts/validate-codex-hooks.sh'}
