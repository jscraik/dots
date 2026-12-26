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
        if self.structured and "first_body" in self.structured:
            return self.verify_ancestry()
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

    def parse_defaults(self):
        if not api._codex_consistent_author(self.entry):
            return _SKIP
        try:
            self.structured = parse_publication(self.adapter._CONTENT, self.body, self.slug, self.pr['number'], self.head)
        except (TypeError, ValueError, AttributeError, IndexError, KeyError):
            return _SKIP
        if self.structured['range_start'] != self.pr.get('baseRefOid'):
            return _SKIP
        self.paths = self.structured['selected_files']
        self.selected = [str(len(self.paths))]
        self.reviewed_range = [self.structured['range_start']]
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
        if self.structured is None and '<!-- architecture_review_start -->' in self.body:
            return self.parse_defaults()
        if (decision := self.strip_envelope()) is not _NEXT:
            return decision
        if (decision := self.check_coverage()) is not _NEXT:
            return decision
        if (decision := self.parse_recent()) is not _NEXT:
            return decision
        return self.collect_fields()


_HEADER = """<!-- coderabbit-ai-generated:v1 -->

<!-- This is an auto-generated comment: summarize by coderabbit.ai -->"""
_STATUS = """<!-- recent_review_status_start -->

No actionable comments were generated in the recent review.

<!-- recent_review_status_end -->"""
_PANEL = """<a href="{href}"><picture><source media="(prefers-color-scheme: dark)" srcset="{assets}review-finding-badges-v1/risk-link-v1/1-dark.svg"><img src="{assets}review-finding-badges-v1/risk-link-v1/1.svg" width="300" alt="Minimal merge risk · Level 1 of 5 · Why this level? Open details in Change Stack"></picture></a>

<!-- final_review_risk_start -->
<!-- final_review_risk_label
**Merge Risk:** **⚪ Minimal** · up to `{short}`
-->
<!-- final_review_risk_coverage:{{"sourceCommitId":"{head}","coveredCommitId":"{head}","kind":"reviewed"}} -->

{summary}

<!-- final_review_risk_target {target} -->
<!-- final_review_risk_end -->"""
_INFORMATION = """<details>
<summary><strong>Architecture risk:</strong> <strong><picture><img src="{assets}review-comment-icons-v1/risk-low-16.svg" width="16" height="16" align="absmiddle" alt=""></picture> Low</strong> · up to <code>{short}</code></summary>
<dl>
<dd>
<br>

<!-- architecture_review_start -->
<!-- architecture_review_label
### Architecture Summary

**Architecture risk:** **🔵 Low** · up to `{short}`
-->

The changed surface does not map to a changed system, dependency edge, entrypoint, or external dependency.

**Changed areas:** None identified.
<!-- architecture_review_end -->

</dd>
</dl>
</details>
<!-- walkthrough_start -->

<details>
<summary><strong>Walkthrough</strong></summary>
<dl>
<dd>
<br>

<!-- coderabbit_walkthrough_overview_removed -->

{walkthrough}

</dd>
</dl>
</details>

<!-- walkthrough_end -->
<!-- change_assessment_start -->
<!-- change_assessment_commit:"{head}" -->
<!-- change_assessment_priority:{{"version":1,"urgency":"p3","manual":false}} -->
**Change:** Other
<!-- change_assessment_end -->"""
_CONTROLS = """<!-- post_merge_actions_start -->



<!-- post_merge_actions_end -->

<!-- verify_invitation_start -->
### CodeRabbit Verify

- [ ] <!-- {"checkboxId":"run-qa-agent"} --> Run Verify on this commit.
<!-- verify_invitation_end -->"""
_CONFIG = """- **Source mode**: Auto
- **Repository**: Unavailable
- **Branch**: Unavailable
- **File**: No configuration file from this repository applied
- **Commit**: Unavailable
- **Layers**: defaults
- **Review profile**: CHILL
- **Plan**: Advanced"""
_RELATED = "<!-- This is an auto-generated comment: fix attribution related PRs by coderabbit.ai -->"
_END_RELATED = "<!-- end of auto-generated comment: fix attribution related PRs by coderabbit.ai -->"

_WALKTHROUGH_ROWS = {
    "Changes: Dependency update schedule": (
        r"`\.github/dependabot\.ya?ml`",
        "Configure weekly dependency updates",
        "Dependabot is configured to check npm dependencies and GitHub Actions weekly.",
    ),
    "Changed-line validation": (
        r"`\.github/workflows/[^/`|]+\.ya?ml`",
        "Check changed lines in CI",
        "The workflow fetches full Git history and runs `git diff --check` from the pull request base or previous push SHA to `HEAD`. It uses the empty-tree hash when the selected SHA contains only zeros.",
    ),
}
_RELATED_DESCRIPTION = (
    "This PR is described as carrying forward `#{number}` on current main, "
    "re-applying the same CI changed-line whitespace check and weekly Dependabot schedule."
)


def _panel(url, head, run, assets, body):
    path, scope = url.split("?scope=")
    target = f"{path}/commits/{head}/runs/{run}/overview?scope={scope}&cs_focus=merge-risk"
    summary = body.partition('<!-- final_review_risk_coverage:')[2].partition('-->\n\n')[2].partition('\n\n')[0]
    if summary not in {
        "The changes add weekly dependency updates and changed-line whitespace validation without changing application behavior. No concrete merge-blocking issue is established; hosted execution remains pending.",
        "No concrete merge-blocking issue is established.",
    }:
        raise ValueError("unrecognised risk summary")
    return _PANEL.format(head=head, short=head[:5], target=target, summary=summary,
                         href=target.replace("&", "&amp;"), assets=assets)


def _recent(content, body, head):
    region, recent = content._block(body, "recent_review")
    if not recent.startswith("<h6>\n") or not recent.endswith("\n</h6>"):
        raise ValueError("missing review container")
    title, inner = content._wrapper(recent[5:-6].strip())
    gap, children = content._details(inner)
    if title != "Recent review info" or gap != "<!-- review_info_content -->" or len(children) != 3:
        raise ValueError("unknown review fields")
    config, commits, files = map(content._wrapper, children)
    return region, _fields(content, config, commits, files, head)


def _fields(content, config, commits, files, head):
    if config[0] != "Run configuration" or commits[0] != "Commits":
        raise ValueError("unexpected configuration")
    run = re.fullmatch(re.escape(_CONFIG) + r"\n- \*\*Run ID\*\*: `(" + content.UUID + r")`", config[1])
    span = re.fullmatch(r"Reviewing files that changed from the base of the PR and between "
                        r"([a-f0-9]{40}) and " + re.escape(head) + r"\.", commits[1])
    paths = files[1].splitlines()
    if (not run or not span or not paths or files[0] != f"Files selected for processing: {len(paths)}"
            or len(set(paths)) != len(paths) or any(not re.fullmatch(r"\* `[^`\r\n]+`", p) for p in paths)):
        raise ValueError("unverified run, range or selected files")
    return run[1], span[1], config[1], paths


def _validate_controls(content, body):
    region, controls = content._block(body, "finishing_touch_checkbox")
    choices = re.findall(r'^- \[ \] <!-- (\{[^\n]+\}) --> ([^\n]+)$', controls, re.M)
    if [label for _, label in choices] != ["Commit to this branch", "Create a new PR"]:
        raise ValueError("unexpected choices")
    first, second = (_choice_ids(content, raw) for raw, _ in choices)
    if first[0] == second[0] or first[1] != second[1]:
        raise ValueError("invalid choice identifiers")
    if controls.count("Generate unit tests") != 1 or controls.count("- [ ]") != 2:
        raise ValueError("unexpected controls")
    remaining = content._controls(body, body)
    remaining = content._autopilot(remaining, remaining)
    if remaining.strip() != _CONTROLS or not body.startswith(region):
        raise ValueError("unrecognised trailing content")


def _choice_ids(content, raw):
    try:
        choice = json.loads(raw, object_pairs_hook=api._unique_provider_object)
    except RecursionError as exc:
        raise ValueError("invalid choice JSON") from exc
    checkbox, group = choice.get("checkboxId"), choice.get("radioGroupId")
    if not isinstance(checkbox, str) or not re.fullmatch(content.UUID, checkbox):
        raise ValueError("invalid checkbox identifier")
    if not isinstance(group, str) or not re.fullmatch(r"utg-output-choice-group-[1-9][0-9]*", group):
        raise ValueError("invalid radio group")
    return checkbox, group


def _walkthrough_row(expected, rows):
    if not expected or len(rows) != 1:
        raise ValueError("unexpected walkthrough section")
    pattern, label, summary = expected
    path = re.search(pattern, rows[0])
    if not path or rows[0] != f"|**{label}** <br> {path[0]}|{summary}|":
        raise ValueError("unexpected walkthrough row")
    return "* " + path[0]


def _walkthrough_paths(tables):
    paths = []
    remaining = _WALKTHROUGH_ROWS.copy()
    for section in tables.split("\n\n**"):
        title, gap, header, rule, *rows = section.splitlines()
        if gap or not title.endswith("**") or header != "|Layer / File(s)|Summary|" or rule != "|:---|:---|" or not rows:
            raise ValueError("unknown walkthrough layout")
        expected = remaining.pop(title.removeprefix("**")[:-2], None)
        paths.append(_walkthrough_row(expected, rows))
    if remaining:
        raise ValueError("incomplete walkthrough")
    return paths


def _information(content, body, slug, number, head, files):
    walkthrough = body.partition("<!-- coderabbit_walkthrough_overview_removed -->\n\n")[2].partition("\n\n</dd>")[0]
    tables, marker, related = walkthrough.partition("\n\n" + _RELATED)
    if not tables.startswith("**") or sorted(_walkthrough_paths(tables)) != sorted(files):
        raise ValueError("walkthrough coverage mismatch")
    if marker:
        link = re.fullmatch(r"\n\n\*\*Possibly related PRs\*\*\n\n- \[" + re.escape(slug)
                            + r"#([1-9][0-9]{0,9})\]\(https://github.com/" + re.escape(slug)
                            + r"/pull/\1\): ([^\n]+)\n\n" + re.escape(_END_RELATED), related)
        if not link or int(link[1]) >= number:
            raise ValueError("invalid navigation")
        if link[2] != _RELATED_DESCRIPTION.format(number=link[1]):
            raise ValueError("unexpected related PR description")
    return _INFORMATION.format(walkthrough=walkthrough, head=head, short=head[:5], assets=content.ASSETS)


def parse_publication(content, body, slug, number, head):
    if len(body) > 262144 or content.PENDING_START in body:
        raise ValueError("invalid report")
    original = body
    body = body.replace("\r\n", "\n")
    content._check_failures(body)
    nav, url = content._navigation(body, slug, number)
    recent, (run, base, config, files) = _recent(content, body, head)
    info = _information(content, body, slug, number, head, files)
    panel = _panel(url, head, run, content.ASSETS, body)
    prefix = "\n".join((_HEADER, nav, _STATUS, panel, info, ""))
    if not body.startswith(prefix) or not body.endswith("\n" + recent):
        raise ValueError("unexpected review content")
    _validate_controls(content, body[len(prefix):-len(recent)])
    return _publication_evidence(original, body, run, url, config, base, files)


def _publication_evidence(original, body, run, url, config, base, files):
    start = original.index('<a href=', original.index('<!-- recent_review_status_end -->'))
    end = original.index('<details>', start)
    return dict(summary_body=original, metadata_body=body, first_body=original[:start] + original[end:],
                run_id=run, review_url=url, defaults_config=config, range_start=base, selected_files=files)
