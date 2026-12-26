"""PR readiness rabbit status."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()


def choice_ids(content, raw):
    choice = json.loads(raw, object_pairs_hook=api._unique_provider_object)
    checkbox, group = choice.get("checkboxId"), choice.get("radioGroupId")
    if not isinstance(checkbox, str) or not re.fullmatch(content.UUID, checkbox):
        raise ValueError("invalid checkbox identifier")
    if not isinstance(group, str) or not re.fullmatch(r"utg-output-choice-group-(?:[1-9][0-9]*|unknown_comment_id)", group):
        raise ValueError("invalid radio group")
    return checkbox, group


def bound_review_url(context, evidence):
    """Resolve missing navigation scope only from a verified publication and App check."""
    checks, history = api._coderabbit_native_sources(context.root, context.slug, context.head, context.entry)
    entry = dict(context.entry, reviewed_range_start=evidence["range_start"])
    binding = context.adapter.native_check_binding(
        entry, evidence, history, checks, context.pr, context.slug, context.head
    )
    if not binding:
        raise ValueError("unverified review scope")
    context.compact_sources[context.entry['id']] = checks, history
    return binding["review_url"]


def _coderabbit_statuses(root: Path, slug: str, head: str) -> list[dict[str, Any]] | None:
    result = api.run_command(["gh", "api", f"repos/{slug}/commits/{head}/statuses", "--paginate", "--slurp"], root, check=False)
    if result.returncode:
        return None
    try:
        pages = json.loads(result.stdout)
        if not isinstance(pages, list) or not pages or any(not isinstance(page, list) for page in pages):
            return None
        events = [item for page in pages for item in page]
        return events if all(isinstance(item, dict) for item in events) else None
    except ValueError:
        return None


def _coderabbit_native_sources(root: Path, slug: str, head: str, entry: dict[str, Any]) -> tuple[Any, Any]:
    """Read native check inventory and complete authenticated summary history."""
    return CoderabbitNativeSourcesContext(root, slug, head, entry).evaluate()


class CoderabbitNativeSourcesContext:
    def __init__(self, root, slug, head, entry):
        self.root = root
        self.slug = slug
        self.head = head
        self.entry = entry

    def evaluate(self):
        if (decision := self.fetch_sources()) is not _NEXT:
            return decision
        return self.decode_sources()

    def fetch_sources(self):
        node_id = self.entry.get('node_id')
        if not isinstance(node_id, str) or not node_id or len(node_id) > 256:
            return (None, None)
        self.checks = api.run_command(['gh', 'api', f'repos/{self.slug}/commits/{self.head}/check-runs?filter=all&per_page=100', '--paginate', '--slurp'], self.root, check=False)
        query = 'query($id:ID!){node(id:$id){... on IssueComment{id databaseId url body createdAt updatedAt lastEditedAt includesCreatedEdit author{login __typename} userContentEdits(first:100){totalCount pageInfo{hasNextPage} nodes{id createdAt updatedAt editedAt editor{login __typename} deletedAt diff}}}}}'
        self.history = api.run_command(['gh', 'api', 'graphql', '-f', 'query=' + query, '-f', 'id=' + node_id], self.root, check=False)
        if self.checks.returncode or self.history.returncode:
            return (None, None)
        return _NEXT

    def decode_sources(self):
        try:
            pages, payload = (json.loads(self.checks.stdout), json.loads(self.history.stdout))
            if not isinstance(pages, list) or not pages or (not isinstance(payload, dict)) or payload.get('errors') or any((not isinstance(page, dict) or not isinstance(page.get('check_runs'), list) for page in pages)):
                return (None, None)
            inventory = [item for page in pages for item in page['check_runs']]
            if not all((isinstance(item, dict) for item in inventory)):
                return (None, None)
            return (inventory, payload['data']['node'])
        except (ValueError, TypeError, KeyError):
            return (None, None)


def _failed_row(checks):
    assets = "https://storage.googleapis.com/coderabbit_public_assets/pre-merge-checks-"
    closing = '</strong></summary>\n<dl>\n<dd>\n<br>\n\n'
    title, sep, content = checks.strip().partition(closing)
    if not sep or not title.startswith('<details>\n<summary><strong>Pre-merge checks: ') or not content.endswith('</dd>\n</dl>\n</details>'):
        return False
    header = (f'<strong><sup><picture><img src="{assets}counter-failed-14-v2.svg" width="14" height="14" '
              'align="middle" alt="Failed" title="Failed"></picture></sup> Failed checks: 1 ')
    for label in ("Warning", "Inconclusive"):
        kind = label.lower()
        prefix = (f"{header}{kind}</strong>\n\n| Check | Details |\n| :- | :- |\n"
                  f"| ![{label}]({assets}{kind}.svg)&nbsp;")
        if content.startswith(prefix) and f"{assets}counter-{kind}-14-v2.svg" in title:
            return re.fullmatch(r"[^|\n]+ \| [^|\n]+ \|", content[len(prefix):].splitlines()[0]) is not None
    return False


def _summary_warning(body, head, adapter):
    marker = "<!-- This is an auto-generated comment: summarize by coderabbit.ai -->"
    if not body.startswith("<!-- coderabbit-ai-generated:v1 -->") or body.count(marker) != 1:
        return False
    _, checks = adapter._block(body, "pre_merge_checks_walkthrough")
    coverage = re.findall(r"<!-- final_review_risk_coverage:(.*?) -->", body)
    if len(coverage) != 1:
        return False
    value = json.loads(coverage[0], object_pairs_hook=api._unique_provider_object)
    return (value == {"sourceCommitId": head, "coveredCommitId": head, "kind": "reviewed"}
            and _failed_row(checks))


def _warning_pending(adapter, nodes, run, slug, head, base):
    line = f'- **Run ID**: `{run["run_id"]}`'
    nodes = [{**node, "diff": node["diff"].replace("\r\n", "\n")} for node in nodes]
    pending = nodes[0]["diff"]
    config = pending.partition(adapter.PENDING_START)[2].partition(adapter.PENDING_END)[0]
    if "- **Source mode**: Default branch" in config:
        span = f"Reviewing files that changed from the base of the PR and between {base} and {head}."
        if config.splitlines().count(span) != 1:
            raise ValueError("wrong review range")
        return adapter._pending(nodes, line, run, slug, base)
    return adapter._pending(nodes, line, run, slug, head)


def _same_coverage(latest, original, head):
    expected = {"sourceCommitId": head, "coveredCommitId": head, "kind": "reviewed"}
    for body in (latest, original):
        markers = re.findall(r"<!-- final_review_risk_coverage:(.*?) -->", body)
        if len(markers) != 1 or json.loads(markers[0], object_pairs_hook=api._unique_provider_object) != expected:
            return False
    return True


def _verify_request_edit(latest, entry, history):
    if (latest["diff"] != entry["body"] or latest["editedAt"] != history["lastEditedAt"]
            or latest["createdAt"] != latest["editedAt"]
            or latest["editor"] != {"login": "coderabbitai", "__typename": "Bot"}):
        raise ValueError("inconsistent latest edit")


def _changed_explanations(adapter, latest, original, pr, slug, head):
    """Identify an outstanding edit for reinspection only. Never produce a verdict."""
    if not _same_coverage(latest, original, head):
        return False
    _, before, _ = adapter._passing_checks(original)
    _, after, _ = adapter._passing_checks(latest)
    urls = [adapter._CONTENT._navigation(body, slug, pr["number"])[1] for body in (latest, original)]
    span = f"Reviewing files that changed from the base of the PR and between {pr['baseRefOid']} and {head}"
    return (before.keys() == after.keys() and before != after and urls[0] is not None
            and urls[0] == urls[1] and adapter.PENDING_START not in latest
            and "recent_review_start" not in latest and original.count("<!-- recent_review_start -->") == 1
            and [line.removesuffix(".") for line in original.splitlines() if line.startswith("Reviewing files")] == [span])


def _preceding_full_review(adapter, nodes):
    """Stop at the nearest full review or a pending run boundary."""
    for index in range(1, len(nodes)):
        older = nodes[index]
        if adapter._time(nodes[index - 1]["editedAt"]) <= adapter._time(older["editedAt"]):
            break
        body = older["diff"].replace("\r\n", "\n")
        if adapter.PENDING_START in body:
            break
        if "<!-- recent_review_start -->" in body:
            return index, body
    raise ValueError("no preceding full review")


def _publication(adapter, nodes, pr, slug, head):
    body = nodes[0]["diff"].replace("\r\n", "\n")
    if _summary_warning(body, head, adapter):
        return nodes, body, None, False
    index, original = _preceding_full_review(adapter, nodes)
    unchanged = (_same_coverage(body, original, head)
                 and adapter._compact_matches(body, original, slug, pr["number"], head)
                 and not adapter._checks_changed(body, original))
    if not unchanged and not _changed_explanations(adapter, body, original, pr, slug, head):
        raise ValueError("unrecognised compact check explanation")
    _verify_intervening_compacts(adapter, nodes[1:index], original, pr, slug, head)
    first_compact = nodes[index - 1] if index > 1 or unchanged else None
    return nodes[index:], original, first_compact, unchanged


def _verify_intervening_compacts(adapter, nodes, original, pr, slug, head):
    for node in nodes:
        compact = node["diff"]
        if (not adapter._compact_matches(compact, original, slug, pr["number"], head)
                or adapter._checks_changed(compact, original)):
            raise ValueError("intervening edit is not an unchanged compact publication")


def _warning_check(adapter, checks, full, end, first_compact):
    publications = [(full, end)]
    if first_compact and 0 < (adapter._time(first_compact["editedAt"]) - end).total_seconds() <= 5:
        adapter._add_compact_publication(publications, first_compact, end)
    return adapter._temporal_match(checks, publications)


def _edited_run(adapter, nodes, checks, pr, slug, head):
    publication, body, first_compact, unchanged = _publication(adapter, nodes, pr, slug, head)
    ids = re.findall(r"^- \*\*Run ID\*\*: `(" + adapter.UUID + r")`$", body, re.MULTILINE)
    if len(ids) != 1:
        raise ValueError("no current run-specific check warning")
    run = {"run_id": ids[0], "review_url": adapter._CONTENT._navigation(body, slug, pr["number"])[1]}
    pending = _warning_pending(adapter, publication[1:], run, slug, head, pr["baseRefOid"])
    adapter._verify_editors(nodes, pending, pr, head)
    start, end = adapter._time(pending["editedAt"]), adapter._time(publication[0]["editedAt"])
    check = _warning_check(adapter, checks, publication[0], end, first_compact)
    adapter._verify_check(check, head, start)
    adapter._verify_output(adapter._review_url(check, slug, pr, run), check["output"])
    if start >= end or not adapter._association(check, {}, pr, slug, head):
        raise ValueError("unbound review publication")
    return None if unchanged else min(start, adapter._time(check["started_at"]))


def edited_warning_start(root, slug, head, entry, pr):
    """Bind an edited warning or verify a compact summary has stayed unchanged."""
    adapter = api._coderabbit_summary_adapter()
    try:
        sources = api._coderabbit_native_sources(root, slug, head, entry)
        checks, history = sources
        _verify_warning_identity(adapter, entry, pr, slug, head, history)
        nodes = adapter._edits(entry, history)
        _verify_request_edit(nodes[0], entry, history)
        start = _edited_run(adapter, nodes, checks, pr, slug, head)
        if sources != api._coderabbit_native_sources(root, slug, head, entry):
            raise ValueError("changed inventory")
        return start
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError) as exc:
        raise ValueError("edited warning requires stable authenticated publication evidence") from exc


def _verify_warning_identity(adapter, entry, pr, slug, head, history):
    edited = history["lastEditedAt"]
    delay = (adapter._time(entry["updated_at"]) - adapter._time(edited)).total_seconds()
    if delay != 0 and (delay != 1 or "Failed checks:" in entry["body"]):
        raise ValueError("unbound edit timestamp")
    adapter._verify_author(entry, {"summary_body": entry["body"]}, history, request_edit_time=edited)
    expected = f"https://github.com/{slug}/pull/{pr['number']}#issuecomment-{entry['id']}"
    if entry["html_url"] != expected or pr["headRefOid"] != head or not api._codex_consistent_author(entry):
        raise ValueError("warning identity changed")


def _coderabbit_commit_pulls(root: Path, slug: str, head: str) -> list[dict[str, Any]] | None:
    result = api.run_command(["gh", "api", f"repos/{slug}/commits/{head}/pulls?per_page=100",
                          "--hostname", "github.com", "--paginate", "--slurp"], root, check=False)
    if result.returncode:
        return None
    try:
        pages = json.loads(result.stdout)
    except (ValueError, RecursionError):
        return None
    if not isinstance(pages, list) or not pages or any(
        not isinstance(page, list) or any(not isinstance(pull, dict) for pull in page)
        for page in pages
    ):
        return None
    return [pull for page in pages for pull in page]


def _coderabbit_benign_details(context: str) -> bool:
    """Only empty details or count-matched, literal LGTM comments are inert."""
    return CoderabbitBenignDetailsContext(context).evaluate()


class CoderabbitBenignDetailsContext:
    def __init__(self, context):
        self.context = context

    def evaluate(self):
        if (decision := self.unwrap_details()) is not _NEXT:
            return decision
        return self.validate_contents()

    def unwrap_details(self):
        wrapper = '\\s*<details>\\s*<summary><strong>📜 Recent review details</strong></summary>\\s*<dl>\\s*<dd>\\s*(.*?)\\s*</dd>\\s*</dl>\\s*</details>\\s*'
        match = re.fullmatch(wrapper, self.context, re.DOTALL)
        if match is None:
            return False
        if not match[1].strip():
            return True
        self.additional = re.fullmatch('<details>\\s*<summary><strong>\\s*Additional comments: ([1-9][0-9]*)</strong></summary>\\s*<dl>\\s*<dd>\\s*(.*?)\\s*</dd>\\s*</dl>\\s*</details>', match[1], re.DOTALL)
        if self.additional is None:
            return False
        self.item = re.compile('\\s*<details>\\s*<summary><strong>([^<>\\r\\n]+): 1</strong></summary>\\s*<dl>\\s*<dd>\\s*`([1-9][0-9]*)-([1-9][0-9]*)`: LGTM!\\s*(?:Also applies to: [1-9][0-9]*-[1-9][0-9]*\\s*)?<!-- cr-comment:v1:[0-9a-f]{24} -->\\s*</dd>\\s*</dl>\\s*</details>\\s*')
        self.contents, self.count = (self.additional[2], 0)
        return _NEXT

    def validate_contents(self):
        while self.contents:
            comment = self.item.match(self.contents)
            if comment is None or int(comment[2]) > int(comment[3]):
                return False
            self.count += 1
            self.contents = self.contents[comment.end() :]
        return self.count == int(self.additional[1])


def _base_source(recent, slug, head, pr):
    base, branch = pr.get("baseRefOid"), pr.get("baseRefName")
    if not isinstance(base, str) or not api.SHA_RE.fullmatch(base) or branch != "main":
        return None
    url = f"https://github.com/{slug}"
    config = (f"- **Source mode**: Default branch\n- **Repository**: [{slug}](<{url}>)\n"
              f"- **Branch**: [main](<{url}/tree/main>)\n"
              f"- **File**: [.coderabbit.yaml](<{url}/blob/{base}/.coderabbit.yaml>)\n"
              f"- **Commit**: [{base[:7]}](<{url}/commit/{base}>)\n"
              "- **Layers**: Repository YAML (base), Repository UI (inherited), Organization UI (inherited); Enforced overrides: Organization")
    span = f"Reviewing files that changed from the base of the PR and between {base} and {head}."
    if recent.count(config) != 1 or recent.splitlines().count(span) != 1 or "- **Configuration used**:" in recent:
        return None
    return recent.replace(config, f"- **Configuration used**: Repository: {slug}/.coderabbit.yaml")


def _coderabbit_recent_layout(recent: str, slug: str, head: str, branch: str, *, pr=None) -> str | None:
    """Adapt observed decoration and head-bound configuration, never erase prose."""
    recent = recent.replace("<br>", "\n")
    if "- **Source mode**: Default branch" in recent:
        recent = _base_source(recent, slug, head, pr or {})
        if recent is None:
            return None
    return CoderabbitRecentLayoutContext(recent, slug, head, branch).evaluate()


class CoderabbitRecentLayoutContext:
    def __init__(self, recent, slug, head, branch):
        self.recent = recent
        self.slug = slug
        self.head = head
        self.branch = branch

    def evaluate(self):
        self.normalize_layout()
        if (decision := self.check_markers()) is not _NEXT:
            return decision
        return self.check_source()

    def normalize_layout(self):
        icons = {'info': 'ℹ️', 'cog': '⚙️', 'git-commit-horizontal': '📥', 'file-plus-corner': '📒', 'review-details': '📜', 'message-square-more': ''}
        assets = 'https://storage.googleapis.com/coderabbit_public_assets/review-comment-icons-v1/'
        for name, label in icons.items():
            source = f'<source media="(prefers-color-scheme: dark)" srcset="{assets}{name}-dark.svg">'
            for size in (12, 16):
                image = f'<img src="{assets}{name}.svg" width="{size}" height="{size}" align="absmiddle" alt="">'
                for picture in (f'<picture>{image}</picture>', f'<picture>{source}{image}</picture>'):
                    self.recent = self.recent.replace(picture, label)
        verdict = 'No actionable comments were generated in the recent review.'
        if self.recent.startswith(verdict + '\n'):
            self.recent = verdict + ' 🎉' + self.recent[len(verdict):]

    def check_markers(self):
        if self.recent.count("<!-- review_info_content -->") > 1:
            return None
        self.recent = self.recent.replace("<!-- review_info_content -->", "")
        organization = "- **Source mode**: Auto\n- **Repository**: Unavailable\n- **Branch**: Unavailable\n- **File**: No configuration file from this repository applied\n- **Commit**: Unavailable\n- **Layers**: Organization UI; Enforced overrides: Organization"
        repository_ui = organization.replace(
            "- **Layers**: Organization UI;", "- **Layers**: Repository UI (base), Organization UI (inherited);"
        )
        for self.configuration in (organization, repository_ui):
            if self.recent.count(self.configuration) == 1 and "- **Configuration used**:" not in self.recent:
                self.recent = self.recent.replace(self.configuration, "- **Configuration used**: Organization UI")
        return _NEXT

    def check_source(self):
        if "- **Source mode**:" in self.recent:
            if not isinstance(self.branch, str) or not self.branch or any((c in self.branch for c in "\r\n<>[]")):
                return None
            self.configuration = f"- **Source mode**: Auto\n- **Repository**: [{self.slug}](<https://github.com/{self.slug}>)\n- **Branch**: [{self.branch}](<https://github.com/{self.slug}/tree/{quote(self.branch, safe='')}>)\n- **File**: [.coderabbit.yaml](<https://github.com/{self.slug}/blob/{self.head}/.coderabbit.yaml>)\n- **Commit**: [{self.head[:7]}](<https://github.com/{self.slug}/commit/{self.head}>)\n- **Layers**: Repository YAML; Enforced overrides: Organization"
            if self.recent.count(self.configuration) != 1 or "- **Configuration used**:" in self.recent:
                return None
            self.recent = self.recent.replace(
                self.configuration, f"- **Configuration used**: Repository: {self.slug}/.coderabbit.yaml"
            )
        return self.recent


def _coderabbit_status_layout(body: str) -> str:
    """Move one exact native status into the legacy metadata layout, without prose loss."""
    return CoderabbitStatusLayoutContext(body).evaluate()


class CoderabbitStatusLayoutContext:
    def __init__(self, body):
        self.body = body

    def evaluate(self):
        if (decision := self.find_review()) is not _NEXT:
            return decision
        return self.normalize_review()

    def find_review(self):
        start, end = ("<!-- recent_review_status_start -->", "<!-- recent_review_status_end -->")
        self.recent_start, self.recent_end = ("<!-- recent_review_start -->", "<!-- recent_review_end -->")
        if start not in self.body and end not in self.body:
            return self.body
        if any((self.body.count(marker) != 1 for marker in (start, end, self.recent_start, self.recent_end))):
            return self.body
        self.match = re.search(re.escape(start) + "\\s*(.*?)\\s*" + re.escape(end), self.body, re.DOTALL)
        verdict = "No actionable comments were generated in the recent review."
        if self.match is None or self.match[1] not in (verdict, verdict + " 🎉"):
            return self.body
        header = "<!-- coderabbit-ai-generated:v1 --> <!-- This is an auto-generated comment: summarize by coderabbit.ai -->"
        if " ".join(self.body[: self.match.start()].split()) != header:
            return self.body
        return _NEXT

    def normalize_review(self):
        recent = self.body.split(self.recent_start)[1].split(self.recent_end)[0].strip()
        if recent.startswith("<h6>\n") and recent.endswith("\n</h6>"):
            recent = recent[len("<h6>\n") : -len("\n</h6>")].strip()
        self.body = self.body[: self.match.start()] + self.body[self.match.end() :]
        return re.sub(
            re.escape(self.recent_start) + ".*?" + re.escape(self.recent_end),
            lambda _: self.recent_start + "\n" + self.match[1] + "\n" + recent + "\n" + self.recent_end,
            self.body,
            count=1,
            flags=re.DOTALL,
        )
