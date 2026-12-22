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


class Cancellation:
    def __init__(self):
        self.pending = None
        self.reading = False

    def request(self, signum, _frame):
        if self.pending is None:
            self.pending = signum
            if self.reading:
                self.raise_pending()

    def raise_pending(self):
        if self.pending == signal.SIGINT:
            raise KeyboardInterrupt
        if self.pending is not None:
            raise SystemExit(128 + self.pending)

    def communicate(self, child, timeout):
        try:
            self.reading = True
            self.raise_pending()
            return child.communicate(timeout=timeout)
        finally:
            self.reading = False


def execute(command, home, timeout):
    cancellation = Cancellation()
    previous = {
        signum: signal.signal(signum, cancellation.request)
        for signum in (signal.SIGINT, signal.SIGTERM)
    }
    try:
        result = launch(command, home, timeout, cancellation)
        cancellation.raise_pending()
        return result
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def launch(command, home, timeout, cancellation):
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
        return collect(child, timeout, cancellation)


def stop_group(pid):
    """Kill the browser and any helpers left in its session."""
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def late_stderr(child):
    """Collect what a stopped browser wrote, even if an escaped helper holds the pipes."""
    try:
        return child.communicate(timeout=5)[1]
    except subprocess.TimeoutExpired as late:
        return late.stderr or b""


def collect(child, timeout, cancellation):
    try:
        out, err = cancellation.communicate(child, timeout)
    except subprocess.TimeoutExpired:
        stop_group(child.pid)
        known = classify(late_stderr(child))
        return ("timeout" if known == "unknown_failure" else known), None
    finally:
        stop_group(child.pid)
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
