"""PR readiness reply."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()

_SKIP = object()


def _coderabbit_reply_statement(body: str, *, allow_runtime: bool=True, disclosure_only: bool=False) -> str:
    """Extract only the outer verdict from the known authenticated reply layout."""
    return CoderabbitReplyStatementContext(body, allow_runtime, disclosure_only).evaluate()


class CoderabbitReplyStatementContext:
    def __init__(self, body, allow_runtime, disclosure_only):
        self.body = body
        self.allow_runtime = allow_runtime
        self.disclosure_only = disclosure_only

    def evaluate(self):
        if (decision := self.read_envelope()) is not _NEXT:
            return decision
        if (decision := self.read_evidence()) is not _NEXT:
            return decision
        if (decision := self.read_coverage()) is not _NEXT:
            return decision
        if (decision := self.read_verification()) is not _NEXT:
            return decision
        return self.verdict()

    # Ignore quoted code for service status unless the provider identifies tool output.
    def check_output(self):
        visible = ''.join(('\n' if child.type in {'softbreak', 'hardbreak'} else child.content for child in self.token.children or [] if child.type != 'code_inline'))
        if self.token.type in {'fence', 'code_block'}:
            if (self.output_follows or self.token.info.strip().lower() in {'output', 'stdout', 'stderr'}) and (api._bot_review_has_blocked_response(self.token.content, parsed_reply=True) or api.BOT_OUTPUT_DIAGNOSTIC_RE.search(self.token.content)):
                return ''
            self.output_follows = False
        elif self.token.type == 'inline':
            if api.BOT_REPLY_BLOCKED_RE.fullmatch(visible):
                return ''
            self.output_follows = bool(re.fullmatch('\\s*(?:(?:tool\\s+)?output\\s*:|length\\s+of\\s+output\\s*:\\s*\\d+)\\s*', visible, re.IGNORECASE))
        elif self.token.type in {'html_block', 'hr', 'blockquote_open', 'blockquote_close'}:
            self.output_follows = False
        return _SKIP

    def inspect_analysis(self):
        if (decision := self.enter_analysis()) is not _NEXT:
            return decision
        self.collect_traces()
        return _NEXT

    def inspect_trace(self):
        if self.token.type == 'inline':
            self.read_inline()
        elif self.token.type == 'fence':
            known_trace = re.fullmatch("(?:git diff (?P<base>[0-9a-f]{40}(?:[0-9a-f]{24})?) (?P<head>[0-9a-f]{40}(?:[0-9a-f]{24})?) --stat|gh api repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/comments/[1-9][0-9]*|printf '</details>')", self.token.content.removesuffix('\n'))
            if self.previous_inline != '🏁 Script executed:' or self.token.info not in {'shell', 'bash', 'sh'} or known_trace is None:
                self.analysis_known = False
            else:
                self.analysis_item_seen = True
            if known_trace is not None and known_trace['base']:
                self.diff_traces.append((known_trace['base'], known_trace['head']))
            self.previous_inline = ''
        elif self.token.type not in {'paragraph_open', 'paragraph_close', 'hr'}:
            self.analysis_known = False

    def read_inline(self):
        self.previous_inline = self.token.content
        retry_message = re.fullmatch(
            "(?:Rate limit exceeded|HTTP 401 Unauthorized) errors are retried(?: for [0-9a-f]{40}(?:[0-9a-f]{24})?)?",
            self.previous_inline,
        )
        if (
            self.previous_inline not in {"🏁 Script executed:", "Inspected exact candidate."}
            and (not re.fullmatch("Length of output: [0-9]+", self.previous_inline))
            and (retry_message is None)
        ):
            self.analysis_known = False
        elif self.previous_inline == "Inspected exact candidate." or retry_message is not None:
            self.analysis_item_seen = True

    # Only block tokens can close the disclosure. A quoted closing tag is inert.
    def enter_analysis(self):
        if self.tokens[self.cursor].content.strip() != '<details>\n<summary>🧩 Analysis chain</summary>':
            return ''
        self.analysis_section_seen = True
        self.analysis_known = True
        self.cursor += 1
        self.analysis_start = self.cursor
        while self.cursor < len(self.tokens) and self.tokens[self.cursor].type != 'html_block':
            if any((child.type == 'html_inline' for child in self.tokens[self.cursor].children or [])):
                return ''
            self.cursor += 1
        if self.cursor == len(self.tokens) or self.tokens[self.cursor].level != 0 or self.tokens[self.cursor].content.strip() != '</details>':
            return ''
        return _NEXT

    # Unknown narrative may contain findings even with a positive outer verdict.
    def collect_traces(self):
        self.previous_inline = ""
        for self.token in self.tokens[self.analysis_start : self.cursor]:
            self.inspect_trace()
        self.cursor += 1

    def prepare_body(self):
        self.marker = "<!-- This is an auto-generated reply by CodeRabbit -->"
        self.body = api._coderabbit_reply_body(self.body)
        if not self.body:
            return ""
        if self.allow_runtime and (not api._scope.readiness_repository()):
            return (
                api._reply_statement_in_pinned_runtime(self.body, True)
                if self.disclosure_only
                else api._reply_statement_in_pinned_runtime(self.body)
            )
        if not sys.flags.isolated:
            return ""
        return _NEXT

    def require_parser(self):
        try:
            from importlib.metadata import distribution
            self.distribution = distribution
            import markdown_it
            self.markdown_it = markdown_it
            from markdown_it import MarkdownIt
            self.MarkdownIt = MarkdownIt
            package = self.distribution('markdown-it-py')
            if package.version != '4.3.0' or Path(self.markdown_it.__file__).resolve() != Path(str(package.locate_file('markdown_it/__init__.py'))).resolve():
                return ''
        except (ImportError, ValueError, OSError):
            return ''
        return _NEXT

    def parse_tokens(self):
        self.tokens = self.MarkdownIt("commonmark").parse(self.body)
        self.output_follows = False
        for self.token in self.tokens:
            decision = self.check_output()
            if decision is not _SKIP:
                return decision
        return _NEXT

    def consume_tip(self):
        if not self.tokens or self.tokens[0].type != 'html_block' or self.tokens[0].content.strip() != self.marker:
            return ''
        self.cursor = 1
        tip = self.tokens[self.cursor:self.cursor + 5]
        if tip and tip[0].type == 'blockquote_open':
            if [token.type for token in tip] != ['blockquote_open', 'paragraph_open', 'inline', 'paragraph_close', 'blockquote_close'] or tip[2].content != '[!TIP]\nFor best results, initiate chat on the files or code changes.':
                return ''
            self.cursor += 5
        return _NEXT

    def consume_mention(self):
        self.paragraph = [("paragraph_open", 0), ("inline", 1), ("paragraph_close", 0)]
        self.mention = "(?:`@[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})`|@[A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))"
        self.mention_seen = False
        if [
            (token.type, token.level) for token in self.tokens[self.cursor : self.cursor + 3]
        ] == self.paragraph and re.fullmatch(self.mention, self.tokens[self.cursor + 1].content):
            self.cursor += 3
            self.mention_seen = True
        self.analysis_known = False
        self.analysis_section_seen = False
        self.analysis_item_seen = False
        self.diff_traces: list[tuple[str, str]] = []

    def consume_analysis(self):
        if self.cursor < len(self.tokens) and self.tokens[self.cursor].type == "html_block":
            if (decision := self.inspect_analysis()) is not _NEXT:
                return decision
        return _NEXT

    # The decorative mention can also follow the analysis.
    def consume_tail(self):
        self.tail = self.tokens[self.cursor :]
        if [(token.type, token.level) for token in self.tail[:3]] == self.paragraph and re.fullmatch(
            self.mention, self.tail[1].content
        ):
            if self.mention_seen:
                return ""
            self.tail = self.tail[3:]
            self.mention_seen = True
        return _NEXT

    # Accept only the complete learning envelope so hidden prose cannot clear a review.
    def strip_metadata(self):
        self.metadata = 'Learnt from: [A-Za-z0-9][A-Za-z0-9-]{0,38}\\nURL: https://github\\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*\\n\\nTimestamp: [0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]+)?Z\\nLearning: [^\\r\\n]+\\n'
        used = self.tail[-4:]
        if len(used) == 4 and used[1].type == 'html_block' and (used[1].content.strip() == '<details>\n<summary>🧠 Learnings used</summary>'):
            if [(token.type, token.level) for token in used] != [('hr', 0), ('html_block', 0), ('fence', 0), ('html_block', 0)] or used[2].info or used[3].content.strip() != '</details>' or (not re.fullmatch(self.metadata, used[2].content)):
                return ''
            self.tail = self.tail[:-4]
        return _NEXT

    def strip_appendix(self):
        appendix = self.tail[-9:]
        if len(appendix) == 9 and appendix[1].type == 'html_block' and (appendix[1].content.strip() == '<details>\n<summary>✏️ Learnings added</summary>'):
            note = 'Note: Learnings are effective only in the context of similar code segments. To apply general coding guidelines, please configure [review instructions](https://docs.coderabbit.ai/guides/review-instructions). You can manage existing learnings in the [app](https://app.coderabbit.ai/learnings).'
            if [(token.type, token.level) for token in appendix] != [('hr', 0), ('html_block', 0), ('fence', 0), ('blockquote_open', 0), ('paragraph_open', 1), ('inline', 2), ('paragraph_close', 1), ('blockquote_close', 0), ('html_block', 0)] or appendix[2].info or appendix[5].content != note or (appendix[8].content.strip() != '</details>') or (not re.fullmatch(self.metadata, appendix[2].content)):
                return ''
            self.tail = self.tail[:-9]
        return _NEXT

    def read_disclosure(self):
        source_disclosure = api._source_inspection_disclosure(self.tail) or api._completed_source_verdict(
            self.tail
        )
        if self.analysis_section_seen and (not self.analysis_known or not self.analysis_item_seen):
            return ""
        self.disclosure = {key: value for key, value in source_disclosure.items() if key != "statement"}
        if source_disclosure:
            self.tail = self.MarkdownIt("commonmark").parse(
                source_disclosure["statement"] + "\n\n_You are interacting with an AI system._"
            )
        return _NEXT

    def read_static_report(self):
        if len(self.tail) == 18 and [(token.type, token.level) for token in self.tail] == self.paragraph * 6 and re.fullmatch(self.mention + ' Independent static inspection completed, as reported in \\[the referenced comment\\]\\(https://github\\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*#issuecomment-[1-9][0-9]*\\)\\. No actionable findings remained from that inspection\\.', self.tail[1].content):
            if not re.fullmatch('The completed inspection covered all [1-9][0-9]* changed files against base `[0-9a-f]{40}(?:[0-9a-f]{24})?`, including repairs since `[0-9a-f]{40}(?:[0-9a-f]{24})?`\\. `git diff --check` passed\\. GitHub reported the requested head and base at the end of inspection\\.', self.tail[7].content) or self.tail[10].content != '**Evidence limits:** I did not execute repository code or tests. The verdict does not establish hosted-check success, runtime correctness, or merge readiness.' or self.tail[13].content != 'This reply clarifies the prior evidence. I did not repeat inspection, enable paid services, change source, approve, merge, or resolve threads.':
                return ''
            self.revisions = re.findall('`([0-9a-f]{40}(?:[0-9a-f]{24})?)`', self.tail[7].content)
            self.count = re.search('all ([1-9][0-9]*) changed files', self.tail[7].content)
            link = re.search('\\[the referenced comment\\]\\(([^)]+)\\)', self.tail[1].content)
            if self.count is None or link is None:
                return ''
            self.disclosure = {'base': self.revisions[0], 'prior': self.revisions[1], 'count': self.count[1], 'source': link[1]}
            self.tail = self.tail[3:6] + self.tail[-3:]
        return _NEXT

    # The outer verdict alone can clear the review. This disclosure only explains coverage.
    def read_coverage(self):
        if len(self.tail) == 18 and [(token.type, token.level) for token in self.tail] == self.paragraph * 6:
            provenance = 'I completed independent static inspection of all [1-9][0-9]* changed files against base `[0-9a-f]{40}(?:[0-9a-f]{24})?`\\. I also inspected the repairs since `[0-9a-f]{40}(?:[0-9a-f]{24})?`\\.'
            coverage = 'The inspection covered duplication detection, reserved-definition counts, baseline handling, fixture isolation, validation wiring, inspection receipts, authenticated request reuse, and Codex completion evidence. `git diff --check` passed. GitHub still reported the requested head and base after inspection.'
            limits = '**Inspection limits:** I did not execute repository code or tests. This verdict does not establish hosted-check success, runtime correctness, or merge readiness.'
            authority = 'I used read-only inspection. I did not enable paid services, change source, approve, merge, or resolve threads.'
            if not re.fullmatch(provenance, self.tail[4].content) or self.tail[7].content != coverage or self.tail[10].content != limits or (self.tail[13].content != authority):
                return ''
            self.revisions = re.findall('`([0-9a-f]{40}(?:[0-9a-f]{24})?)`', self.tail[4].content)
            self.count = re.search('all ([1-9][0-9]*) changed files', self.tail[4].content)
            if self.count is None:
                return ''
            self.disclosure = {'base': self.revisions[0], 'prior': self.revisions[1], 'count': self.count[1], 'source': ''}
            self.tail = self.tail[:3] + self.tail[-3:]
        return _NEXT

    def read_verification(self):
        if len(self.tail) == 12 and [(token.type, token.level) for token in self.tail[:12]] == self.paragraph * 4:
            verification = re.fullmatch('The completed review’s only actionable finding concerned installed-wheel validation evidence\\. \\[The subsequent verification\\]\\((https://github\\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*#discussion_r[1-9][0-9]*)\\) confirmed that the published PR body satisfied that finding\\.', self.tail[4].content)
            if verification is None or not self.analysis_section_seen or self.tail[7].content != 'This clarifies the existing inspection record. It does not grant approval or establish merge readiness.':
                return ''
            self.disclosure = {'verification': verification[1]}
            self.tail = self.tail[:3] + self.tail[9:]
        return _NEXT

    def verdict(self):
        if not self.analysis_section_seen and (not self.disclosure) and (not self.mention_seen):
            return ''
        if [(token.type, token.level) for token in self.tail] != [('paragraph_open', 0), ('inline', 1), ('paragraph_close', 0), ('paragraph_open', 0), ('inline', 1), ('paragraph_close', 0)] or self.tail[4].content != '_You are interacting with an AI system._':
            return ''
        if self.mention_seen and re.match('^' + self.mention + '\\s+', self.tail[1].content):
            return ''
        statement = re.sub('^' + self.mention + '\\s+', '', self.tail[1].content)
        if any((base != self.disclosure.get('base') or not api._bot_review_has_explicit_no_findings(statement, head, full_head=True) for base, head in self.diff_traces)):
            return ''
        if self.disclosure_only:
            return json.dumps({**self.disclosure, 'statement': statement} if self.disclosure else {})
        return statement

    def read_envelope(self):
        if (decision := self.prepare_body()) is not _NEXT:
            return decision
        if (decision := self.require_parser()) is not _NEXT:
            return decision
        if (decision := self.parse_tokens()) is not _NEXT:
            return decision
        if (decision := self.consume_tip()) is not _NEXT:
            return decision
        self.consume_mention()
        if (decision := self.consume_analysis()) is not _NEXT:
            return decision
        return _NEXT

    def read_evidence(self):
        if (decision := self.consume_tail()) is not _NEXT:
            return decision
        if len(self.tail) >= 10 and [(token.type, token.level) for token in self.tail[-7:-4]] == [('hr', 0), ('html_block', 0), ('fence', 0)] and (self.tail[-4].type == 'html_block') and (self.tail[-6].content.strip() == '<details>\n<summary>🧠 Learnings used</summary>') and (self.tail[-4].content.strip() == '</details>') and ([(token.type, token.level) for token in self.tail[-3:]] == self.paragraph) and (self.tail[-2].content == '_You are interacting with an AI system._'):
            self.tail = self.tail[:-7] + self.tail[-3:] + self.tail[-7:-3]
        if (decision := self.strip_metadata()) is not _NEXT:
            return decision
        if (decision := self.strip_appendix()) is not _NEXT:
            return decision
        if (decision := self.read_disclosure()) is not _NEXT:
            return decision
        if (decision := self.read_static_report()) is not _NEXT:
            return decision
        return _NEXT
