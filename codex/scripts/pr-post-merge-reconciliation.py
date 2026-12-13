"""Close one merged-PR evidence thread without asserting retrospective readiness."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
from datetime import UTC, datetime
from pathlib import Path


def _fixture_scope():
    import importlib.util
    from pathlib import Path

    directory = Path(__file__).resolve().parent
    if directory.name == "hook-governance":
        directory = directory.parent
    spec = importlib.util.spec_from_file_location(
        "dots_helper_scope", directory / "helper_fixture_scope.py"
    )
    scope = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scope)
    return scope


def _fixture_args(arguments):
    return _fixture_scope().admit_file(__file__, arguments)


def _fixture_resource(value):
    return _fixture_scope().resource(value)


def _fixture_text(text):
    from pathlib import Path

    directory = Path(__file__).resolve().parent
    if directory.name == "hook-governance":
        directory = directory.parent
    policy = directory.parent
    return (
        text.replace("@POLICY_SOURCE@", str(policy))
        .replace("@REPO@", str(policy.parent))
        .replace("@HOME@", str(Path.home()))
    )


def _fixture_open(*args, **kwargs):
    return _fixture_scope().fixture_open(*args, **kwargs)


sys.path.insert(0, str(Path(__file__).resolve().parent))
SPEC = importlib.util.spec_from_file_location(
    "post_merge_gate", Path(__file__).with_name("pr-readiness.py")
)
assert SPEC and SPEC.loader
GATE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GATE)
SCHEMA = "post-merge-thread/v1"
WORKFLOW_SHA256 = "db23311dc79e9346b07108f5f7d0311e113a80945ebe457967fa0f3ee488724e"
COMMAND_STEPS = {
    "Quality and schema checks": "quality",
    "Full tests (two isolated workers and slow-test report)": "tests",
    "Build source and wheel": "build",
    "Installed public API and CLI proof": "installed",
    "Diff hygiene": "diff",
}
THREAD_QUERY = "query($id:ID!) { node(id:$id) { ... on PullRequestReviewThread {\n id isResolved isOutdated pullRequest { url number headRefOid }\n comments(first:100) { pageInfo { hasNextPage } nodes {\n id body url author { login __typename } originalCommit { oid }\n } } } } }"
REPLY_QUERY = "mutation($threadId:ID!,$body:String!){addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$threadId,body:$body}){comment{id}}}"
RESOLVE_QUERY = "mutation($threadId:ID!){resolveReviewThread(input:{threadId:$threadId}){thread{id}}}"


def read_json(root: Path, command: list[str]) -> dict:
    """Reject failed transport, GraphQL errors and non-object responses."""
    value = json.loads(GATE.run_command(command, root).stdout)
    if not isinstance(value, dict) or value.get("errors"):
        raise ValueError("invalid or failed provider response")
    return value


def git(root: Path, *args: str) -> str:
    """Use the existing bounded Git transport."""
    return GATE.run_command(["git", *args], root).stdout.strip()


def _load_checks():
    path = Path(__file__).resolve().with_name("pr_post_merge_checks.py")
    spec = importlib.util.spec_from_file_location("pr_post_merge_checks", path)
    if spec is None or spec.loader is None:
        raise ImportError("Post-merge evidence checks unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CHECKS = _load_checks()


def _verify_checkout(root: Path, args: argparse.Namespace, merge: str) -> None:
    slug, error = GATE.repository_slug(root)
    if error or slug != args.repo or GATE.dirty_lane(root)["status"] != "pass":
        raise ValueError("repository identity or clean accepted checkout is unproved")
    if git(root, "rev-parse", "HEAD") != merge:
        raise ValueError("checkout must equal the accepted merge commit")
    remote = git(root, "ls-remote", "origin", f"refs/heads/{args.base}").split()
    if len(remote) != 2 or remote != [merge, f"refs/heads/{args.base}"]:
        raise ValueError("selected accepted remote base must equal the merge")


def check_identity(root: Path, args: argparse.Namespace, pr: dict) -> dict:
    """Require an accepted exact squash tree, independent of deleted branches."""
    head, base, merge = CHECKS.merged_refs(args, pr, GATE.SHA_RE)
    _verify_checkout(root, args, merge)
    if git(root, "rev-list", "--parents", "-n", "1", merge).split() != [merge, base]:
        raise ValueError(
            "only a single-parent merge with the immutable original base is supported"
        )
    tree = git(root, "rev-parse", f"{head}^{{tree}}")
    if tree != git(root, "rev-parse", f"{merge}^{{tree}}"):
        raise ValueError("complete reviewed and accepted trees differ")
    return {"reviewed_head": head, "original_base": base, "merge": merge, "tree": tree}


def read_thread(
    root: Path, args: argparse.Namespace, head: str, *, resolved: bool = False
) -> dict:
    """Bind the complete bounded thread to this PR and reviewed commit."""
    value = read_json(root, ["gh", "api", "graphql", "-f", f"query={THREAD_QUERY}", "-f", f"id={args.thread}"])
    thread = value.get("data", {}).get("node")
    if not isinstance(thread, dict):
        raise TypeError("thread is unavailable")
    CHECKS.complete_thread(thread, args, head, resolved)
    return thread


def _validate_workflow(root: Path, args: argparse.Namespace, run: dict) -> None:
    if type(run.get("workflow_id")) is not int or run["workflow_id"] <= 0:
        raise ValueError("workflow identity is missing")
    workflow = read_json(
        root, ["gh", "api", f"repos/{args.repo}/actions/workflows/{run['workflow_id']}"]
    )
    path = ".github/workflows/validate.yml"
    if (
        run.get("path") != path
        or workflow.get("id") != run["workflow_id"]
        or workflow.get("path") != path
    ):
        raise ValueError("only the accepted validation workflow is supported")
    git(root, "cat-file", "-e", f"HEAD:{path}")


def validate_run(root: Path, args: argparse.Namespace, run: dict, head: str) -> None:
    """Bind validation to the accepted workflow and unambiguous PR association."""
    _validate_workflow(root, args, run)
    linked = run.get("pull_requests")
    if not isinstance(linked, list):
        raise TypeError("run PR association is unavailable")
    if linked:
        if (
            len(linked) != 1
            or not isinstance(linked[0], dict)
            or linked[0].get("number") != args.pr
        ):
            raise ValueError("run belongs to another or ambiguous PR")
        return
    _verify_commit_pulls(root, args, head)


def _verify_commit_pulls(root: Path, args: argparse.Namespace, head: str) -> None:
    command = ["gh", "api", f"repos/{args.repo}/commits/{head}/pulls", "--paginate", "--slurp"]
    pages = json.loads(GATE.run_command(command, root).stdout)
    CHECKS.commit_association(pages, args)


def _workflow_digest(root: Path, head: str) -> str:
    source = GATE.run_command(
        ["git", "show", f"{head}:.github/workflows/validate.yml"], root
    ).stdout
    digest = hashlib.sha256(source.encode()).hexdigest()
    if digest != WORKFLOW_SHA256:
        raise ValueError(
            "validation command mapping requires the supported immutable workflow"
        )
    return digest


def _verified_steps(job: dict) -> list[dict]:
    steps = []
    for name, phase in COMMAND_STEPS.items():
        steps.append({
            "number": CHECKS.step_number(job["steps"], name),
            "name": name,
            "command": f"bash scripts/validate-repository.sh {phase}",
            "outcome": "pass",
        })
    return steps


def command_evidence(
    root: Path, args: argparse.Namespace, head: str, job_url: str
) -> dict:
    """Bind exact commands to one supported immutable workflow and executed steps."""
    digest = _workflow_digest(root, head)
    job_id = int(job_url.rsplit("/", 1)[1])
    job = read_json(root, ["gh", "api", f"repos/{args.repo}/actions/jobs/{job_id}"])
    CHECKS.successful_job(job, job_id, args, head, job_url)
    return {
        "workflow_sha256": digest,
        "job_id": job_id,
        "job_url": job_url,
        "steps": _verified_steps(job),
    }


def _merged_pr(root: Path, args: argparse.Namespace) -> tuple[dict, dict]:
    fields = "number,url,state,headRefOid,baseRefName,baseRefOid,mergeCommit,statusCheckRollup"
    pr = read_json(
        root, ["gh", "pr", "view", str(args.pr), "--repo", args.repo, "--json", fields]
    )
    identity = check_identity(root, args, pr)
    head = identity["reviewed_head"]
    # The exact validate run and immutable workflow are authenticated below;
    # this preliminary gate rejects any visible failed or incomplete sibling.
    if GATE.observed_checks_lane(pr, head)["status"] != "pass":
        raise ValueError("all reported current-head checks must pass")
    return pr, identity


def _validation_run(root: Path, args: argparse.Namespace, head: str, pr: dict) -> tuple[dict, dict, str]:
    run = read_json(root, ["gh", "api", f"repos/{args.repo}/actions/runs/{args.run}"])
    run_url = f"https://github.com/{args.repo}/actions/runs/{args.run}"
    CHECKS.successful_run(run, args, head, run_url)
    validate_run(root, args, run, head)
    commands = command_evidence(root, args, head, CHECKS.linked_job(pr, run_url))
    return run, commands, run_url


def _reply_actor(root: Path) -> dict:
    actor = read_json(root, ["gh", "api", "user"])
    if (
        type(actor.get("id")) is not int
        or actor["id"] <= 0
        or (not isinstance(actor.get("login"), str))
    ):
        raise ValueError("authenticated reply actor is unavailable")
    return actor


def _reply_body(identity: dict, run_url: str, commands: dict) -> str:
    head = identity["reviewed_head"]
    return (
        f"Post-merge evidence closeout for {head}: validation run {run_url} completed successfully. The accepted merge {identity['merge']} has the identical complete Git tree. This records validation evidence for this thread only; it does not establish retrospective review or merge readiness.\n\n"
        + "\n".join(
            f"Command: `{step['command']}` -> pass" for step in commands["steps"]
        )
    )


def _snapshot(args, identity, run, commands, thread, actor, body) -> dict:
    return {
        "schema_version": SCHEMA,
        **_target(args),
        **identity,
        "run": args.run,
        "run_updated_at": run.get("updated_at"),
        "command_evidence": commands,
        "thread": thread,
        "actor": {"id": actor["id"], "login": actor["login"]},
        "reply": body,
        "reply_sha256": hashlib.sha256(body.encode()).hexdigest(),
        "acceptance_claims_proven": False,
        "allowed_mutations": ["thread_reply", "thread_resolve"],
    }


def _target(args: argparse.Namespace) -> dict:
    return {"repo": args.repo, "pr": args.pr, "base": args.base}


def collect(root: Path, args: argparse.Namespace, *, resolved: bool = False) -> dict:
    """Collect fresh merge, CI and thread evidence; grant no readiness claim."""
    pr, identity = _merged_pr(root, args)
    head = identity["reviewed_head"]
    run, commands, run_url = _validation_run(root, args, head, pr)
    thread = read_thread(root, args, head, resolved=resolved)
    actor = _reply_actor(root)
    body = _reply_body(identity, run_url, commands)
    CHECKS.verify_replies(thread, body, actor)
    return _snapshot(args, identity, run, commands, thread, actor, body)


def _verify_receipt(root: Path, args: argparse.Namespace, snapshot: dict) -> None:
    receipt = json.loads(_fixture_resource(args.receipt).read_text())
    if not isinstance(receipt, dict) or not isinstance(receipt.get("checked_at"), str):
        raise TypeError("receipt envelope is malformed")
    created = datetime.fromisoformat(receipt["checked_at"])
    age = (datetime.now(UTC) - created).total_seconds()
    if not 0 <= age <= 600 or receipt.get("evidence") != snapshot:
        raise ValueError("receipt is stale or does not match fresh evidence")
    if collect(root, args) != snapshot:
        raise ValueError("evidence changed before mutation")


def _post_reply(root: Path, args: argparse.Namespace, snapshot: dict) -> dict:
    result = read_json(root, [
        "gh", "api", "graphql", "-f", f"query={REPLY_QUERY}",
        "-f", f"threadId={args.thread}", "-f", f"body={snapshot['reply']}",
    ])
    reply = result.get("data", {}).get("addPullRequestReviewThreadReply", {})
    posted = reply.get("comment", {}).get("id")
    current = collect(root, args)
    CHECKS.verify_reply(snapshot, current, posted)
    return current


def _resolve(root: Path, args: argparse.Namespace, current: dict) -> None:
    read_json(root, [
        "gh", "api", "graphql", "-f", f"query={RESOLVE_QUERY}", "-f", f"threadId={args.thread}",
    ])
    final = collect(root, args, resolved=True)
    expected = json.loads(json.dumps(current))
    expected["thread"]["isResolved"] = True
    if final != expected:
        raise ValueError("evidence changed during resolution")


def _mutation_result(thread: str, outcome: str, error: Exception | None = None) -> dict:
    result = {
        "status": "pass" if error is None else "blocked",
        "thread": thread,
        "mutation_outcome": outcome,
        "acceptance_claims_proven": False,
    }
    if error is not None:
        result["error"] = str(error)
    return result


def execute(root: Path, args: argparse.Namespace, snapshot: dict) -> dict:
    """Recheck the complete snapshot, post the bound reply and verify resolution."""
    _verify_receipt(root, args, snapshot)
    existing = CHECKS.existing_reply(snapshot)
    outcome = "reply_requested_outcome_unknown"
    try:
        current = snapshot if existing else _post_reply(root, args, snapshot)
        outcome = "reply_verified"
        if collect(root, args) != current:
            raise ValueError("evidence changed before resolution")
        outcome = "resolution_requested_outcome_unknown"
        _resolve(root, args, current)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, GATE.CommandFailure) as exc:
        return _mutation_result(args.thread, outcome, exc)
    return _mutation_result(args.thread, "resolution_verified")


def _target_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--pr", type=int, required=True)
    parser.add_argument("--thread", required=True)
    parser.add_argument("--run", type=int, required=True)
    parser.add_argument("--source-comment", required=True)
    parser.add_argument("--source-sha256", required=True)


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    _target_arguments(parser)
    parser.add_argument("--evidence-only", action="store_true", required=True,
                        help="Operator independently adjudicated this exact source as a validation-evidence request only")
    parser.add_argument("--base", default="main")
    parser.add_argument("--receipt", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--write-receipt", action="store_true")
    mode.add_argument("--execute", action="store_true")
    return _fixture_args(parser.parse_args())


def _run(args: argparse.Namespace) -> dict:
    CHECKS.validate_target(args)
    root = args.repo_root.resolve(strict=True)
    if args.receipt.resolve().is_relative_to(root):
        raise ValueError("receipt must remain outside the accepted checkout")
    snapshot = collect(root, args)
    if args.execute:
        return execute(root, args, snapshot)
    if collect(root, args) != snapshot:
        raise ValueError("evidence changed during preflight")
    result = {"status": "pass", "evidence": snapshot, "checked_at": datetime.now(UTC).isoformat()}
    if args.write_receipt:
        _fixture_scope().output(args.receipt).write_text(json.dumps(result, indent=2) + "\n")
    return result


def main() -> int:
    args = _arguments()
    envelope = {"schema_version": SCHEMA, "service": "pr-post-merge-reconciliation", "acceptance_claims_proven": False}
    try:
        result = _run(args)
        print(json.dumps({**envelope, **result}, indent=2))
        return 0 if result["status"] == "pass" else 2
    except (ValueError, KeyError, TypeError, AttributeError, OSError, GATE.CommandFailure) as exc:
        print(json.dumps({**envelope, "status": "blocked", "error": str(exc)}))
        return 2


if __name__ == "__main__":
    _fixture_scope().admit_file(__file__)
    raise SystemExit(main())
