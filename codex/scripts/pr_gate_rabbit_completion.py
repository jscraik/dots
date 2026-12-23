"""PR readiness rabbit completion."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()

_SKIP = object()

_DISPLAY_MARKERS = ('<!-- recent_review_status_start -->', '<!-- pre_merge_checks_walkthrough_start -->')


def coderabbit_completion_review(root: Path, pr: dict[str, Any], head: str, inline: list[dict[str, Any]], entries: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, str | None]:
    """Normalise an authenticated automatic review summary, never a chat reply."""
    return CoderabbitCompletionReviewContext(root, pr, head, inline, entries).evaluate()


class CoderabbitCompletionReviewContext:
    def __init__(self, root, pr, head, inline, entries):
        self.root = root
        self.pr = pr
        self.head = head
        self.inline = inline
        self.entries = entries

    def evaluate(self):
        if (decision := self.collect_candidates()) is not _NEXT:
            return decision
        if (decision := self.verify_candidate()) is not _NEXT:
            return decision
        return self.finish_review()

    def consider_entry(self):
        if (decision := self.parse_entry()) is not _NEXT:
            return decision
        if (decision := self.check_metadata()) is not _NEXT:
            return decision
        if (decision := self.verify_range()) is not _NEXT:
            return decision
        if (decision := self.verify_ancestry()) is not _NEXT:
            return decision

    def check_author(self):
        user, self.body = (self.entry.get('user', {}), api._review_body(self.entry))
        if user.get('login') != 'coderabbitai[bot]' or user.get('type') != 'Bot' or type(user.get('id')) is not int or (user['id'] <= 0) or (type(self.entry.get('id')) is not int) or (self.entry['id'] <= 0) or (self.entry.get('html_url') != f"https://github.com/{self.slug}/pull/{self.pr['number']}#issuecomment-{self.entry['id']}") or (self.pr.get('url') != f"https://github.com/{self.slug}/pull/{self.pr['number']}") or (api._review_login(self.entry) == api._review_login({'user': self.pr.get('author')})):
            return _SKIP
        return _NEXT

    def parse_summary(self):
        self.adapter = api._coderabbit_summary_adapter()
        self.structured = self.adapter.structured_summary(self.body, self.slug, self.pr['number'], self.head)
        if self.structured is None and '<!-- recent_review_start -->' not in self.body and any(m in self.body for m in _DISPLAY_MARKERS):
            native = api._coderabbit_native_sources(self.root, self.slug, self.head, self.entry)
            self.structured = self.adapter.compact_summary(self.body, native[1], self.slug, self.pr['number'], self.head)
            if self.structured is not None:
                self.compact_sources[self.entry['id']] = native
        if self.structured is not None:
            if not api._codex_consistent_author(self.entry):
                return _SKIP
            self.body = self.structured['metadata_body']
        else:
            self.body = api._coderabbit_status_layout(self.body)
        return _NEXT

    def strip_envelope(self):
        self.markers = ('<!-- coderabbit-ai-generated:v1 -->', '<!-- This is an auto-generated comment: summarize by coderabbit.ai -->', '<!-- recent_review_start -->', '<!-- recent_review_end -->')
        if not self.body.startswith(self.markers[0]) or any((self.body.count(marker) != 1 for marker in self.markers)):
            return _SKIP
        self.envelope = self.body
        self.envelope = re.sub('<!-- autopilot:start -->\\s*<!-- autopilot:end -->', '', self.envelope, flags=re.DOTALL)
        self.envelope = re.sub('<!-- This is an auto-generated comment: all tool run failures by coderabbit.ai -->\\s*<!-- end of auto-generated comment: all tool run failures by coderabbit.ai -->', '', self.envelope, flags=re.DOTALL)
        self.envelope = re.sub('<details>\\s*<summary><strong>Merge Risk:</strong>\\s*</summary>\\s*</details>', '', self.envelope, flags=re.DOTALL)
        if any((marker in self.envelope for marker in ('<!-- autopilot:start -->', '<!-- This is an auto-generated comment: all tool run failures by coderabbit.ai -->', '<summary><strong>Merge Risk:</strong>'))):
            return _SKIP
        return _NEXT

    def consume_markers(self):
        for name in ('review_stack_entry', 'recent_review', 'walkthrough', 'pre_merge_checks_walkthrough', 'finishing_touch_checkbox', 'tips', 'final_review_risk'):
            start, end = (f'<!-- {name}_start -->', f'<!-- {name}_end -->')
            if self.envelope.count(start) != self.envelope.count(end) or self.envelope.count(start) > 1:
                break
            if name == 'final_review_risk':
                risk = re.findall(re.escape(start) + '(.*?)' + re.escape(end), self.envelope, re.DOTALL)
                self.coverage = re.findall('<!-- final_review_risk_coverage:(.*?) -->', risk[0]) if len(risk) == 1 else []
            payload = re.findall(re.escape(start) + '(.*?)' + re.escape(end), self.envelope, re.DOTALL)
            if name not in {'recent_review', 'final_review_risk'} and any((part.strip() for part in payload)):
                break
            if name == 'final_review_risk' and payload and re.sub('<!-- final_review_risk_coverage:.*? -->', '', payload[0]).strip():
                break
            self.envelope = re.sub(re.escape(start) + '.*?' + re.escape(end), '', self.envelope, flags=re.DOTALL)

    def parse_recent(self):
        self.recent = self.body.split(self.markers[2])[1].split(self.markers[3])[0].strip()
        self.recent = api._coderabbit_recent_layout(self.recent, self.slug, self.head, self.pr.get('headRefName', ''), pr=self.pr if self.structured else None)
        if self.recent is None:
            return _SKIP
        self.verdict = 'No actionable comments were generated in the recent review. 🎉'
        self.context_start, self.context_end = ('<!-- review_details_start -->', '<!-- review_details_end -->')
        if self.recent.count(self.context_start) != self.recent.count(self.context_end) or self.recent.count(self.context_start) > 1:
            return _SKIP
        if self.context_start in self.recent:
            context = self.recent.split(self.context_start)[1].split(self.context_end)[0]
            if not api._coderabbit_benign_details(context):
                return _SKIP
        return _NEXT

    def collect_fields(self):
        self.info = re.sub(re.escape(self.context_start) + '.*?' + re.escape(self.context_end), '', self.recent, flags=re.DOTALL)
        self.info = re.sub('</?(?:details|summary|strong|dl|dd|blockquote)(?: open)?>|<br>', '\n', self.info)
        self.fields = [line.strip() for line in self.info.splitlines() if line.strip()]
        self.info = '\n'.join(self.fields)
        self.selected = re.findall('^📒 Files selected for processing: ([1-9][0-9]*)$', self.info, re.MULTILINE)
        self.paths = re.findall('^\\* `[^`\\r\\n]+`$', self.info, re.MULTILINE)
        if len(self.selected) > 1 or (self.paths and (not self.selected)) or (self.selected and int(self.selected[0]) != len(self.paths)):
            return _SKIP
        return _NEXT

    def check_metadata(self):
        metadata_line = '(?:ℹ️ Recent review info|⚙️ Run configuration|📥 Commits|📒 Files selected for processing: [1-9][0-9]*|- \\*\\*Configuration used\\*\\*: Repository: ' + re.escape(self.slug) + '/\\.coderabbit\\.yaml|- \\*\\*Configuration used\\*\\*: Organization UI|- \\*\\*Review profile\\*\\*: (?:ASSERTIVE|CHILL)|- \\*\\*Plan\\*\\*: (?:Team|Essentials)|- \\*\\*Run ID\\*\\*: `[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}`|Reviewing files that changed from the base of the PR and between [0-9a-f]{40} and ' + re.escape(self.head) + '\\.|\\* `[^`\\r\\n]+`|' + re.escape(self.verdict) + '|\\*\\*Included review availability:\\*\\* This review used your included allowance\\. [0-9]+ included reviews? remain(?:s)? after this review\\. Your included PR review attempts over the past 7 days set your current allowance at [0-9]+ reviews? per hour\\.)'
        if any((re.fullmatch(metadata_line, field) is None for field in self.fields)):
            return _SKIP
        try:
            self.covered = json.loads(self.coverage[0], object_pairs_hook=api._unique_provider_object) if len(self.coverage) == 1 else None
        except (ValueError, RecursionError):
            return _SKIP
        return _NEXT

    def verify_range(self):
        self.reviewed_range = re.findall('^Reviewing files that changed from the base of the PR and between ([0-9a-f]{40}) and ' + re.escape(self.head) + '\\.$', self.info, re.MULTILINE)
        created, self.updated = (api._codex_event_time(self.entry.get(key)) for key in ('created_at', 'updated_at'))
        if not self.recent.startswith(self.verdict + '\n') or not self.recent[len(self.verdict):].strip().startswith('<details>') or self.covered != {'sourceCommitId': self.head, 'coveredCommitId': self.head, 'kind': 'reviewed'} or (re.findall('^- \\*\\*Configuration used\\*\\*: (.+)$', self.info, re.MULTILINE) not in ([f'Repository: {self.slug}/.coderabbit.yaml'], ['Organization UI'])) or (len(re.findall('^- \\*\\*Run ID\\*\\*: `[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}`$', self.info, re.MULTILINE)) != 1) or (len(self.reviewed_range) != 1) or re.search('Actionable comments posted:|Outside diff range comments|cr-indicator-types:potential_issue|review (?:incomplete|skipped|paused)|files skipped', self.body, re.IGNORECASE) or (created is None) or (self.updated is None) or (self.updated < created):
            return _SKIP
        return _NEXT

    def verify_ancestry(self):
        merge_base = api.run_command(['git', 'merge-base', str(self.pr.get('baseRefOid', '')), self.head], self.root, check=False)
        if merge_base.returncode or api.SHA_RE.fullmatch(merge_base.stdout.strip()) is None:
            return _SKIP
        if api.run_command(['git', 'merge-base', '--is-ancestor', self.reviewed_range[0], self.head], self.root, check=False).returncode != 0:
            return _SKIP
        if self.structured is not None:
            try:
                reviewed_paths = [path[3:-1] for path in self.paths]
                if not self.selected or len(set(reviewed_paths)) != len(reviewed_paths) or sorted(reviewed_paths) != api.changed_paths(self.root, self.reviewed_range[0], self.head):
                    return _SKIP
            except (ValueError, api.CommandFailure):
                return _SKIP
        self.candidates.append({**self.entry, 'state': 'COMMENTED', 'commit_id': self.head, 'body': f'No findings for {self.head}.', 'source': 'coderabbit_completion', 'incremental_completion': self.reviewed_range[0] != merge_base.stdout.strip(), 'reviewed_range_start': self.reviewed_range[0], 'structured_summary': self.structured})
        return _NEXT

    def check_coverage(self):
        self.coverage = []
        self.consume_markers()
        if " ".join(self.envelope.split()) != self.markers[0] + " " + self.markers[1]:
            return _SKIP
        return _NEXT

    def confirm_sources(self):
        if (decision := self.fetch_native_sources()) is not _NEXT:
            return decision
        self.timestamp, self.completion_evidence = (self.binding["completed_at"], self.binding)
        return _NEXT

    def fetch_native_sources(self):
        self.native_sources = self.compact_sources.get(self.candidate['id'])
        if self.native_sources is None:
            self.native_sources = api._coderabbit_native_sources(self.root, self.slug, self.head, self.candidate)
        checks, history = self.native_sources
        self.adapter = api._coderabbit_summary_adapter()
        self.binding = self.adapter.native_check_binding(self.candidate, self.structured, history, checks, self.pr, self.slug, self.head)
        if self.binding is None:
            return (None, None)
        if self.binding['check_pr_association'] is None:
            self.associated_pulls = api._coderabbit_commit_pulls(self.root, self.slug, self.head)
            if not self.adapter.commit_pull_matches(self.associated_pulls, self.pr, self.slug, self.head):
                return (None, None)
            self.binding['check_pr_association'] = 'commit_pull_inventory'
        return _NEXT

    def verify_statuses(self):
        self.statuses = api._coderabbit_statuses(self.root, self.slug, self.head)
        if self.statuses is None:
            return (None, 'CodeRabbit completion status inventory unavailable')
        self.updated = api._codex_event_time(self.candidate['updated_at'])
        matches = [event for event in self.statuses if event.get('context') == 'CodeRabbit' and event.get('state') == 'success' and (type(event.get('id')) is int) and (event['id'] > 0) and isinstance(event.get('creator'), dict) and all((event['creator'].get(key) == self.candidate['user'].get(key) for key in ('id', 'login', 'type'))) and ((created := api._codex_event_time(event.get('created_at'))) is not None) and (abs((created - self.updated).total_seconds()) <= 5)]
        if len(matches) != 1:
            return (None, None)
        event = matches[0]
        self.timestamp = min(self.updated, api._codex_event_time(event['created_at'])).isoformat().replace('+00:00', 'Z')
        self.completion_evidence = {'status_id': event['id']}
        return _NEXT

    def collect_candidates(self):
        if not any((api._review_login(entry) == 'coderabbitai' and '<!-- This is an auto-generated comment: summarize by coderabbit.ai -->' in api._review_body(entry) for entry in self.entries)):
            return (None, None)
        self.slug, self.error = api.repository_slug(self.root)
        if self.error or not self.slug:
            source = re.fullmatch('https://github\\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/' + re.escape(str(self.pr['number'])), str(self.pr.get('url', '')))
            self.slug = source[1] if source else None
        if not self.slug or self.pr.get('headRefOid') != self.head:
            return (None, None)
        self.candidates, self.compact_sources = ([], {})
        for self.entry in self.entries:
            self.consider_entry()
        if len(self.candidates) != 1:
            return (None, None)
        return _NEXT

    def verify_candidate(self):
        self.candidate = self.candidates[0]
        self.structured = self.candidate.pop('structured_summary')
        self.associated_pulls = None
        if self.structured is not None:
            if (decision := self.confirm_sources()) is not _NEXT:
                return decision
        elif (decision := self.verify_statuses()) is not _NEXT:
            return decision
        if self.candidate['incremental_completion'] and (not any((api._review_login(review) == 'coderabbitai' and api._review_sha(review) == self.candidate['reviewed_range_start'] and api._bot_review_is_acceptable(review, self.candidate['reviewed_range_start']) and ((prior_time := api._codex_event_time(api._review_timestamp(review).replace('+00:00', 'Z'))) is not None) and (prior_time < api._codex_event_time(self.timestamp)) for review in self.pr.get('reviews', [])))):
            return (None, None)
        self.candidate = {**self.candidate, 'created_at': self.timestamp, 'updated_at': self.timestamp, 'completion_evidence': {**self.completion_evidence, 'summary_url': self.candidate['html_url'], 'reviewed_head': self.head, 'range_start': self.candidate['reviewed_range_start'], 'incremental': self.candidate['incremental_completion']}}
        self.verified, self.error = api._codex_completion_snapshot(self.root, self.pr, self.inline, self.entries, None, self.slug)
        return _NEXT

    def finish_review(self):
        if not self.verified:
            return (None, self.error)
        if self.structured is not None and api._coderabbit_native_sources(self.root, self.slug, self.head, self.candidate) != self.native_sources:
            return (None, 'CodeRabbit native check or immutable history inventory changed during verification')
        if self.associated_pulls is not None and api._coderabbit_commit_pulls(self.root, self.slug, self.head) != self.associated_pulls:
            return (None, 'CodeRabbit commit-to-PR inventory changed during verification')
        if self.structured is None and api._coderabbit_statuses(self.root, self.slug, self.head) != self.statuses:
            return (None, 'CodeRabbit completion status inventory changed during verification')
        return (self.candidate, None)

    def parse_entry(self):
        if (decision := self.check_author()) is not _NEXT:
            return decision
        if (decision := self.parse_summary()) is not _NEXT:
            return decision
        if (decision := self.strip_envelope()) is not _NEXT:
            return decision
        if (decision := self.check_coverage()) is not _NEXT:
            return decision
        if (decision := self.parse_recent()) is not _NEXT:
            return decision
        if (decision := self.collect_fields()) is not _NEXT:
            return decision
        return _NEXT
