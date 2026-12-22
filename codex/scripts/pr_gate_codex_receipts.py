"""PR readiness codex receipts."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()


def _codex_reactions(root: Path, slug: str, number: int) -> tuple[list[dict[str, Any]], str | None]:
    result = api.run_command(['gh', 'api', f'repos/{slug}/issues/{number}/reactions', '--paginate', '--slurp'], root, check=False)
    if result.returncode:
        return ([], 'Codex reaction inventory is unavailable')
    try:
        pages = json.loads(result.stdout)
        if not isinstance(pages, list) or not pages or any((not isinstance(page, list) for page in pages)):
            raise ValueError('expected paginated reaction arrays')
        reactions = [entry for page in pages for entry in page]
        if any((not isinstance(entry, dict) or type(entry.get('id')) is not int or entry['id'] <= 0 or (not isinstance(entry.get('user'), dict)) or (not isinstance(entry.get('content'), str)) or (api._codex_event_time(entry.get('created_at')) is None) for entry in reactions)):
            raise ValueError('invalid reaction identity or time')
        return (reactions, None)
    except (ValueError, TypeError):
        return ([], 'Codex reaction inventory is malformed')


def _codex_matching_reaction(entry: dict[str, Any], completed: str, reactions: list[dict[str, Any]]) -> dict[str, Any] | None:
    completion_time = api._codex_event_time(completed)
    created = api._codex_event_time(entry.get("created_at"))
    updated = api._codex_event_time(entry.get("updated_at"))
    if completion_time is None or created is None or created > completion_time or updated is None or not -1 <= (updated - completion_time).total_seconds() <= 3:
        return None
    for reaction in reactions:
        reacted = api._codex_event_time(reaction.get("created_at"))
        if (api._codex_service_user(reaction) and reaction["user"]["id"] == entry["user"]["id"]
            and reaction.get("content") == "+1"
            and reacted is not None and 0 <= (reacted - completion_time).total_seconds() <= 300):
            return reaction
    return None


def _codex_completion_snapshot(root: Path, pr: dict[str, Any], inline: list[dict[str, Any]], entries: list[dict[str, Any]], reactions: list[dict[str, Any]] | None, slug: str) -> tuple[bool, str | None]:
    return CodexCompletionSnapshotContext(root, pr, inline, entries, reactions, slug).evaluate()


class CodexCompletionSnapshotContext:
    def __init__(self, root, pr, inline, entries, reactions, slug):
        self.root = root
        self.pr = pr
        self.inline = inline
        self.entries = entries
        self.reactions = reactions
        self.slug = slug

    def evaluate(self):
        if (decision := self.refresh_pull()) is not _NEXT:
            return decision
        return self.check_snapshot()

    def refresh_pull(self):
        fresh, self.error = api.gh_pr(self.root, number=self.pr['number'])
        if self.error or fresh is None or any((fresh.get(key) != self.pr.get(key) for key in ('number', 'url', 'state', 'isDraft', 'headRefName', 'headRefOid', 'baseRefName', 'baseRefOid', 'reviewDecision', 'reviews'))):
            return (False, 'Codex completion PR identity, head or review inventory changed during verification')
        fresh_entries, self.error = api.issue_comments(self.root, self.pr['number'])
        if self.error or fresh_entries != self.entries:
            return (False, 'Codex completion comment inventory changed during verification')
        fresh_inline, self.error = api.review_comments(self.root, self.pr['number'])
        if self.error or fresh_inline != self.inline:
            return (False, 'Codex completion finding inventory changed during verification')
        if self.reactions is None:
            return (True, None)
        self.fresh_reactions, self.error = api._codex_reactions(self.root, self.slug, self.pr['number'])
        return _NEXT

    def check_snapshot(self):
        if self.error:
            return (False, None)
        if self.fresh_reactions != self.reactions:
            return (False, "Codex completion reaction inventory changed during verification")
        return (True, None)


def _codex_receipts_unedited(root: Path, receipts: list[dict[str, Any]]) -> bool:
    """Verify exact REST sources against GitHub's independent edit inventory."""
    return CodexReceiptsUneditedContext(root, receipts).evaluate()


class CodexReceiptsUneditedContext:
    def __init__(self, root, receipts):
        self.root = root
        self.receipts = receipts

    def evaluate(self):
        if (decision := self.fetch_receipts()) is not _NEXT:
            return decision
        return self.read_receipts()

    def fetch_receipts(self):
        ids = [entry.get('node_id') for entry in self.receipts]
        if len(ids) != 2 or any((not isinstance(value, str) or not value or len(value) > 256 for value in ids)) or len(set(ids)) != 2:
            return False
        query = 'query($ids:[ID!]!){nodes(ids:$ids){... on IssueComment{id url body createdAt updatedAt lastEditedAt includesCreatedEdit userContentEdits(first:1){totalCount}}}}'
        command = ['gh', 'api', 'graphql', '-f', 'query=' + query]
        for node_id in ids:
            command.extend(['-f', 'ids[]=' + node_id])
        self.result = api.run_command(command, self.root, check=False)
        if self.result.returncode:
            return False
        return _NEXT

    def read_receipts(self):
        try:
            payload = json.loads(self.result.stdout)
            if not isinstance(payload, dict) or payload.get('errors'):
                return False
            nodes = payload['data']['nodes']
            if not isinstance(nodes, list) or len(nodes) != len(self.receipts):
                return False
            for node, receipt in zip(nodes, self.receipts, strict=True):
                if not isinstance(node, dict) or not {'id', 'url', 'body', 'createdAt', 'updatedAt', 'lastEditedAt', 'includesCreatedEdit', 'userContentEdits'} <= set(node) or node['id'] != receipt.get('node_id') or (node['url'] != receipt.get('html_url')) or (node['body'] != receipt.get('body')) or (node['createdAt'] != receipt.get('created_at')) or (node['updatedAt'] != receipt.get('updated_at')) or (node['lastEditedAt'] is not None) or (node['includesCreatedEdit'] is not False) or (not isinstance(node['userContentEdits'], dict)) or (type(node['userContentEdits'].get('totalCount')) is not int) or (node['userContentEdits']['totalCount'] != 0):
                    return False
            return True
        except (ValueError, TypeError, KeyError):
            return False


def _codex_consistent_author(entry: dict[str, Any]) -> bool:
    """Reject a second, conflicting actor representation on REST evidence."""
    author, user = entry.get("author"), entry.get("user")
    return author is None or (isinstance(author, dict) and isinstance(user, dict)
                              and type(author.get("id")) is int
                              and all(author.get(key) == user.get(key) for key in ("id", "login", "type")))


def _codex_correlated_receipts(root: Path, pr: dict[str, Any], head: str, summary: dict[str, Any], entries: list[dict[str, Any]]) -> dict[str, str] | None:
    """Corroborate unset finding flags with both native provider reports."""
    return CodexCorrelatedReceiptsContext(root, pr, head, summary, entries).evaluate()


class CodexCorrelatedReceiptsContext:
    def __init__(self, root, pr, head, summary, entries):
        self.root = root
        self.pr = pr
        self.head = head
        self.summary = summary
        self.entries = entries

    def evaluate(self):
        if (decision := self.read_summary()) is not _NEXT:
            return decision
        if (decision := self.correlate_time()) is not _NEXT:
            return decision
        if (decision := self.group_entries()) is not _NEXT:
            return decision
        if (decision := self.verify_groups()) is not _NEXT:
            return decision
        return self.bind_receipts()

    def independent_code_state(self):
        """An explicit clean code result can stand alone when no receipt is being joined."""
        if self.read_summary() is not _NEXT or self.correlate_time() is not _NEXT:
            return False
        if self.group_entries() is not _NEXT or any(self.matches.values()):
            return False
        code = self.state['code_review']
        security = self.state['security_review']
        return (code['commit_sha'] == self.head and code['has_any_findings'] is False
                and code['has_unresolved_findings'] is False and security['commit_sha'] == self.head
                and security['has_any_findings'] is None and security['has_unresolved_findings'] is None)

    def read_summary(self):
        body = api._codex_receipt_body(api._review_body(self.summary))
        self.completion = api._codex_code_completion(body, corroborated_receipts=True)
        marker = re.search('<!-- codex-review-state:v1 ([^\\n]*?) -->', body)
        self.security_row = re.search('\\| 🔒 \\*\\*Security Review\\*\\* \\| ✅ \\*\\*Completed\\*\\* <relative-time datetime="([^"]+)">\\1</relative-time>', body)
        self.app = self.summary.get('performed_via_github_app')
        if self.completion is None or marker is None or self.security_row is None or (not api._codex_service_user(self.summary)) or (not api._codex_consistent_author(self.summary)) or (self.summary['user'].get('type') != 'Bot') or (not isinstance(self.app, dict)) or (type(self.app.get('id')) is not int) or (self.app.get('id') != 1144995) or (self.app.get('slug') != 'chatgpt-codex-connector'):
            return None
        try:
            self.state = json.loads(marker[1], object_pairs_hook=api._unique_provider_object)
            if not any(row['has_any_findings'] is None and row['has_unresolved_findings'] is None for row in self.state.values()):
                return None
        except (ValueError, TypeError, KeyError, RecursionError):
            return None
        return _NEXT

    def correlate_time(self):
        self.code_time = api._codex_event_time(self.completion[1])
        self.security_time = api._codex_event_time(self.security_row[1])
        created = api._codex_event_time(self.summary.get("created_at"))
        updated = api._codex_event_time(self.summary.get("updated_at"))
        if not self.code_time or not self.security_time or (not created) or (not updated):
            return None
        self.first, last = sorted((self.code_time, self.security_time))
        if self.first == last or created > self.first or (not -1 <= (updated - last).total_seconds() <= 3):
            return None
        self.prefix = str(self.pr.get("url") or "") + "#issuecomment-"
        self.matches: dict[str, list[dict[str, Any]]] = {"code": [], "security": []}
        return _NEXT

    # Only the validated summary may be edited near the final completion.
    def group_entries(self):
        for self.entry in self.entries:
            if not isinstance(self.entry, dict):
                return None
            if self.entry is self.summary:
                continue
            receipt_created = api._codex_event_time(self.entry.get('created_at'))
            receipt_updated = api._codex_event_time(self.entry.get('updated_at'))
            if receipt_created is None or receipt_updated is None or receipt_updated < receipt_created:
                return None
            for self.name, completed_at in (('code', self.code_time), ('security', self.security_time)):
                if any((-3 <= (event - completed_at).total_seconds() <= 3 for event in (receipt_created, receipt_updated))):
                    self.matches[self.name].append(self.entry)
        return _NEXT

    def verify_groups(self):
        if any((len(group) != 1 for group in self.matches.values())) or self.matches['code'][0] is self.matches['security'][0]:
            return None
        for self.name in ('code', 'security'):
            self.entry = self.matches[self.name][0]
            provider = self.entry.get('performed_via_github_app')
            if not api._codex_service_user(self.entry) or not api._codex_consistent_author(self.entry) or self.entry['user'].get('type') != 'Bot' or (self.entry['user']['id'] != self.summary['user']['id']) or (not isinstance(provider, dict)) or (type(provider.get('id')) is not int) or (provider.get('id') != self.app['id']) or (provider.get('slug') != self.app['slug']) or (type(self.entry.get('id')) is not int) or (self.entry['id'] <= 0) or (self.entry.get('html_url') != self.prefix + str(self.entry['id'])) or (api._codex_event_time(self.entry.get('updated_at')) != api._codex_event_time(self.entry.get('created_at'))):
                return None
            receipt_body = api._review_body(self.entry)
            if not self.valid_report(receipt_body):
                return None
        return _NEXT

    def valid_report(self, receipt_body):
        hashes = re.findall('\\*\\*Reviewed commit:\\*\\* `([0-9a-f]{7,64})`', receipt_body)
        if len(hashes) != 1 or not self.head.startswith(hashes[0]) or api.git(self.root, 'rev-parse', f'--disambiguate={hashes[0]}', check=False).splitlines() != [self.head]:
            return False
        if self.name == 'code':
            return api._codex_no_findings_report(receipt_body, self.head)
        trigger = api._codex_security_report(receipt_body)
        if trigger == 'manual':
            row = ' '.join(self.security_row.string[self.security_row.end():].split())
            match = re.match(r'\| `([0-9a-f]{7,40}|[0-9a-f]{64})` \| Manual request \|', row)
            return match is not None and self.head.startswith(match[1])
        return trigger == 'automatic'

    def bind_receipts(self):
        if self.matches["code"][0]["id"] == self.matches["security"][0]["id"] or not api._codex_receipts_unedited(
            self.root, [self.matches["code"][0], self.matches["security"][0]]
        ):
            return None
        return {
            "code_receipt_url": self.matches["code"][0]["html_url"],
            "security_receipt_url": self.matches["security"][0]["html_url"],
            "security_completed_at": self.security_row[1],
            "clearance_at": self.completion[1] if self.code_time == self.first else self.security_row[1],
        }


def codex_completion_review(root: Path, pr: dict[str, Any], head: str, inline: list[dict[str, Any]], entries: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, str | None]:
    """Join live provider completion and reaction; never accept a bare thumb."""
    return CodexCompletionReviewContext(root, pr, head, inline, entries).evaluate()


class CodexCompletionReviewContext:
    def __init__(self, root, pr, head, inline, entries):
        self.root = root
        self.pr = pr
        self.head = head
        self.inline = inline
        self.entries = entries

    def evaluate(self):
        if (decision := self.find_candidate()) is not _NEXT:
            return decision
        if (decision := self.verify_identity()) is not _NEXT:
            return decision
        if (decision := self.verify_security()) is not _NEXT:
            return decision
        if (decision := self.verify_state()) is not _NEXT:
            return decision
        return self.join_receipts()

    def find_candidate(self):
        candidates = []
        for self.entry in self.entries:
            if not api._codex_service_user(self.entry):
                continue
            if api._codex_code_completion(api._codex_receipt_body(api._review_body(self.entry))):
                candidates.append((self.entry, None, False))
            elif (paired := api._codex_correlated_receipts(self.root, self.pr, self.head, self.entry, self.entries)):
                candidates.append((self.entry, paired, True))
            elif CodexCorrelatedReceiptsContext(self.root, self.pr, self.head, self.entry, [*self.entries, *self.inline]).independent_code_state():
                candidates.append((self.entry, None, True))
        if len(candidates) != 1:
            return (None, None)
        self.entry, self.receipt_pair, self.allow_unknown = candidates[0]
        return _NEXT

    def verify_identity(self):
        self.report_body = api._codex_receipt_body(api._review_body(self.entry))
        self.completion = api._codex_code_completion(self.report_body, corroborated_receipts=self.allow_unknown)
        if self.completion is None:
            return (None, 'Codex completion layout changed during parsing')
        prefix, self.completed = self.completion
        if not self.head.startswith(prefix) or self.pr.get('headRefOid') != self.head or type(self.entry.get('id')) is not int or (self.entry['id'] <= 0) or (api._review_login(self.entry) == api._review_login({'user': self.pr.get('author')})):
            return (None, None)
        if api.git(self.root, 'rev-parse', f'--disambiguate={prefix}', check=False).splitlines() != [self.head]:
            return (None, 'Codex completion abbreviated commit is unavailable or ambiguous')
        self.slug, self.error = api.repository_slug(self.root)
        if self.error or not self.slug:
            return (None, self.error or 'Codex completion repository identity unavailable')
        self.security = re.search('<!-- codex-security-review:v1 (.*?) -->', ' '.join(self.report_body.split()))
        return _NEXT

    def verify_security(self):
        if self.security:
            metadata = json.loads(self.security[1])
            if metadata["repository"] != self.slug or metadata["pullRequestNumber"] != self.pr["number"]:
                return (None, "Codex completion security activity belongs to another PR")
        host, self.error = api.review_repository_host(self.pr, self.slug)
        expected_url = f"https://{host}/{self.slug}/pull/{self.pr['number']}#issuecomment-{self.entry.get('id')}"
        if self.error or host != "github.com" or self.entry.get("html_url") != expected_url:
            return (None, None)
        self.state_head = api._codex_state_summary_body(
            " ".join(self.report_body.split()), corroborated_receipts=self.allow_unknown
        )[1]
        self.reactions, self.reaction = (None, None)
        return _NEXT

    # Legacy activity receipts still require an independent reaction.
    def verify_state(self):
        if self.state_head is None:
            self.reactions, self.error = api._codex_reactions(self.root, self.slug, self.pr['number'])
            if self.error:
                return (None, None)
            self.reaction = api._codex_matching_reaction(self.entry, self.completed, self.reactions)
            if self.reaction is None:
                return (None, None)
        elif (created := api._codex_event_time(self.entry.get('created_at'))) is None or (updated := api._codex_event_time(self.entry.get('updated_at'))) is None or created > api._codex_event_time(self.completed) or (updated < created) or ((updated - api._codex_event_time(self.completed)).total_seconds() < -1):
            return (None, None)
        verified, self.error = api._codex_completion_snapshot(self.root, self.pr, self.inline, self.entries, self.reactions, self.slug)
        if not verified:
            return (None, self.error)
        return _NEXT

    def join_receipts(self):
        if self.receipt_pair is not None:
            receipt_urls = {self.receipt_pair['code_receipt_url'], self.receipt_pair['security_receipt_url']}
            receipts = [next((entry for entry in self.entries if entry.get('html_url') == url), {}) for url in (self.receipt_pair['code_receipt_url'], self.receipt_pair['security_receipt_url'])]
            if len(receipt_urls) != 2 or not api._codex_receipts_unedited(self.root, receipts):
                return (None, 'Codex receipt edit history changed or became unavailable during verification')
        timestamp = self.completed
        security_findings = (
            api._codex_security_findings(self.report_body) if self.state_head == self.head else 'not_reported'
        )
        if self.receipt_pair is not None:
            security_findings = 'no_findings'
            timestamp = self.receipt_pair['clearance_at']
        return ({'user': self.entry['user'], 'state': 'COMMENTED', 'commit_id': self.head, 'body': f'No findings for {self.head}.', 'created_at': timestamp, 'source': 'codex_completion_reaction', 'html_url': self.entry['html_url'], 'clearance_scope': 'code_and_security' if security_findings == 'no_findings' else 'code_only', 'completion_evidence': {'summary_url': self.entry['html_url'], 'reviewed_head': self.head, 'code_findings': 'none', 'security_findings': security_findings, 'completed_at': self.completed, 'reaction_id': self.reaction['id'] if self.reaction else None, 'reaction_created_at': self.reaction['created_at'] if self.reaction else None, **(self.receipt_pair or {})}}, None)
