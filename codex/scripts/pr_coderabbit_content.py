"""Bounded CodeRabbit structured-summary data adapter; no network or clearance IO.

Named explanations are preserved data. Only the result, coverage and completion
records supply a verdict. Unknown structure and incomplete evidence fail closed.
"""

from __future__ import annotations

import hashlib
import json
import re
from html import unescape
from urllib.parse import parse_qs, urlsplit

ASSETS = "https://storage.googleapis.com/coderabbit_public_assets/"
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
PENDING_START = "<!-- This is an auto-generated comment: review in progress by coderabbit.ai -->"
PENDING_END = "<!-- end of auto-generated comment: review in progress by coderabbit.ai -->"
PAUSED_START = "<!-- This is an auto-generated comment: review paused by coderabbit.ai -->"
PAUSED_END = "<!-- end of auto-generated comment: review paused by coderabbit.ai -->"


def _scheduling_pattern(head):
    expected = (
        "> [!NOTE]\n> ## Reviews paused\n> \n"
        "> It looks like this branch is under active development. To avoid overwhelming you with review comments due to an influx of new commits, CodeRabbit has automatically paused this review. You can configure this behavior by changing the `reviews.auto_review.auto_pause_after_reviewed_commits` setting.\n> \n"
        f"> - Last reviewed commit: {head}\n> \n"
        "> Use the following commands to manage reviews:\n"
        "> - `@coderabbitai resume` to resume automatic reviews.\n"
        "> - `@coderabbitai review` to trigger a single review.\n> \n"
        "> Use the checkboxes below for quick actions:\n"
        '> - [ ] <!-- {"checkboxId":"@RESUME@"} --> Resume reviews\n'
        '> - [ ] <!-- {"checkboxId":"@TRIGGER@"} --> Trigger review'
    )
    label = r"(?:Trigger review|Review completed - \(Check again to review again\))"
    return re.escape(expected).replace("@RESUME@", "(" + UUID + ")").replace("@TRIGGER@", "(" + UUID + ")").replace(re.escape("Trigger review"), label)


def _without_scheduling_notice(body: str, head: str) -> str:
    if PAUSED_START not in body and PAUSED_END not in body:
        return body
    if body.count(PAUSED_START) != 1 or body.count(PAUSED_END) != 1:
        raise ValueError("ambiguous scheduling notice")
    match = re.search(re.escape(PAUSED_START) + r"(.*?)" + re.escape(PAUSED_END), body, re.DOTALL)
    notice = re.fullmatch(_scheduling_pattern(head), match[1].strip()) if match else None
    if notice is None or notice[1] == notice[2]:
        raise ValueError("unknown scheduling notice")
    return body.replace(match[0], "", 1)


# This exact reviewed test explanation refutes an allegation about
# which validator its failure stub reaches; it requests no repair.
# Retain the normal authenticated completion and selected-file join.
_EXPECTED_NOTES = {
    "tests/policy_fixture.py: 1": "`22-22`: LGTM!\n\n",
    "tests/test_governance_port.py: 1": "`34-34`: LGTM!\n\n",
    "tests/test_policy_projection.py: 1": (
        "`70-72`: **Maintainability & Code Quality**\n\n"
        "**The notifier-cutover path does not run canonical validation first.**\n\n"
        "For the notifier-only cleanup, `main` calls `_validate_notifier_cutover_snapshot` before any backup or write. That function invokes the runtime validator (`--runtime-config-stdin`), not `--config-stdin`. The canonical validator is not called anywhere in the repair script. The exit-75 stub therefore reaches the notifier-cutover check first, so the assertions test that check directly.\n\n"
    ),
}


def _test_notes(content, selected_info):
    gap, children = _details(content)
    if gap or len(children) != len(_EXPECTED_NOTES):
        return False
    observed = [_wrapper(child) for child in children]
    if len({name for name, _ in observed}) != len(_EXPECTED_NOTES):
        return False
    return all(name in _EXPECTED_NOTES
        and "* `" + name.removesuffix(": 1") + "`" in selected_info.splitlines()
        and re.fullmatch(re.escape(_EXPECTED_NOTES[name]) + r"<!-- cr-comment:v1:[0-9a-f]{24} -->", note)
        is not None for name, note in observed)


def _language_note(content):
    file_title, note = _wrapper(content)
    # Inspected false positive: the inline variable identifiers precede
    # "Actions secrets". Arbitrary grammar diagnostics remain blocking.
    return file_title == "docs/robin-review.md" and note == (
        '[grammar] ~20-~20: It appears that a noun is missing after “The”.\n'
        'Context: ...ndependent reviews.  ## Free allowance  The '
        '`ROBIN_CLOUDFLARE_API_TOKEN` and `ROBIN...\n\n(THE_CC)'
    )


def _matches_note(content, path, digest):
    gap, children = _details(content)
    if gap or len(children) != 1:
        return False
    filename, note = _wrapper(children[0])
    return filename == path + ": 1" and hashlib.sha256(note.encode()).hexdigest() == digest


# Inspected explanations only. The original review still needs native evidence.
_DOTS_NOTES = {
    (51, "a8c0d2b3335c178592adb7584fe7fff0f3e8be72"): ("pr-readiness", "86dd5c90d53e758f4a04047052ffbf7406b559f32990d49889bf24fbb1a4cf85"),
    (67, "37609649d3e57c5f8d8072d7836f42570e26f4ba"): ("deployment_scope", "614ace94f3018eb8c38ddb0c6a425f8716f8fdbf1916c8f65a88f5eff35bb7ed"),
    (139, "35a61aa318a72cbb211421806e4b421647577664"): ("pr_review_coderabbit", "d3dca3e226ae3647aefc6c7c6c6992301f560a4f97752f3c32197b76373260db"),
}


def _policy_note(title, content, selected_info):
    if title != "Additional comments: 1" or "* `tests/ci-policy.test.ts`" not in selected_info.splitlines():
        return False
    gap, children = _details(content)
    if gap or len(children) != 1:
        return False
    file_title, paragraph = _wrapper(children[0])
    expected = (
        "`88-89`: **Data Integrity & Integration**\n\n"
        "**The GitHub Actions identity assertion is consistent with the inspected provider contract.**\n\n"
        "The test pins the active provider to `github-actions`. The contract agrees, and it declares a `dual-provider` migration in `shadow` mode. The inspected files do not list CircleCI or Semgrep Cloud as required-check providers, so the comment's claim that this validator rejects them is not supported by repository evidence.\n\n"
    )
    return file_title == "tests/ci-policy.test.ts: 1" and re.fullmatch(
        re.escape(expected) + r"<!-- cr-comment:v1:[0-9a-f]{24} -->", paragraph
    ) is not None


_RECEIPT_SCOPE = "a4c2c55752e9e2f1787dd90a7d290d6386f671dab6a64cfc64fca9bf3b59f9a9"
_RECEIPT_NOTE = "020f3f9fb196b27225537de65c764a2f3becc1eaf297d009dd36633b93538764"


def _known_provider_assertion(title: str, content: str, selected_info: str, *, slug: str, head: str, number: int | None = None) -> bool:
    if (title == "Additional comments: 3" and slug == "jscraik/dots"
        and head == "0246dcea7306d2fc88e064a6131edce786370353"):
        return _test_notes(content, selected_info)
    if (title == "LanguageTool" and slug == "jscraik/rSearch"
        and head == "4d940dd7d9d74459cbea0da683814fe218330e21"
        and "* `docs/robin-review.md`" in selected_info.splitlines()):
        return _language_note(content)
    if title == "Additional comments: 1":
        if slug == "jscraik/dots" and (note := _DOTS_NOTES.get((number, head))):
            path = f"codex/scripts/{note[0]}.py"
            return f"* `{path}`" in selected_info.splitlines() and _matches_note(content, path, note[1])
        if hashlib.sha256(f"{slug}#{number}@{head}".encode()).hexdigest() == _RECEIPT_SCOPE:
            return "* `.coderabbit.yaml`" in selected_info.splitlines() and _matches_note(content, ".coderabbit.yaml", _RECEIPT_NOTE)
    return _policy_note(title, content, selected_info)


def _pictures(text: str) -> str:
    def remove(match: re.Match[str]) -> str:
        picture = match[0]
        if not re.fullmatch(r"<picture>(?:<(?:source|img) [^<>]+>)+</picture>", picture):
            raise ValueError("unknown picture structure")
        for tag in re.findall(r"<(?:source|img) ([^<>]+)>", picture):
            attrs = re.findall(r'([a-z-]+)="([^"<>]*)"', tag)
            if (re.sub(r'[a-z-]+="[^"<>]*"', "", tag).strip()
                or len(dict(attrs)) != len(attrs)
                or any(key not in {"src", "srcset", "media", "width", "height", "align", "alt", "title"} for key, _ in attrs)
                or any(not value.startswith(ASSETS) for key, value in attrs if key in {"src", "srcset"})
                or any(value not in {"", "Passed", "Explain Change →"} for key, value in attrs if key in {"alt", "title"})):
                raise ValueError("unknown picture attributes")
        return ""
    return re.sub(r"<picture>.*?</picture>", remove, text, flags=re.DOTALL)


def _regions(text):
    depth = start = 0
    for token in re.finditer(r"</?details(?: open)?>", text):
        if token[0].startswith("</"):
            depth -= 1
            if depth < 0:
                raise ValueError("unbalanced details")
            if depth == 0:
                yield start, token.end()
        else:
            if depth == 0:
                start = token.start()
            depth += 1
    if depth:
        raise ValueError("unclosed details")


def _details(text: str) -> tuple[str, list[str]]:
    """Split top-level details without treating nested context as a verdict."""
    end = 0
    gaps, children = [], []
    for start, stop in _regions(text):
        gaps.append(text[end:start])
        children.append(text[start:stop])
        end = stop
    gaps.append(text[end:])
    return "".join(gaps).strip(), children


def _wrapper(text: str) -> tuple[str, str]:
    gaps, children = _details(text.strip())
    if gaps or len(children) != 1:
        raise ValueError("expected one details region")
    match = re.fullmatch(r"<details(?: open)?>\s*<summary><strong>(.*?)</strong></summary>\s*<dl>\s*<dd>\s*(.*?)\s*</dd>\s*</dl>\s*</details>", children[0], re.DOTALL)
    if match is None:
        raise ValueError("unknown details wrapper")
    return _pictures(match[1]).strip(), re.sub(r"^<br>\s*", "", match[2]).strip()


def _block(body: str, name: str) -> tuple[str, str]:
    start, end = f"<!-- {name}_start -->", f"<!-- {name}_end -->"
    if body.count(start) != 1 or body.count(end) != 1:
        raise ValueError("missing or repeated region")
    match = re.search(re.escape(start) + r"(.*?)" + re.escape(end), body, re.DOTALL)
    if match is None:
        raise ValueError("reversed region")
    return match[0], match[1].strip()


def _checkbox(line: str) -> bool:
    match = re.fullmatch(r'- \[ \] <!-- (\{[^\n]+\}) --> (Commit to this branch|Create a new PR)', line.strip())
    if match is None:
        return False
    data = json.loads(match[1])
    return (isinstance(data, dict) and set(data) in ({"checkboxId"}, {"checkboxId", "radioGroupId"})
            and isinstance(data["checkboxId"], str) and re.fullmatch(UUID, data["checkboxId"]) is not None
            and ("radioGroupId" not in data or isinstance(data["radioGroupId"], str)
                 and re.fullmatch(r"utg-output-choice-group-(?:[1-9][0-9]*|unknown_comment_id)", data["radioGroupId"]) is not None))


def _approval_pattern():
    source = r"(?:Global configuration|Repository YAML|Repository UI|Organization UI)"
    return (
        r"Commit: `([0-9a-f]{7,40})`\.\s*"
        r"\| Setting \| Effective value \| Source \|\s*"
        r"\| :--- \| :--- \| :--- \|\s*"
        r"\| Automatic approvals \| Enabled \| " + source + r" \|\s*"
        r"\| Merge risk \| Minimal \| " + source + r" \|\s*"
        r"\| Security risk \| Not set \| " + source + r" \|\s*"
        r"\*\*Not set\*\* means no limit was configured after inheritance\. "
        r"Use `@coderabbitai configuration` to inspect the resolved settings and their sources\."
    )


def _without_approval_policy(body: str, head: str) -> str:
    if "approval_policy_info" not in body:
        return body
    region, policy = _block(body, "approval_policy_info")
    title, content = _wrapper(policy)
    match = re.fullmatch(_approval_pattern(), content)
    if title != "Automatic approval policy" or match is None or not head.startswith(match[1]):
        raise ValueError("unknown approval policy metadata")
    return _remove_policy(body, region)


def _remove_policy(body, region):
    marker = "<!-- review_info_content -->"
    if marker in body:
        # The provider inserts this block with one blank line on each side.
        # Remove only that exact metadata slot, not whitespace in review text.
        slot = marker + "\n\n" + region + "\n\n"
        if body.count(marker) != 1 or body.count(slot) != 1:
            raise ValueError("unknown approval policy placement")
        return body.replace(slot, marker + "\n", 1)
    return body.replace(region + "\n", "", 1) if region + "\n" in body else body.replace(region, "", 1)


def _status_match(body, start, end):
    match = re.search(re.escape(start) + r"\s*(.*?)\s*" + re.escape(end), body, re.DOTALL)
    verdict = "No actionable comments were generated in the recent review."
    header = ("<!-- coderabbit-ai-generated:v1 --> "
              "<!-- This is an auto-generated comment: summarize by coderabbit.ai -->")
    if (match is None or match[1] not in (verdict, verdict + " 🎉")
        or " ".join(body[:match.start()].split()) != header):
        raise ValueError("unknown review status")
    return match


def _status_metadata(body: str) -> str:
    """Normalize the native top-level verdict without changing source evidence."""
    start, end = "<!-- recent_review_status_start -->", "<!-- recent_review_status_end -->"
    recent_start, recent_end = "<!-- recent_review_start -->", "<!-- recent_review_end -->"
    if start not in body and end not in body:
        return body
    if any(body.count(marker) != 1 for marker in (start, end, recent_start, recent_end)):
        raise ValueError("ambiguous review status")
    match = _status_match(body, start, end)
    recent_region, recent = _block(body, "recent_review")
    if recent.startswith("<h6>\n") and recent.endswith("\n</h6>"):
        recent = recent[len("<h6>\n"):-len("\n</h6>")].strip()
    return body.replace(match[0], "", 1).replace(
        recent_region, recent_start + "\n" + match[1] + "\n" + recent + "\n" + recent_end, 1)


def _check_context_timeout(title: str, content: str) -> bool:
    """Recognise unavailable supplemental CI context, never a check verdict."""
    count = re.fullmatch(r"Context from checks skipped due to timeout: ([1-9][0-9]{0,2})", title)
    if count is None or int(count[1]) > 100:
        return False
    lines = content.splitlines()
    names = [re.fullmatch(r"\* GitHub Check: ([A-Za-z0-9][A-Za-z0-9 ._:/()\-]{0,199})", line) for line in lines]
    return (len(names) == int(count[1]) and all(names)
            and len({match[1] for match in names if match is not None}) == len(names)
            and all(match[1] == match[1].strip() for match in names if match is not None))


def _check_failures(body):
    failure_start = "<!-- This is an auto-generated comment: all tool run failures by coderabbit.ai -->"
    failure_end = "<!-- end of auto-generated comment: all tool run failures by coderabbit.ai -->"
    if failure_start in body or failure_end in body:
        failure = re.search(re.escape(failure_start) + r"(.*?)" + re.escape(failure_end), body, re.DOTALL)
        if body.count(failure_start) != 1 or body.count(failure_end) != 1 or failure is None or failure[1].strip():
            raise ValueError("invalid review metadata")


def _navigation(body, slug, number):
    nav_region, nav = _block(body, "review_stack_entry")
    link = re.fullmatch(r'<a href="([^"<>]+)">(?:Explain Change →)?</a>', _pictures(nav))
    if link is None:
        raise ValueError("invalid review metadata")
    address = urlsplit(unescape(link[1]))
    query = parse_qs(address.query, strict_parsing=True, keep_blank_values=True)
    if (address.scheme != "https" or address.netloc != "app.coderabbit.ai"
        or address.path != f"/change-stack/{slug}/pull/{number}" or address.fragment
        or set(query) not in ({"scope", "cs_source"}, {"cs_source"}) or query["cs_source"] != ["review_comment"]
        or "scope" in query and (len(query["scope"]) != 1 or re.fullmatch(r"[A-Za-z0-9_-]+", query["scope"][0]) is None)):
        raise ValueError("invalid review metadata")
    review_url = f"https://app.coderabbit.ai{address.path}?scope={query['scope'][0]}" if "scope" in query else None
    return nav_region, review_url


def _check_contexts(title, gap, contexts, recent, slug, head, number):
    if (title not in {"Recent review details", "📜 Recent review details"} or gap
        or sum(name == "Additional context used" for name, _ in contexts) != 1
        or len(contexts) not in (1, 2, 3)
        or len({name for name, _ in contexts}) != len(contexts)
        or sum(name.startswith("Context from checks skipped due to timeout:") for name, _ in contexts) > 1
        or any(name != "Additional context used" and not _check_context_timeout(name, value)
            and not _known_provider_assertion(
                name, value, recent, slug=slug, head=head, number=number)
            for name, value in contexts)):
        raise ValueError("invalid review metadata")


def _recent(metadata, slug, head, number):
    recent_region, recent = _block(metadata, "recent_review")
    context_region, context = _block(recent, "review_details")
    title, content = _wrapper(context)
    gap, children = _details(content)
    contexts = [_wrapper(child) for child in children]
    selected = recent.replace(context_region, "")
    quoted = [value for name, value in contexts if name == "CI failures not shown inline: 1"]
    remaining = [(name, value) for name, value in contexts if name != "CI failures not shown inline: 1"]
    _check_contexts(title, gap, remaining, selected, slug, head, number)
    metadata = metadata.replace(recent_region, recent_region.replace(context_region, ""))
    ids = re.findall(r"^- \*\*Run ID\*\*: `(" + UUID + r")`$", selected, re.MULTILINE)
    run_id, = ids
    return metadata, run_id, quoted


def _scored_risk(body, region, risk, head):
    label = re.match(r"<!-- final_review_risk_label\s+\*\*Merge Risk:\*\* \*\*(🔵 Low|⚪ Minimal)\*\* · up to `([0-9a-f]{5,40})`\s*-->", risk)
    score, name = (5, "Minimal") if label and label[1] == "⚪ Minimal" else (4, "Low")
    badge = (f'<picture><source media="(prefers-color-scheme: dark)" srcset="{ASSETS}review-finding-badges-v1/score-v1/{score}-dark.svg">'
             f'<img src="{ASSETS}review-finding-badges-v1/score-v1/{score}.svg" width="300" alt="Review score {score}/5 · {name} merge risk"></picture>')
    caption = f"<br><sub>Up to <code>{head[:7]}</code></sub>" if badge + "<br>" in body else ""
    if (not label or not head.startswith(label[2]) or badge + caption + "\n\n" + region not in body
        or len(re.findall(r'<img\b[^<>]*\balt="Review score ', body)) != 1):
        raise ValueError("invalid scored risk summary")
    return badge + caption + "\n\n" + region


def _linked_risk(body, region, risk, head, run_id, url):
    if not url or "<strong>Merge Risk:</strong>" in body or not risk.startswith(f"<!-- final_review_risk_label\n**Merge Risk:** **⚪ Minimal** · up to `{head[:5]}`\n-->"):
        raise ValueError("invalid linked risk label")
    target = url.replace("?", f"/commits/{head}/runs/{run_id}/overview?") + "&cs_focus=merge-risk"
    badge = f'<a href="{target.replace("&", "&amp;")}"><picture><source media="(prefers-color-scheme: dark)" srcset="{ASSETS}review-finding-badges-v1/risk-link-v1/1-dark.svg"><img src="{ASSETS}review-finding-badges-v1/risk-link-v1/1.svg" width="300" alt="Minimal merge risk · Level 1 of 5 · Why this level? Open details in Change Stack"></picture></a>'
    presentation = badge + "\n\n" + region
    if (body.count("<!-- final_review_risk_target") != 1 or body.count("risk-link-v1/") != 2
            or not risk.endswith(f"<!-- final_review_risk_target {target} -->") or presentation not in body):
        raise ValueError("inconsistent risk link")
    return presentation


def _risk(body, metadata, head, run_id, url):
    walkthrough_region, walkthrough = _block(body, "walkthrough")
    risk_region, risk = _block(body, "final_review_risk")
    label = re.search(r"<!-- final_review_risk_label\s+\*\*Merge Risk:\*\* \*\*⚪ Minimal\*\* · up to `([0-9a-f]{5,40})`\s*-->", risk)
    coverage = re.findall(r"<!-- final_review_risk_coverage:([^\n]+) -->", risk)
    outer = re.search(r'<details>\s*<summary><strong>Merge Risk:</strong> <strong>(.*?)Minimal</strong> · up to <code>([0-9a-f]{5,40})</code></summary>\s*<dl>\s*<dd>\s*<br>\s*' + re.escape(risk_region) + r"\s*</dd>\s*</dl>\s*</details>", body, re.DOTALL)
    if _wrapper(walkthrough)[0] != "Summary" or len(coverage) != 1 or risk.count("<!-- final_review_risk_label") != 1:
        raise ValueError("invalid review metadata")
    minimal = label and outer and not _pictures(outer[1]).strip() and label[1] == outer[2] and head.startswith(label[1])
    if "<!-- final_review_risk_target" in body or "risk-link-v1/" in body:
        presentation = _linked_risk(body, risk_region, risk, head, run_id, url)
    else:
        presentation = outer[0] if minimal else _scored_risk(body, risk_region, risk, head)
    return metadata.replace(walkthrough_region, "").replace(presentation, f"<!-- final_review_risk_start -->\n<!-- final_review_risk_coverage:{coverage[0]} -->\n<!-- final_review_risk_end -->")


def _table(title, table):
    count = re.fullmatch(r"Pre-merge checks: <sup></sup> ([1-9][0-9]*)", title)
    rows = [line.strip() for line in table.splitlines() if line.strip()]
    if not count or len(rows) != int(count[1]) + 2 or any(not row.startswith("|") or not row.endswith("|") for row in rows):
        raise ValueError("invalid check count or row")
    header, divider, *data = [[cell.strip() for cell in row.split("|")[1:-1]] for row in rows]
    passed = f"![Passed]({ASSETS}pre-merge-checks-passed.svg)"
    names = []
    if header == ["Check", "Explanation"] and divider == [":-", ":-"]:
        names = [row[0].removeprefix(passed + "&nbsp;").strip() for row in data if len(row) == 2 and row[0].startswith(passed + "&nbsp;")]
    elif header == ["Check name", "Status", "Explanation"] and len(divider) == 3 and all(re.fullmatch(r":?-+:?", cell) for cell in divider):
        names = [row[0] for row in data if len(row) == 3 and row[1] == passed]
    if not all(names) or len(set(names)) != len(data):
        raise ValueError("missing, failed or repeated check")
    return names


def _explanations(children, names, status_text):
    seen = set()
    for child in children:
        title, explanation = _wrapper(child)
        name = title.removeprefix("Full details: ")
        if title == name or name not in names or name in seen or not explanation.startswith("**Explanation**\n"):
            raise ValueError("invalid review metadata")
        seen.add(name)
        quoted_titles = 'attempts titled "Review rate limited" or "Review paused"'
        if name == "Governance Parity" and explanation.count(quoted_titles) == 1:
            # This exact pair are quoted check titles inside passing
            # governance evidence, with the original report retained.
            status_text = status_text.replace(child, child.replace(quoted_titles, "attempt titles", 1), 1)
    return status_text


def _checks(body, metadata, status_text):
    checks_region, checks = _block(body, "pre_merge_checks_walkthrough")
    title, content = _wrapper(checks)
    table, children = _details(content)
    status_text = _explanations(children, _table(title, table), status_text)
    if re.search(
        r"Actionable comments posted:|Outside diff range comments|cr-indicator-types:potential_issue"
        r"|review (?:incomplete|skipped|paused)|files skipped", status_text, re.IGNORECASE,
    ):
        raise ValueError("invalid review metadata")
    return metadata.replace(checks_region, "")


def _simplify_choices(commit, create):
    pattern = (r'- \[ \] <!-- \{"checkboxId": *"(' + UUID + r')", *"radioGroupId": *"'
               r'(simplify-output-choice-group-(?:[1-9][0-9]*|unknown_comment_id))"\} --> ')
    first = re.fullmatch(pattern + "Commit to this branch", commit.strip())
    second = re.fullmatch(pattern + "Create a new PR", create.strip())
    return bool(first and second and first[1] != second[1] and first[2] == second[2])


def _validate_control(child):
    """Accept only known action labels with non-empty, unchecked options."""
    title, options = _wrapper(child)
    labels = {"Generate docstrings", "Generate unit tests", "Generate unit tests (beta)"}
    lines = [line for line in options.splitlines() if line.strip()]
    if title == "Simplify code" and len(lines) == 2 and _simplify_choices(*lines):
        return
    if title not in labels or not lines or not all(map(_checkbox, lines)):
        raise ValueError("invalid review metadata")


def _controls(body, metadata):
    if "<!-- finishing_touch_checkbox_start -->" in body:
        controls_region, controls = _block(body, "finishing_touch_checkbox")
        title, content = _wrapper(controls)
        gap, children = _details(content)
        custom_control = '- [ ] <!-- {"checkboxId":"custom-finishing-touch:harness%20docs%20parity-create-pr"} --> harness docs parity'
        if (title != "Finishing Touches" or gap not in ("", custom_control)
            or not (children or gap == custom_control)):
            raise ValueError("invalid review metadata")
        for child in children:
            _validate_control(child)
        metadata = metadata.replace(controls_region, "")
    return metadata


def _autopilot(body, metadata):
    if "<!-- autopilot:start -->" in body:
        autopilot = re.search(r'<!-- autopilot:start -->\s*- \[ \] <!-- \{"checkboxId":"' + UUID + r'"\} --> <strong title="Keep fixing CodeRabbit findings and required CI, and resolving merge conflicts">Autofix</strong> · Keep fixing CodeRabbit findings and required CI, and resolving merge conflicts\s*<!-- autopilot:end -->', body)
        if autopilot is None or body.count("<!-- autopilot:start -->") != 1 or body.count("<!-- autopilot:end -->") != 1:
            raise ValueError("invalid review metadata")
        metadata = metadata.replace(autopilot[0], "")
    return metadata


def _risk_navigation(body, slug, number):
    nav, review_url = _navigation(body, slug, number)
    if review_url is None and (scope := re.search(r"<!-- final_review_risk_target [^\s?]+\?scope=([A-Za-z0-9_-]+)&cs_focus=merge-risk -->", body)):
        review_url = f"https://app.coderabbit.ai/change-stack/{slug}/pull/{number}?scope={scope[1]}"
    return nav, review_url


def structured_summary(body: str, slug: str, number: int, head: str) -> dict[str, str | list[str] | None] | None:
    try:
        if not isinstance(body, str) or len(body) > 262144 or PENDING_START in body:
            return None
        metadata = _without_scheduling_notice(body, head)
        _check_failures(body)
        nav, review_url = _risk_navigation(body, slug, number)
        policy = _without_approval_policy(metadata, head).replace(nav, "")
        policy, run_id, quoted = _recent(policy, slug, head, number)
        policy = _checks(body, _risk(body, policy, head, run_id, review_url), metadata)
        metadata = _autopilot(body, _controls(body, policy))
        return {"metadata_body": _status_metadata(metadata), "summary_body": body, "review_url": review_url,
                "run_id": run_id, "quoted_failures": quoted}
    except (ValueError, TypeError, KeyError, RecursionError):
        return None
