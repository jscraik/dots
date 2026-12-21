"""Check Chromium startup once or classify a saved failure without launching a browser."""

import argparse
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile


BLANK = b"<html><head></head><body></body></html>"
MACH_DENIAL = re.compile(
    rb"bootstrap_check_in\s+org\.chromium\.Chromium\.MachPortRendezvousServer\.\d+:"
    rb"\s+Permission denied \(1100\)"
)
ADVICE = {
    "ok": "Blank page rendered in isolation. Run the suite separately on this runner.",
    "mach_registration_denied": "Stop retries. Compare the same binary in Terminal or an approved runner.",
    "iab_owner_conflict": "Check the active Desktop task and sidebar ownership before testing CDP.",
    "missing": "Check the runner's pinned Chromium executable path.",
    "not_executable": "Check file type and execute permissions.",
    "timeout": "Inspect browser startup on this runner.",
    "unexpected_dom": "The browser exited normally without rendering the expected blank page.",
    "launch_error": "Check executable compatibility and temporary directory access.",
    "unknown_failure": "Review local diagnostics. No known browser failure signature matched.",
}


def classify(stderr):
    if MACH_DENIAL.search(stderr):
        return "mach_registration_denied"
    if b"IAB browser belongs to another task." in stderr:
        return "iab_owner_conflict"
    return "unknown_failure"


def execute(command, home, timeout):
    env = {"HOME": home, "TMPDIR": home, "PATH": os.defpath}
    with subprocess.Popen(
        command,
        cwd=home,
        env=env,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as child:
        return collect(child, timeout)


def collect(child, timeout):
    try:
        out, err = child.communicate(timeout=timeout)
    except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        child.wait()
        if isinstance(error, KeyboardInterrupt):
            raise
        return "timeout", None
    if child.returncode:
        return classify(err), child.returncode
    return ("ok" if out.strip() == BLANK else "unexpected_dom"), 0


def probe(binary, timeout):
    if not binary.exists():
        return "missing", None
    if not binary.is_file() or not os.access(binary, os.X_OK):
        return "not_executable", None
    with tempfile.TemporaryDirectory(prefix="dots-browser-") as home:
        return execute(blank_command(binary, home), home, timeout)


def blank_command(binary, home):
    return [
        str(binary),
        "--headless",
        "--disable-background-networking",
        "--no-first-run",
        f"--user-data-dir={home}/profile",
        "--dump-dom",
        "about:blank",
    ]


def add_modes(parser):
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--chromium",
        type=Path,
        help="Absolute path to a trusted Chromium binary (macOS/Linux)",
    )
    mode.add_argument(
        "--diagnose",
        action="store_true",
        help="Classify one failure from stdin, never report success",
    )


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    add_modes(parser)
    parser.add_argument("--timeout", type=int, default=15, metavar="SECONDS")
    args = parser.parse_args()
    if args.chromium and (os.name != "posix" or not args.chromium.is_absolute()):
        parser.error("Provide an absolute executable path on a POSIX runner")
    if not 1 <= args.timeout <= 120:
        parser.error("Timeout must be between 1 and 120 seconds")
    return args


def main():
    args = arguments()
    try:
        if args.diagnose:
            status, code = classify(sys.stdin.buffer.read(1024 * 1024)), None
        else:
            status, code = probe(args.chromium, args.timeout)
    except OSError:
        status, code = "launch_error", None
    print(json.dumps({"status": status, "returncode": code, "advice": ADVICE[status]}))
    return int(status != "ok")


if __name__ == "__main__":
    sys.exit(main())
