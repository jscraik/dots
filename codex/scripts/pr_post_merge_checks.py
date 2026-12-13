"""Validate post-merge evidence without performing provider or Git operations."""

from __future__ import annotations

import argparse
import hashlib
import re


def merged_refs(args: argparse.Namespace, pr: dict, sha_pattern: re.Pattern) -> tuple:
    expected_url = f"https://github.com/{args.repo}/pull/{args.pr}"
    record = pr.get("mergeCommit")
    head, base = (pr.get("headRefOid"), pr.get("baseRefOid"))
    merge = record.get("oid") if isinstance(record, dict) else None
    valid_refs = all(isinstance(sha, str) and sha_pattern.fullmatch(sha) for sha in (head, base, merge))
    if (
        pr.get("url") != expected_url
        or pr.get("number") != args.pr
        or pr.get("state") != "MERGED"
        or pr.get("baseRefName") != args.base
        or not valid_refs
    ):
        raise ValueError("merged PR identity is invalid")
    return head, base, merge


def original_comment(source: dict, args: argparse.Namespace, head: str) -> None:
    if (
        source.get("author") != {"login": "coderabbitai", "__typename": "Bot"}
        or source.get("originalCommit") != {"oid": head}
        or (not isinstance(source.get("body"), str))
        or (not source["body"])
        or (source.get("id") != args.source_comment)
        or (hashlib.sha256(source["body"].encode()).hexdigest() != args.source_sha256)
    ):
        raise ValueError("original current-head CodeRabbit comment is unproved")


def _valid_comments(nodes: object) -> bool:
    return isinstance(nodes, list) and bool(nodes) and all(isinstance(item, dict) for item in nodes)


def complete_thread(thread: dict, args: argparse.Namespace, head: str, resolved: bool) -> None:
    expected = {"url": f"https://github.com/{args.repo}/pull/{args.pr}", "number": args.pr, "headRefOid": head}
    comments = thread.get("comments", {})
    nodes = comments.get("nodes")
    if (
        thread.get("id") != args.thread
        or thread.get("isResolved") is not resolved
        or thread.get("isOutdated") is not False
        or thread.get("pullRequest") != expected
        or (comments.get("pageInfo", {}).get("hasNextPage") is not False)
        or not _valid_comments(nodes)
    ):
        raise ValueError("thread identity, completeness or state is unproved")
    original_comment(nodes[0], args, head)


def commit_association(pages: list, args: argparse.Namespace) -> None:
    if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
        raise ValueError("commit PR inventory is malformed")
    entries = [item for page in pages for item in page]
    expected_url = f"https://github.com/{args.repo}/pull/{args.pr}"
    if (
        len(entries) != 1
        or not isinstance(entries[0], dict)
        or entries[0].get("number") != args.pr
        or (entries[0].get("html_url") != expected_url)
    ):
        raise ValueError(
            "deleted-branch run requires one authenticated commit-associated PR"
        )


def successful_run(run: dict, args: argparse.Namespace, head: str, run_url: str) -> None:
    if (
        type(run.get("id")) is not int
        or run.get("id") != args.run
        or run.get("head_sha") != head
        or (run.get("event") != "pull_request")
        or (run.get("status") != "completed")
        or (run.get("conclusion") != "success")
        or (run.get("html_url") != run_url)
        or (run.get("repository", {}).get("full_name") != args.repo)
    ):
        raise ValueError("successful immutable reviewed-head CI run is unproved")


def linked_job(pr: dict, run_url: str) -> str:
    linked = [
        item
        for item in pr["statusCheckRollup"]
        if item.get("__typename") == "CheckRun"
        and item.get("name") == "validate"
        and (item.get("conclusion") == "SUCCESS")
        and re.fullmatch(re.escape(run_url) + "/job/[0-9]+", item.get("detailsUrl", ""))
    ]
    if len(linked) != 1:
        raise ValueError("validation check is not uniquely bound to the successful run")
    return linked[0]["detailsUrl"]


def successful_job(job: dict, job_id: int, args: argparse.Namespace, head: str, job_url: str) -> None:
    if (
        job.get("id") != job_id
        or job.get("run_id") != args.run
        or job.get("head_sha") != head
        or (job.get("html_url") != job_url)
        or (job.get("status") != "completed")
        or (job.get("conclusion") != "success")
        or (not isinstance(job.get("steps"), list))
    ):
        raise ValueError("successful immutable validation job is unproved")


def step_number(steps: list, name: str) -> int:
    matches = [step for step in steps if isinstance(step, dict) and step.get("name") == name]
    if (
        len(matches) != 1
        or matches[0].get("status") != "completed"
        or matches[0].get("conclusion") != "success"
        or (type(matches[0].get("number")) is not int)
    ):
        raise ValueError(
            "required validation command was missing, ambiguous, skipped or unsuccessful"
        )
    return matches[0]["number"]


def verify_replies(thread: dict, body: str, actor: dict) -> None:
    reply_count = 0
    for item in thread["comments"]["nodes"][1:]:
        if (
            item.get("body") != body
            or item.get("author", {}).get("login") != actor["login"]
            or (not isinstance(item.get("id"), str))
            or (not item["id"])
        ):
            raise ValueError(
                "later thread comments are not covered by the evidence-only disposition"
            )
        reply_count += 1
    if reply_count > 1:
        raise ValueError("multiple matching evidence replies; thread left unresolved")


def owns_reply(snapshot: dict, item: dict) -> bool:
    return (
        isinstance(item.get("id"), str)
        and bool(item["id"])
        and (item.get("body") == snapshot["reply"])
        and (item.get("author", {}).get("login") == snapshot["actor"]["login"])
    )


def existing_reply(snapshot: dict) -> bool:
    replies = snapshot["thread"]["comments"]["nodes"][1:]
    if not all(owns_reply(snapshot, item) for item in replies):
        raise ValueError("existing evidence reply identity is unproved")
    if len(replies) > 1:
        raise ValueError("multiple matching evidence replies; thread left unresolved")
    return bool(replies)


def verify_reply(snapshot: dict, current: dict, posted: object) -> None:
    nodes = snapshot["thread"]["comments"]["nodes"]
    updated = current["thread"]["comments"]["nodes"]
    additions = updated[len(nodes):]
    if (
        current != dict(snapshot, thread=current["thread"])
        or updated[:len(nodes)] != nodes
        or sum(owns_reply(snapshot, item) for item in updated[1:]) != 1
        or not isinstance(posted, str) or not posted
        or len(additions) != 1
        or not isinstance(additions[0].get("id"), str)
        or additions[0]["id"] != posted
        or not owns_reply(snapshot, additions[0])
    ):
        raise ValueError("reply readback or evidence changed; thread left unresolved")


def validate_target(args: argparse.Namespace) -> None:
    if (
        not re.fullmatch("[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo)
        or not re.fullmatch("PRRT_[A-Za-z0-9_-]+", args.thread)
        or (not re.fullmatch("PRRC_[A-Za-z0-9_-]+", args.source_comment))
        or (not re.fullmatch("[0-9a-f]{64}", args.source_sha256))
        or (args.pr <= 0)
        or (args.run <= 0)
        or (args.base != "main")
    ):
        raise ValueError("invalid bounded reconciliation target")
