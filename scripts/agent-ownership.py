"""Coordinate participating Dots writers across linked worktrees on one machine."""

import argparse
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def git(*args):
    """Read repository identity or staged paths, preserving Git's errors."""
    result = subprocess.run(["git", *args], capture_output=True, check=True)
    return os.fsdecode(result.stdout)


def candidate():
    """Use physical checkout and common Git locations across linked worktrees."""
    return {
        "checkout": str(
            Path(git("rev-parse", "--show-toplevel").rstrip("\n")).resolve()
        ),
        "branch": git("symbolic-ref", "--quiet", "HEAD").strip(),
        "head": git("rev-parse", "--verify", "HEAD").strip(),
    }


def scope(path):
    """Reject ambiguous relative names and aliases. Use exact Git spelling."""
    root = Path.cwd().resolve()
    value = Path(path)
    if not path or value.is_absolute() or ".." in value.parts or path != str(value):
        raise ValueError(f"expected a canonical relative path: {path!r}")
    if (root / value).resolve() != root / value or ".git" in path.casefold().split("/"):
        raise ValueError(
            f"symlinks and Git metadata are outside the write scope: {path!r}"
        )
    return value


def require_owner(record, task):
    if not record or record["owner"] != task:
        raise ValueError("task does not own this assignment")
    if record["checkout"] != candidate()["checkout"]:
        raise ValueError("return to the owning checkout")


def require_current(record):
    if record["next"] is not None:
        raise ValueError("handoff pending, no writes allowed")
    if any(record[key] != value for key, value in candidate().items()):
        raise ValueError(
            "branch or HEAD changed, review the candidate before reclaiming"
        )


def check_paths(record, paths):
    """Validate every intended write, including both sides of staged renames."""
    owned = [scope(p) for p in record["paths"]]
    for path in paths:
        if not any(scope(path).is_relative_to(parent) for parent in owned):
            raise ValueError(f"outside assigned paths: {path!r}")


def claim(task, paths):
    for path in paths:
        scope(path)
    identity = candidate()
    return dict(identity, owner=task, paths=paths, next=None)


def snapshot():
    """Fingerprint tracked diffs and nonignored untracked names and metadata."""
    digest = hashlib.sha256()
    for flags in ([], ["--cached"]):
        diff = git("diff", "--binary", "--no-ext-diff", "--no-textconv", *flags, "--")
        digest.update(hashlib.sha256(os.fsencode(diff)).digest())
    for name in git("ls-files", "-zo", "--exclude-standard").split("\0")[:-1]:
        info = os.lstat(name)
        stamp = (name, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        digest.update(json.dumps(stamp).encode())
    return digest.hexdigest()


def accept(record, task):
    if record["next"] != task or record["owner"] == task:
        raise ValueError("no matching handoff offer")
    result = dict(record, owner=task, next=None)
    require_current(result)
    if result.pop("snapshot") != snapshot():
        raise ValueError(
            "work changed during handoff, cancel and inspect before offering again"
        )
    return result


def transfer(record, args):
    if args.action == "accept":
        return accept(record, args.task)
    if args.action == "cancel":
        if record["next"] is None:
            raise ValueError("no pending offer")
        record.pop("snapshot")
        return dict(record, next=None)
    require_current(record)
    if args.successor == args.task:
        raise ValueError("handoff requires another task")
    return dict(record, next=args.successor, snapshot=snapshot())


def recovery_status(path: Path, record: dict | None) -> dict | None:
    if record is None:
        return None
    # Each atomic save replaces the file, even for a claim with identical fields.
    info = path.lstat()
    return {"claim": record, "revision": [info.st_dev, info.st_ino, info.st_ctime_ns]}


def recover(path: Path, record: dict | None, args: argparse.Namespace) -> None:
    """Allow an authorised operator to clear the reservation they inspected."""
    if record is None:
        raise ValueError("no assignment to recover")
    if recovery_status(path, record) != args.expected:
        raise ValueError(
            "assignment changed; inspect status and confirm authority again"
        )


def update(record, args):
    if record is None:
        if args.action != "claim":
            raise ValueError("no assignment")
        return claim(args.task, args.paths)
    if args.action != "accept":
        require_owner(record, args.task)
    if args.action == "claim":
        raise ValueError("release the current assignment first")
    if args.action == "release":
        if record["next"] is not None:
            raise ValueError("cannot release a pending handoff")
        return None
    return transfer(record, args)


def save(path, record):
    """Publish one whole assignment under the common directory lock."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w") as out:
        json.dump(record, out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)


def validate_record(data):
    keys = {"owner", "branch", "checkout", "head", "paths", "next"}
    if isinstance(data, dict) and data.get("next") is not None:
        keys.add("snapshot")
    if not isinstance(data, dict) or set(data) != keys:
        raise ValueError("invalid assignment fields")
    for key in ("owner", "branch", "checkout", "head"):
        if not isinstance(data[key], str) or not data[key].strip():
            raise ValueError(f"invalid assignment {key}")
    if data["next"] is not None and not isinstance(data["next"], str):
        raise ValueError("invalid successor")
    validate_paths(data["paths"])


def validate_paths(paths):
    if (
        not isinstance(paths, list)
        or not paths
        or not all(isinstance(p, str) and p for p in paths)
    ):
        raise ValueError("expected assigned paths")


def read_record(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd) as stream:
        data = json.load(stream)
    if data is not None:
        validate_record(data)
    return data


def guard(record):
    """Leave ordinary commits alone until a coordinator reserves this repository."""
    if record is None:
        return
    require_current(record)
    paths = git("diff", "--cached", "--no-renames", "--name-only", "-z", "--")
    check_paths(record, paths.split("\0")[:-1])


def check_assignment(record, args) -> None:
    require_owner(record, args.task)
    require_current(record)
    check_paths(record, args.paths)


def persist_update(path, record, args):
    if args.action == "recover":
        recover(path, record, args)
        record = None
    else:
        record = update(record, args)
    save(path, record)
    return record


def dispatch(path, args):
    record = read_record(path)
    if args.action == "guard":
        return guard(record)
    if args.action == "check":
        check_assignment(record, args)
    elif args.action == "status" and args.recovery:
        record = recovery_status(path, record)
    elif args.action != "status":
        record = persist_update(path, record, args)
    print(json.dumps(record, sort_keys=True))


def task_name(value):
    if not value.strip() or not value.isprintable():
        raise argparse.ArgumentTypeError("expected a nonempty task name")
    return value


ACTIONS = (
    "guard",
    "claim",
    "check",
    "offer",
    "accept",
    "cancel",
    "release",
)


def add_recovery_command(commands: argparse._SubParsersAction) -> None:
    status = commands.add_parser("status")
    status.add_argument(
        "--recovery", action="store_true", help="include a recovery revision"
    )
    command = commands.add_parser("recover", help="clear an unavailable writer's claim")
    command.add_argument(
        "--confirm-authorized-no-writer",
        action="store_true",
        required=True,
        help="attest that Jamie authorised recovery and you verified no writer remains",
    )
    command.add_argument(
        "expected", type=json.loads, help="inspected status --recovery JSON"
    )


def arguments():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="action", required=True)
    add_recovery_command(commands)
    for action in ACTIONS:
        command = commands.add_parser(action)
        if action != "guard":
            command.add_argument("task", type=task_name)
        if action in {"claim", "check"}:
            command.add_argument("paths", nargs="+")
        if action == "offer":
            command.add_argument("successor", type=task_name)
    return cli.parse_args()


def locked_dispatch(args):
    root = Path(git("rev-parse", "--show-toplevel").rstrip("\n")).resolve()
    os.chdir(root)
    common = Path(git("rev-parse", "--git-common-dir").rstrip("\n")).resolve()
    directory = os.open(common, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        dispatch(common / "dots-agent-owner.json", args)
    finally:
        os.close(directory)


def main():
    args = arguments()
    try:
        locked_dispatch(args)
    except (
        ValueError,
        KeyError,
        TypeError,
        OSError,
        RuntimeError,
        subprocess.CalledProcessError,
    ) as error:
        sys.exit(f"ownership check failed: {error}")


if __name__ == "__main__":
    main()
