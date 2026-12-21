"""Serve headless Chromium to a sandboxed Playwright client, with secret paths denied."""

import argparse
import os
from pathlib import Path
import pwd
import shutil
import signal
import subprocess
import sys
import tempfile


SANDBOX_EXEC = "/usr/bin/sandbox-exec"
SECRET_PATHS = (".codex/.env", ".codex/auth.json", ".ssh", ".aws")
SERVER = """
const [playwright, executablePath] = process.argv.slice(1);
require(playwright).chromium.launchServer({ executablePath, host: '127.0.0.1' })
  .then((server) => console.log('BROWSER_WS=' + server.wsEndpoint()))
  .catch((error) => { console.error(error.message); process.exit(1); });
"""


def guarded(denied, command):
    """Wrap a command so it and its children cannot read or write the denied paths."""
    rules = ["(version 1)", "(allow default)"]
    defines = []
    for index, path in enumerate(denied):
        # Seatbelt matches resolved paths; parameters avoid quoting them into the profile.
        defines += ["-D", f"DENY{index}={os.path.realpath(path)}"]
        rules.append(f'(deny file-read* file-write* (subpath (param "DENY{index}")))')
    return [SANDBOX_EXEC, *defines, "-p", "".join(rules), *command]


def account_home():
    # HOME is caller controlled; the account record names where the secrets really are.
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--playwright", type=Path, required=True,
                        help="playwright-core directory, the same version as the client")
    parser.add_argument("--chromium", type=Path, required=True,
                        help="trusted chromium-headless-shell executable")
    parser.add_argument("--deny", type=Path, action="append", default=[],
                        help="another file or directory to deny; repeatable")
    args = parser.parse_args()
    if not (args.playwright / "package.json").is_file():
        parser.error("--playwright must name a playwright-core directory")
    if not args.chromium.is_file() or not os.access(args.chromium, os.X_OK):
        parser.error("--chromium must name an executable file")
    return args


def stop(signum, _frame):
    raise SystemExit(128 + signum)


def serve(command):
    with tempfile.TemporaryDirectory(prefix="dots-browser-server-") as home:
        # A minimal environment keeps exported credentials away from the server.
        env = {"HOME": home, "TMPDIR": home, "PATH": os.defpath}
        with subprocess.Popen(command, cwd=home, env=env, stdin=subprocess.DEVNULL) as server:
            try:
                return server.wait()
            except KeyboardInterrupt:
                return 0
            finally:
                server.terminate()


def main():
    args = arguments()
    node = shutil.which("node")
    if sys.platform != "darwin" or not node:
        print("This server needs macOS and node on PATH.", file=sys.stderr)
        return 2
    denied = [account_home() / name for name in SECRET_PATHS] + args.deny
    command = guarded(denied, [node, "-e", SERVER, str(args.playwright.resolve()),
                               str(args.chromium.resolve())])
    signal.signal(signal.SIGTERM, stop)
    return serve(command)


if __name__ == "__main__":
    sys.exit(main())
