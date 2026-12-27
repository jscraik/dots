"""Bind the parsed CodeRabbit report to its edit history and native check."""

from __future__ import annotations

from datetime import datetime
import importlib.util
from pathlib import Path
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

def _load_content():
    path = Path(__file__).resolve().with_name("pr_coderabbit_content.py")
    spec = importlib.util.spec_from_file_location("pr_coderabbit_content", path)
    if spec is None or spec.loader is None:
        raise ImportError("missing CodeRabbit content parser")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_CONTENT = _load_content()
UUID = _CONTENT.UUID
PENDING_START, PENDING_END = _CONTENT.PENDING_START, _CONTENT.PENDING_END
_block, _details, _wrapper = _CONTENT._block, _CONTENT._details, _CONTENT._wrapper
_without_approval_policy = _CONTENT._without_approval_policy
_known_provider_assertion = _CONTENT._known_provider_assertion


_VERIFY_SETUP = '### CodeRabbit Verify\n\n- [ ] <!-- {"checkboxId":"run-qa-agent"} --> Set up Verify and test this PR'

def _without_verify_invitation(body):
    if "verify_invitation_" not in body:
        return body
    region, content = _block(body, "verify_invitation")
    prefix = ("<!-- verify-organization-approval -->\n### CodeRabbit Verify\n\n"
              "An organization admin or billing admin needs to authorize Verify usage. "
              "[Open Verify settings](<https://app.coderabbit.ai/verify/settings?providerRepository=")
    approval = re.escape(prefix) + r"[1-9][0-9]*&orgId=" + UUID + r"&orgProvider=github>\)"
    if content != _VERIFY_SETUP and not re.fullmatch(approval, content):
        raise ValueError("unexpected verification invitation")
    before, after = body.split(region, 1)
    _details(before)  # Reject an unclosed parent around the invitation.
    if not after.startswith("\n<!-- recent_review_start -->") or not before.endswith("\n"):
        raise ValueError("misplaced verification invitation")
    return before + after

def _quoted_governance_run(quoted, slug):
    prefix = ("**GitHub Check: governance/review**: governance/review\n\nConclusion: `failure`\n\n"
              f"[View job details](https://api.github.com/repos/{slug}/check-runs/")
    suffix = "/annotations)\n\n```text\nCodeRabbit review unavailable — rate limited.\n```"
    match = re.fullmatch(re.escape(prefix) + r"([1-9][0-9]{0,18})" + re.escape(suffix), quoted[0])
    if len(quoted) != 1 or not match:
        raise ValueError("unrecognised check failure")
    return match[1]


def structured_summary(body, slug, number, head):
    try:
        if not isinstance(body, str) or len(body) > 262144:
            return None
        display = body.replace("\r\n", "\n")
        result = _CONTENT.structured_summary(_without_verify_invitation(display), slug, number, head)
        if result is not None:
            result["summary_body"] = body
            if quoted := result.pop("quoted_failures"):
                result["governance_run"] = _quoted_governance_run(quoted, slug)
        return result
    except ValueError:
        return None

def _approval_notice(body, slug, number, head):
    notice, content = _block(body, "approval_notice")
    expected = (
        r"\*\*Automatic approval withheld\*\*\n\n"
        r"1 CodeRabbit review thread is still open and must be resolved first:\n\n"
        r"- \[Thread 1\]\(" + re.escape(f"https://github.com/{slug}/pull/{number}")
        + r"#discussion_r[1-9][0-9]*\)\n\n"
        + re.escape("Resolve them on the pull request, or post `@coderabbitai approve` as a new top-level comment to resolve them and request approval.")
        + r"\n\nCommit: `([0-9a-f]{7,40})`\."
    )
    match = re.fullmatch(expected, content)
    slot = notice + "\n<!-- recent_review_status_start -->"
    if match is None or not head.startswith(match[1]) or body.count(slot) != 1:
        return None
    return body.replace(slot, "<!-- recent_review_status_start -->", 1)

def _passing_checks(body):
    region, checks = _block(body, "pre_merge_checks_walkthrough")
    title, content = _wrapper(checks)
    table, details = _details(content)
    names = _CONTENT._table(title, table)
    rows = [line.split("|") for line in table.splitlines() if line.strip()][2:]
    return region, dict(zip(names, (row[-2].strip() for row in rows), strict=True)), details

def _only_added_passes(old, new):
    # Neither changed prose nor a new narrative is a machine verdict.
    added = new.keys() - old.keys()
    return (old.items() <= new.items() and bool(added)
            and all(new[name] in {"Passed.", "Validation passed."} for name in added))

def _checks_refresh(body, original, slug, number, head):
    if "<!-- pre_merge_checks_walkthrough_start -->" not in body:
        return False
    recent, _ = _block(original, "recent_review")
    previous, names, details = _passing_checks(original)
    current, refreshed, latest = _passing_checks(body)
    if details != latest or not _only_added_passes(names, refreshed):
        return False
    # Reuse the full parser for status, explanation and finding validation.
    updated = original.replace(previous, current, 1)
    before, after = updated.split(recent, 1)
    if "<!-- recent_review_status_start -->" in original:
        after = after.removeprefix("\n")
    return ((body == updated or body.rstrip() == (before + after).rstrip())
            and structured_summary(updated, slug, number, head) is not None)

def _compact_matches(body: str, original: str, slug: str, number: int, head: str) -> bool:
    """Classify a display edit pending authentication and native timing."""
    body, original = body.replace("\r\n", "\n"), original.replace("\r\n", "\n")
    start, end = "<!-- recent_review_start -->", "<!-- recent_review_end -->"
    if any(marker in body or original.count(marker) != 1 for marker in (start, end)):
        return False
    if "<!-- recent_review_status_start -->" not in original:
        return _checks_refresh(body, original, slug, number, head)
    recent, _ = _block(original, "recent_review")
    before, after = original.split(recent, 1)
    if after.strip() and not after.startswith("\n<!-- review_stack_entry_start -->"):
        return False
    body = _approval_notice(body, slug, number, head) if "approval_notice_" in body else body
    return body is not None and (body.rstrip() == (before + after.removeprefix("\n")).rstrip()
                                 or _checks_refresh(body, original, slug, number, head))

def _adapt_compact(body, original, slug, number, head):
    if not _compact_matches(body, original, slug, number, head):
        return None
    structured = structured_summary(original, slug, number, head)
    return ({**structured, "summary_body": body, "rich_summary_body": original}
            if structured is not None else None)


def compact_summary(body: str, history: dict, slug: str, number: int, head: str) -> dict[str, str] | None:
    """Recover metadata from a rich revision, pending full native binding."""
    try:
        nodes = history["userContentEdits"]["nodes"]
        if not 2 <= len(nodes) <= 100:
            return None
        for node in sorted(nodes, key=lambda node: _time(node["editedAt"]), reverse=True):
            original = node["diff"]
            if "<!-- recent_review_start -->" in original:
                return _adapt_compact(body, original, slug, number, head)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return None

def _time(value: Any) -> datetime:
    if not isinstance(value, str) or re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value) is None:
        raise ValueError("invalid evidence timestamp")
    return datetime.fromisoformat(value)

def _matches_pull(link: dict, pr: dict, slug: str, head: str) -> bool:
    repository_url = f"https://api.github.com/repos/{slug}"
    return (type(link["number"]) is int and link["number"] == pr["number"]
            and link["url"] == f"{repository_url}/pulls/{pr['number']}"
            and link["head"]["sha"] == head and link["base"]["sha"] == pr["baseRefOid"]
            and all(link[side]["repo"]["url"] == repository_url for side in ("head", "base")))


def commit_pull_matches(pulls: list | None, pr: dict, slug: str, head: str) -> bool:
    """Require one exact PR in the complete, independently fetched inventory."""
    try:
        return (isinstance(pulls, list) and len(pulls) == 1
                and pulls[0]["html_url"] == pr["url"] and _matches_pull(pulls[0], pr, slug, head))
    except (TypeError, KeyError):
        return False


def _verify_author(entry, structured, history, *, request_edit_time=None):
    if (entry["user"] != {**entry["user"], "id": 136622811, "login": "coderabbitai[bot]", "type": "Bot"}
        or history["id"] != entry["node_id"] or history["databaseId"] != entry["id"]
        or history["url"] != entry["html_url"] or history["body"] != structured["summary_body"]
        or history["createdAt"] != entry["created_at"] or history["updatedAt"] != entry["updated_at"]
        or history["lastEditedAt"] != (request_edit_time or entry["updated_at"]) or history["includesCreatedEdit"] is not True
        or history["author"] != {"login": "coderabbitai", "__typename": "Bot"}):
        raise ValueError("inconsistent review evidence")

def _only_request_toggle(previous, current, head):
    previous = previous.replace("\r\n", "\n")
    current = current.replace("\r\n", "\n")
    manual = r'\{"checkboxId":"' + UUID + r'"\} --> Trigger a manual review'
    demand = r'\{"checkboxId":"' + UUID + r'","headCommitId":"' + re.escape(head) + r'"\} --> \*\*Run on-demand review\*\*'
    pattern = r"^> - \[ \] <!-- (?:" + manual + "|" + demand + ")$"
    toggled, count = re.subn(pattern, lambda m: m[0].replace("[ ]", "[x]", 1), previous, flags=re.MULTILINE)
    return count == 1 and current == toggled

def _verify_editors(nodes, pending, pr, head):
    """Only a pre-run checkbox click may differ from bot-authored history."""
    author = pr["author"]["login"]
    bot = {"login": "coderabbitai", "__typename": "Bot"}
    for index, node in enumerate(nodes):
        if node["editor"] == bot:
            continue
        if not author or node["editor"] != {"login": author, "__typename": "User"} or not 1 < index < len(nodes) - 1:
            raise ValueError("unexpected review editor")
        newer, older = nodes[index - 1], nodes[index + 1]
        if (newer["editor"] != bot or older["editor"] != bot or node["editedAt"] >= pending["editedAt"]
            or not older["editedAt"] < node["editedAt"] < newer["editedAt"]
            or not _only_request_toggle(older["diff"], node["diff"], head)):
            raise ValueError("unexpected review edit")

def _edits(entry, history):
    edits = history["userContentEdits"]
    nodes = edits["nodes"]
    if (edits["pageInfo"]["hasNextPage"] is not False or type(edits["totalCount"]) is not int
        or not isinstance(nodes, list) or edits["totalCount"] != len(nodes) or not 2 <= len(nodes) <= 100
        or len({node["id"] for node in nodes}) != len(nodes)):
        raise ValueError("inconsistent review evidence")
    for node in nodes:
        if (node["deletedAt"] is not None
            or node["updatedAt"] != node["createdAt"] or not isinstance(node["diff"], str)
            or not _time(entry["created_at"]) <= _time(node["editedAt"]) <= _time(node["createdAt"]) <= _time(entry["updated_at"])):
            raise ValueError("inconsistent review evidence")
    return sorted(nodes, key=lambda node: node["editedAt"], reverse=True)

def _verify_latest(nodes, structured, entry):
    terminal = nodes[0]
    if (terminal["diff"] != structured["summary_body"] or terminal["editedAt"] != entry["updated_at"]
        or terminal["createdAt"] != terminal["editedAt"]):
        raise ValueError("inconsistent review evidence")

def _versions(nodes, run_line, compact):
    versions = []
    for node in nodes:
        if not compact(node) and (run_line not in node["diff"] or PENDING_START in node["diff"]):
            break
        versions.append(node)
    if not versions or any(run_line in node["diff"] and PENDING_START not in node["diff"]
                           for node in nodes[len(versions):]):
        raise ValueError("inconsistent review evidence")
    return versions

def _rich_edits(versions, compact, rich_body, slug, pr, head):
    original, latest = versions[-1], versions[0]["diff"]
    stable_body = _without_approval_policy(original["diff"], head)
    rich_edits = [version for version in versions if not compact(version)]
    if rich_body is None and len(versions) == 2 and versions[0]["editedAt"] > original["editedAt"]:
        if _checks_changed(latest, original["diff"]) and _checks_refresh(latest, original["diff"], slug, pr["number"], head):
            rich_edits = [original]
    if not rich_edits or rich_body is not None and rich_edits != versions[-len(rich_edits):]:
        raise ValueError("inconsistent review evidence")
    for version in rich_edits:
        if (structured_summary(version["diff"], slug, pr["number"], head) is None
            or _without_approval_policy(version["diff"], head) != stable_body):
            raise ValueError("inconsistent review evidence")
    return rich_edits


def _review_edits(nodes, structured, slug, pr, head):
    run_line = f'- **Run ID**: `{structured["run_id"]}`'
    rich_body = structured.get("rich_summary_body")

    def compact(node):
        return rich_body is not None and _compact_matches(node["diff"], rich_body, slug, pr["number"], head)
    versions = _versions(nodes, run_line, compact)
    if "first_body" in structured:
        rich = verify_publication(versions, structured, _time)
    else:
        rich = _rich_edits(versions, compact, rich_body, slug, pr, head)
    return versions, rich, _pending(nodes[len(versions):], run_line, structured, slug, head, pr)


def _configuration(active):
    _, children = _details(active)
    if len(children) != 1 or _wrapper(children[0])[0] != "Review info":
        raise ValueError("invalid run configuration")
    gap, fields = _details(_wrapper(children[0])[1])
    configurations = [_wrapper(field)[1] for field in fields if _wrapper(field)[0] == "Run configuration"]
    if gap or len(configurations) != 1:
        raise ValueError("invalid run configuration")
    return configurations[0]


def _ui_pending(config):
    ui_config = ("- **Source mode**: Auto\n- **Repository**: Unavailable\n- **Branch**: Unavailable\n"
                 "- **File**: No configuration file from this repository applied\n- **Commit**: Unavailable\n")
    return config.startswith(ui_config) and re.findall(
        r"^- \*\*Layers\*\*: (.+)$", config, re.MULTILINE
    ) in (["Organization UI; Enforced overrides: Organization"],
          ["Repository UI (base), Organization UI (inherited); Enforced overrides: Organization"])


def _valid_run(config, structured, slug, head):
    if "first_body" in structured:
        return config == structured["defaults_config"]
    commit = re.findall(r"^- \*\*Commit\*\*: (.+)$", config, re.MULTILINE)
    return (re.findall(r"^- \*\*Run ID\*\*: `(" + UUID + r")`$", config, re.MULTILINE) == [structured["run_id"]]
        and (commit == [f"[{head[:7]}](<https://github.com/{slug}/commit/{head}>)"]
             or _ui_pending(config) and commit == ["Unavailable"])
        and all(re.fullmatch(r"- \*\*(?:Configuration used|Source mode|Repository|Branch|File|Commit|Layers|Review profile|Plan|Run ID)\*\*: [^\r\n]+", line)
                for line in config.splitlines() if line.strip()))


def _pending_edit(nodes, run_line):
    matches = []
    for node in nodes:
        text = node["diff"].replace("\r\n", "\n")
        if text.count(PENDING_START) == text.count(PENDING_END) == 1:
            active = text.split(PENDING_START)[1].split(PENDING_END)[0]
            if run_line in active:
                matches.append((node, active))
    if len(matches) != 1 or matches[0][0] != nodes[0]:
        raise ValueError("ambiguous pending review")
    return matches[0]


def _pending(nodes, run_line, structured, slug, head, pr=None):
    node, active = _pending_edit(nodes, run_line)
    config = _configuration(active)
    recent = _block(structured["metadata_body"], "recent_review")[1].replace("<br>", "\n") if pr else ""
    if pr is not None and "- **Source mode**: Default branch" in (config + "\n" + recent):
        base = pr.get("baseRefOid")
        span = f"Reviewing files that changed from the base of the PR and between {base} and {head}."
        if (not base or pr.get("baseRefName") != "main" or "- **Source mode**: Default branch" not in config
                or active.splitlines().count(span) != 1 or recent.count(config) != 1):
            raise ValueError("inconsistent base configuration")
        head = base
    if not _valid_run(config, structured, slug, head):
        raise ValueError("unverified pending review")
    return node


def _checks_changed(latest, rich):
    latest, rich = latest.replace("\r\n", "\n"), rich.replace("\r\n", "\n")
    if "<!-- recent_review_status_start -->" not in rich:
        return True
    name = "pre_merge_checks_walkthrough"
    return f"<!-- {name}_start -->" in rich and _block(latest, name)[0] != _block(rich, name)[0]


def _publication_edits(versions, rich_edits, rich_body, completed):
    # A later checks refresh cannot establish the original publication time.
    publication_edits = [(node, _time(node["editedAt"])) for node in rich_edits]
    changed = [v for v in versions[:-1] if rich_body is not None and _checks_changed(v["diff"], rich_body)]
    if changed:
        if (len(rich_edits) != 1 or len(versions) not in (2, 3) or changed != versions[:1]
                or _time(versions[0]["editedAt"]) <= _time(versions[1]["editedAt"])):
            raise ValueError("ambiguous checks refresh")
        if len(versions) == 2:
            return publication_edits
    if rich_body is not None:
        _add_compact_publication(publication_edits, versions[-len(rich_edits) - 1], completed)
    return publication_edits


def _add_compact_publication(publications, first_compact, completed):
    if not 0 < ((compact_time := _time(first_compact["editedAt"])) - completed).total_seconds() <= 5:
        raise ValueError("inconsistent review evidence")
    publications.append((first_compact, compact_time))


def _temporal_match(checks, publication_edits):
    # Count competing records across all windows before checking identity or status.
    matches = [check for check in checks if check.get("name") == "CodeRabbit"
               and any(abs((_time(check.get("completed_at")) - timestamp).total_seconds()) <= 5
                       for _, timestamp in publication_edits)]
    if len(matches) != 1:
        raise ValueError("inconsistent review evidence")
    return matches[0]


def _review_url(check, slug, pr, structured):
    # Only the unique temporal match can supply a missing navigation scope.
    review_url = check["details_url"]
    address = urlsplit(review_url)
    query = parse_qs(address.query, strict_parsing=True, keep_blank_values=True)
    if (address.scheme != "https" or address.netloc != "app.coderabbit.ai"
        or address.path != f"/change-stack/{slug}/pull/{pr['number']}" or address.fragment
        or set(query) != {"scope"} or len(query["scope"]) != 1
        or re.fullmatch(r"[A-Za-z0-9_-]+", query["scope"][0]) is None
        or review_url != f"https://app.coderabbit.ai{address.path}?scope={query['scope'][0]}"
        or structured["review_url"] is not None and structured["review_url"] != review_url):
        raise ValueError("inconsistent review evidence")
    return review_url


def _verify_check(check, head, started):
    output = check["output"]
    if (type(check["id"]) is not int or check["id"] <= 0 or check["head_sha"] != head
        or check["app"].get("id") != 347564 or check["app"].get("slug") != "coderabbitai"
        or check["status"] != "completed" or check["conclusion"] != "success"
        or abs((_time(check["started_at"]) - started).total_seconds()) > 5
        or _time(check["started_at"]) >= _time(check["completed_at"])
        or output["title"] != "Finished" or output["text"] not in (None, "")
        or type(output["annotations_count"]) is not int or output["annotations_count"] != 0):
        raise ValueError("inconsistent review evidence")


def _association(check, entry, pr, slug, head):
    associations = check["pull_requests"]
    association_source = "check_run"
    if associations == []:
        # GitHub may omit the Check Run's PR list. Use a separate complete
        # inventory only for a full review that names this exact PR base.
        if entry.get("reviewed_range_start") != pr["baseRefOid"]:
            raise ValueError("inconsistent review evidence")
        association_source = None
    elif not isinstance(associations, list) or len(associations) != 1 or not _matches_pull(associations[0], pr, slug, head):
        raise ValueError("inconsistent review evidence")
    return association_source


# The dispatch-to-publication duration is provider telemetry. Keep the
# same native check identity, result, individual steps and time join.
_ELAPSED_HELP = (
    "Recorded elapsed is measured from the earliest recorded dispatch or receipt of this review request "
    "until this status was prepared. It includes earlier attempts and waits, but excludes time before "
    "that point and delivery of this update."
)


def _verify_output(review_url, output):
    expected = (r"Result: Success - Review completed\nRun ID: `" + UUID + r"`\nCodeRabbit Review: \[Open CodeRabbit Review\]\("
                + re.escape(review_url) + r"\)\n\n\| Step \| Status \| Time \|\n\| --- \| --- \| --- \|\n")
    duration = r"(?:[0-9]+(?:m|s|ms) ?)+"
    for step in ("Prepare review scope", "Prepare repository workspace", "Run analysis checks", "Generate review feedback", "Publish review results"):
        expected += r"\| " + step + r" \| Completed \| " + duration + r" \|\n"
    expected += r"\| Time taken \| \| " + duration + r" \|"
    # Some completed runs end at the duration row. Only the known help text may follow.
    help_text = r"(?:\n\n" + re.escape(_ELAPSED_HELP) + r")?"
    expected += r"(?:\n\| Recorded elapsed \| \| " + duration + r" \|" + help_text + r")?"
    if re.fullmatch(expected, output["summary"]) is None:
        raise ValueError("inconsistent review evidence")


def _result(check, association_source, original, terminal, pending, publication_edits, structured, review_url):
    completed = _time(original["editedAt"])
    rich_body = structured.get("rich_summary_body")
    publication = min((node for node, timestamp in publication_edits
                       if abs((_time(check["completed_at"]) - timestamp).total_seconds()) <= 5),
                      key=lambda node: _time(node["editedAt"]))
    return {"check_run_id": check["id"], "check_pr_association": association_source,
            "terminal_edit_id": original["id"], "latest_edit_id": terminal["id"], "pending_edit_id": pending["id"],
            "publication_edit_id": publication["id"], "publication_at": publication["editedAt"],
            "completed_at": min(completed, _time(check["completed_at"])).isoformat().replace("+00:00", "Z"),
            "summary_run_id": structured["run_id"], "review_url": review_url,
            "summary_body": structured["summary_body"],
            **({"rich_summary_body": rich_body} if rich_body is not None else {})}


def _verify_quoted_run(structured, checks, head):
    if "governance_run" not in structured:
        return
    matches = [run for run in checks if str(run.get("id")) == structured["governance_run"]]
    if len(matches) != 1:
        raise ValueError("missing or ambiguous governance run")
    run = matches[0]
    if (type(run["id"]) is not int or run["name"] != "governance/review" or run["head_sha"] != head
        or run["app"]["id"] != 6231130 or run["app"]["slug"] != "jscraik-governance"
        or run["status"] != "completed" or run["conclusion"] != "success"):
        raise ValueError("quoted governance failure remains unverified")


def _bind(nodes, structured, checks, entry, pr, slug, head):
    _verify_quoted_run(structured, checks, head)
    versions, rich, pending = _review_edits(nodes, structured, slug, pr, head)
    _verify_editors(nodes, pending, pr, head)
    original = versions[-1]
    started, completed = _time(pending["editedAt"]), _time(original["editedAt"])
    if started >= completed:
        raise ValueError("inconsistent review evidence")
    publications = _publication_edits(versions, rich, structured.get("rich_summary_body"), completed)
    check = _temporal_match(checks, publications)
    url = _review_url(check, slug, pr, structured)
    _verify_check(check, head, started)
    source = _association(check, entry, pr, slug, head)
    _verify_output(url, check["output"])
    return _result(check, source, original, nodes[0], pending, publications, structured, url)


def native_check_binding(entry: dict, structured: dict, history: dict, checks: list, pr: dict, slug: str, head: str) -> dict | None:
    """Validate one native check. A null association still needs separate proof."""
    try:
        _verify_author(entry, structured, history)
        nodes = _edits(entry, history)
        _verify_latest(nodes, structured, entry)
        return _bind(nodes, structured, checks, entry, pr, slug, head)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return None


def verify_publication(versions, structured, time):
    if len(versions) != 2 or versions[1]["diff"] != structured["first_body"]:
        raise ValueError("inconsistent original review")
    if versions[0]["diff"] != structured["summary_body"]:
        raise ValueError("changed risk publication")
    delay = time(versions[0]["editedAt"]) - time(versions[1]["editedAt"])
    if not 0 < delay.total_seconds() <= 5:
        raise ValueError("invalid publication interval")
    return versions
