"""PR readiness inspection."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()


def _standalone_coderabbit_quota(entry, pr, head, documentary_paths):
    """Recognize a complete authenticated quota notice with no review prose."""
    return StandaloneCoderabbitQuotaContext(entry, pr, head, documentary_paths).evaluate()


class StandaloneCoderabbitQuotaContext:
    def __init__(self, entry, pr, head, documentary_paths):
        self.entry = entry
        self.pr = pr
        self.head = head
        self.documentary_paths = documentary_paths

    def evaluate(self):
        if (decision := self.verify_provider()) is not _NEXT:
            return decision
        return self.match_notice()

    def verify_provider(self):
        user = self.entry.get('user') or {}
        app = self.entry.get('performed_via_github_app') or {}
        url = str(self.entry.get('html_url') or '')
        if not isinstance(user, dict) or not isinstance(app, dict) or user.get('id') != 136622811 or (user.get('type') != 'Bot') or (user.get('login') != 'coderabbitai[bot]') or (app.get('id') != api.CODERABBIT_CHECK_APP['id']) or (app.get('slug') != api.CODERABBIT_CHECK_APP['slug']) or (not re.fullmatch(re.escape(str(self.pr.get('url'))) + '#issuecomment-[1-9][0-9]*', url)):
            return False
        self.body = api._review_body(self.entry)
        scope = re.search('(?m)^> Reviewing files that changed from the base of the PR and between ([0-9a-f]{40}) and ([0-9a-f]{40})\\.$', self.body)
        files = re.search('(?m)^(?:> \\* `[A-Za-z0-9_./-]+`\\n)+', self.body)
        if not scope or scope[1] != self.pr.get('baseRefOid') or scope[2] != self.head or (not files):
            return False
        paths = re.findall('`([A-Za-z0-9_./-]+)`', files[0])
        if len(paths) != len(set(paths)) or not set(paths) <= set(self.documentary_paths):
            return False
        return _NEXT

    def match_notice(self):
        normalized = api._normalize_standalone_quota(self.body)
        return (
            hashlib.sha256(normalized.encode()).hexdigest()
            == "cd12bc6577051345d8a901a1198e08648b7b19b202ecd1a6de56dfcdb60d5fc2"
        )


def _normalize_standalone_quota(body: str) -> str:
    """Normalize only variable provider fields in the known standalone format."""
    body = "\n".join(line.rstrip(" ") for line in body.splitlines())
    body = re.sub(r"(?m)^(?:> \* `[A-Za-z0-9_./-]+`\n)+", "> SELECTED FILES\n", body)
    body = re.sub(r"(?m)^(> Reviewing files that changed from the base of the PR and between )[0-9a-f]{40} and [0-9a-f]{40}(\.)$", r"\1BASE and HEAD\2", body)
    body = re.sub(r"(?m)^(> \*\*Next included review available in )[0-9]+ minutes?(\.\*\*)$", r"\1MINUTES\2", body)
    body = re.sub(r"(Your )[0-9]+( included PR review attempts over the past 7 days set your current allowance at )[0-9]+ reviews? per hour\.", r"\1COUNT\2LIMIT review per hour.", body)
    body = re.sub(r"(Files selected for processing: )[0-9]+", r"\1COUNT", body)
    uuid = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
    return re.sub(r"(orgId=|Run ID\*\*: `|\"checkboxId\":\")" + uuid, r"\1UUID", body).strip()


def _metadata_verification_matches(source: dict[str, Any], sources: list[dict[str, Any]], pr: dict[str, Any], head_sha: str, review: dict[str, Any]) -> bool:
    """Require the observed verification envelope and its preceding finding."""
    return MetadataVerificationMatchesContext(source, sources, pr, head_sha, review).evaluate()


class MetadataVerificationMatchesContext:
    def __init__(self, source, sources, pr, head_sha, review):
        self.source = source
        self.sources = sources
        self.pr = pr
        self.head_sha = head_sha
        self.review = review

    def evaluate(self):
        if (decision := self.inspect_base()) is not _NEXT:
            return decision
        return self.verify_parents()

    def inspect_base(self):
        base = self.pr.get("baseRefOid")
        if not isinstance(base, str) or not api.SHA_RE.fullmatch(base):
            return False
        body = api._review_body(self.source).strip()
        prefix = "<details>\n<summary>🧩 Analysis chain</summary>\n\n"
        if body.startswith(prefix):
            analysis, separator, body = body.partition("</details>\n\n")
            if not separator or analysis != prefix + "Inspected exact candidate.\n\n":
                return False
        expected = f"`@[A-Za-z0-9-]+` Verified the published PR body\\. The Validation section lists all three exact installed-phase commands with individual \\*\\*pass\\*\\* outcomes\\. It states the wrapper-execution boundary and separates historical results\\.\\n\\nThe head `{re.escape(self.head_sha)}` and base `{re.escape(base)}` identifiers match those you supplied\\. This satisfies the metadata finding\\. Independent review and merge-readiness remain separate gates\\.\\n\\n✅ Review thread resolved\\.\\n\\n_You are interacting with an AI system\\._\\n\\n<!-- This is an auto-generated reply by CodeRabbit -->"
        if not re.fullmatch(expected, body) or type(self.source.get("in_reply_to_id")) is not int:
            return False
        self.parents = [entry for entry in self.sources if entry.get("id") == self.source["in_reply_to_id"]]
        return _NEXT

    def verify_parents(self):
        if len(self.parents) != 1:
            return False
        parent = self.parents[0]
        parent_url = str(self.pr.get('url')) + f"#discussion_r{self.source['in_reply_to_id']}"
        finding = '**Record the exact installed-wheel smoke commands and outcomes.**\n\n'
        parent_time, source_time, review_time = (api._codex_event_time(entry.get('created_at')) for entry in (parent, self.source, self.review))
        if parent_time is None or source_time is None or review_time is None:
            return False
        parent_user, source_user = (parent.get('user'), self.source.get('user'))
        return parent.get('html_url') == parent_url and isinstance(parent_user, dict) and isinstance(source_user, dict) and (parent_user.get('type') == 'Bot') and (type(parent_user.get('id')) is int) and (parent_user['id'] > 0) and (parent_user.get('id') == source_user.get('id')) and (parent_user.get('login') == source_user.get('login')) and (api._review_sha(parent) == self.head_sha) and (finding in api._review_body(parent)) and (parent_time < source_time <= review_time)


def _independent_inspection_report(body: str) -> bool:
    """A clarification cannot use another clarification as its provenance."""
    try:
        disclosure = json.loads(api._coderabbit_reply_statement(body, disclosure_only=True))
    except ValueError:
        return False
    return (isinstance(disclosure, dict) and disclosure.get("source") == ""
            and "The rate-limit notice applied to the separate automated review action." not in body)


def _inspection_provenance_matches(root: Path, pr: dict[str, Any], head_sha: str, review: dict[str, Any], sources: list[dict[str, Any]]) -> bool:
    """Bind supported disclosure provenance before it supplies reviewer quorum."""
    return InspectionProvenanceMatchesContext(root, pr, head_sha, review, sources).evaluate()


class InspectionProvenanceMatchesContext:
    def __init__(self, root, pr, head_sha, review, sources):
        self.root = root
        self.pr = pr
        self.head_sha = head_sha
        self.review = review
        self.sources = sources

    def evaluate(self):
        if (decision := self.read_provenance()) is not _NEXT:
            return decision
        if (decision := self.match_disclosure()) is not _NEXT:
            return decision
        if (decision := self.inspect_history()) is not _NEXT:
            return decision
        return any((entry.get('html_url') == self.link and api._review_login(entry) == 'coderabbitai' and api._independent_inspection_report(api._review_body(entry)) and api._bot_review_is_acceptable({**entry, 'state': 'COMMENTED'}, self.head_sha) and api._inspection_provenance_matches(self.root, self.pr, self.head_sha, entry, []) for entry in self.sources))

    def read_provenance(self):
        body = api._review_body(self.review)
        if api._review_login(self.review) != "coderabbitai" or not api._coderabbit_reply_statement(body):
            return True
        try:
            self.disclosure = json.loads(api._coderabbit_reply_statement(body, disclosure_only=True))
        except ValueError:
            return False
        if self.disclosure == {}:
            return True
        return _NEXT

    def match_disclosure(self):
        if isinstance(self.disclosure, dict) and set(self.disclosure) == {'verification', 'statement'}:
            self.link = self.disclosure['verification']
            if not isinstance(self.link, str) or self.disclosure['statement'] != f'No findings for {self.head_sha}.' or (not re.fullmatch(re.escape(str(self.pr.get('url'))) + '#discussion_r[1-9][0-9]*', self.link)):
                return False
            matches = [entry for entry in self.sources if entry.get('html_url') == self.link]
            if len(matches) != 1:
                return False
            source = matches[0]
            author = source.get('user')
            return isinstance(author, dict) and author.get('type') == 'Bot' and (type(author.get('id')) is int) and (author['id'] > 0) and (api._review_login(source) == 'coderabbitai') and (api._review_sha(source) == self.head_sha) and (type(source.get('id')) is int) and (source['id'] == int(self.link.rsplit('discussion_r', 1)[1])) and api._metadata_verification_matches(source, self.sources, self.pr, self.head_sha, self.review)
        required = {'base', 'prior', 'count', 'source', 'statement'}
        if not isinstance(self.disclosure, dict) or set(self.disclosure) not in (required, required | {'paths'}) or any((not isinstance(value, str) for value in self.disclosure.values())) or (self.disclosure['base'] != self.pr.get('baseRefOid')) or (self.disclosure['statement'] != f'No findings for {self.head_sha}.'):
            return False
        return _NEXT

    def inspect_history(self):
        try:
            records = api.changed_file_records(self.root, self.disclosure['base'], self.head_sha)
        except (api.CommandFailure, ValueError):
            return False
        if self.disclosure['count'] != str(len(records)) or ('paths' in self.disclosure and {record.get('path') for record in records} != set(self.disclosure['paths'].split(','))):
            return False
        if api.run_command(['git', 'merge-base', '--is-ancestor', self.disclosure['prior'], self.head_sha], self.root, check=False).returncode:
            return False
        self.link = self.disclosure['source']
        if not self.link:
            return True
        if not re.fullmatch(re.escape(str(self.pr.get('url'))) + '#issuecomment-[1-9][0-9]*', self.link):
            return False
        return _NEXT
