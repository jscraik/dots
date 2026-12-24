"""Run the reviewed npm desktop test once from the user's macOS Terminal."""

import argparse
from contextlib import suppress
import json
import os
from pathlib import Path
import re
import runpy
import signal
import subprocess
import sys
import tempfile

STATUS_ARGS = (
    "status",
    "--porcelain",
    "--untracked-files=all",
    "--ignore-submodules=none",
)
VERIFICATION_ERRORS = (
    ValueError,
    OSError,
    KeyError,
    TypeError,
    subprocess.CalledProcessError,
)


def git(root, *args):
    return subprocess.check_output(
        ["git", *args], cwd=root, text=True, env={"PATH": os.defpath}
    ).strip()


def check_source(root, head):
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head):
        raise ValueError("Supply the full commit ID.")
    if Path(git(root, "rev-parse", "--show-toplevel")).resolve() != root:
        raise ValueError("Run at the project root.")
    if git(root, "rev-parse", "HEAD") != head:
        raise ValueError("HEAD differs from the requested commit.")
    if git(root, *STATUS_ARGS):
        raise ValueError(
            "The checkout has changes. Preserve them and use a clean checkout."
        )


def manifest(root, name):
    raw = git(root, "show", "HEAD:" + name)
    if (root / name).is_symlink() or (root / name).read_text().strip() != raw:
        raise ValueError("The on-disk manifest differs from the commit.")
    return json.loads(raw)


def expected_version(root):
    script = manifest(root, "package.json")["scripts"]["test:desktop"]
    if not isinstance(script, str) or not script.strip():
        raise ValueError("Missing test:desktop script.")
    lock = manifest(root, "package-lock.json")
    version = lock.get("packages", {}).get("node_modules/electron", {}).get(
        "version"
    ) or lock.get("dependencies", {}).get("electron", {}).get("version")
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:-[\w.-]+)?", version):
        raise ValueError("Expected an exact locked Electron version.")
    return "v" + version


def sibling(name):
    return runpy.run_path(str(Path(__file__).with_name(name)))


def guarded(command):
    browser = sibling("browser-server.py")
    home = browser["account_home"]()
    return browser["guarded"](
        [home / name for name in browser["SECRET_PATHS"]], command
    )


def bounded(command, root, env, output, timeout):
    """Run one command, and leave none of its processes behind if it is stopped."""
    cancellation = sibling("check-browser.py")["Cancellation"]()
    # A signal during startup waits until the child can be stopped too.
    previous = {
        signum: signal.signal(signum, cancellation.request)
        for signum in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM)
    }
    try:
        return launch(command, root, env, output, timeout, cancellation)
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
        cancellation.raise_pending()


def launch(command, root, env, output, timeout, cancellation):
    with subprocess.Popen(
        command,
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=output,
        text=True,
        start_new_session=True,
    ) as child:
        stdout = communicate(child, timeout, cancellation)
        return subprocess.CompletedProcess(command, child.returncode, stdout)


def communicate(child, timeout, cancellation):
    try:
        return cancellation.communicate(child, timeout)[0]
    except BaseException:
        with suppress(ProcessLookupError):
            os.killpg(child.pid, signal.SIGKILL)
        raise


def execute(root, env, command, capture=False):
    output = subprocess.PIPE if capture else sys.stderr
    return bounded(guarded(command), root, env, output, 30 if capture else 300)


def desktop(root, head, env, report):
    version = expected_version(root)
    report["stage"] = "startup"
    probe = execute(
        root, env, [str(root / "node_modules/.bin/electron"), "--version"], True
    )
    if probe.returncode:
        return probe.returncode
    if probe.stdout.strip() != version:
        raise ValueError("Electron does not match the lockfile.")
    report["electron"] = version
    check_source(root, head)
    report["stage"] = "test:desktop"
    return run_suite(root, env, report["suite_access"])


def run_suite(root, env, access):
    command = ["npm", "run", "test:desktop"]
    if access == "trusted-terminal":
        print("Trusted suite uses normal Terminal file access.", file=sys.stderr)
        return bounded(command, root, env, sys.stderr, 300).returncode
    return execute(root, env, command).returncode


def verify(root, head, report):
    with tempfile.TemporaryDirectory(prefix="dots-electron-") as home:
        env = {"HOME": home, "TMPDIR": home, "PATH": os.environ["PATH"]}
        code = desktop(root, head, env, report)
    report["exit"] = code
    check_source(root, head)
    report["status"] = "fail" if code else "pass"
    return code if code >= 0 else 128 - code


def arguments():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--head", required=True)
    parser.add_argument(
        "--trusted-terminal",
        action="store_true",
        help="Allow the reviewed npm suite normal Terminal file access for this run only.",
    )
    return parser.parse_args()


def main():
    args = arguments()
    report = {"status": "blocked", "stage": "preflight"}
    try:
        return run(args, report)
    except (KeyboardInterrupt, subprocess.TimeoutExpired):
        print("Desktop check interrupted or timed out.", file=sys.stderr)
        return 2
    except VERIFICATION_ERRORS as error:
        print("Verification blocked:", error, file=sys.stderr)
        return 2
    finally:
        print("ELECTRON_RESULT=" + json.dumps(report, separators=(",", ":")))


def run(args, report):
    if sys.platform != "darwin":
        raise ValueError("Use macOS Terminal.")
    root = args.project.resolve(strict=True)
    check_source(root, args.head)
    report["suite_access"] = "trusted-terminal" if args.trusted_terminal else "guarded"
    report["head"] = args.head
    return verify(root, args.head, report)


if __name__ == "__main__":
    sys.exit(main())
