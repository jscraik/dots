"""Check portable CLI permissions offline, or diagnose the current shell explicitly."""

import argparse
import subprocess
import sys
import tomllib
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "codex/config.toml"
DOMAINS = {
    "gh": ("api.github.com", "github.com"),
    "wrangler": ("api.cloudflare.com",),
    "circleci": ("circleci.com",),
    "tessl": ("tessl.io", "get.tessl.io", "install.tessl.io"),
    "npm": ("registry.npmjs.org",),
    "uv": ("pypi.org", "files.pythonhosted.org"),
    "ollama": ("127.0.0.1", "localhost"),
}
ROOTS = (
    "Library/Preferences/.wrangler/logs",
    ".npm",
    ".cache/uv",
    ".pnpm-store",
    ".local/share/mise",
    ".tessl",
    ".local/share/tessl",
)
TOOLS = (
    "gh",
    "git",
    "wrangler",
    "op",
    "circleci",
    "tessl",
    "npm",
    "pnpm",
    "uv",
    "mise",
    "rsearch",
    "cloudflared",
    "docker",
    "ollama",
    "coderabbit",
    "node",
    "python3",
    "ruby",
    "cargo",
    "go",
)
SERVICES = (
    ("gh", "api", "user", "--silent"),
    ("wrangler", "whoami", "--json"),
    ("op", "whoami"),
    ("docker", "version"),
    ("ollama", "list"),
    ("npm", "ping"),
)


def table(parent, key):
    value = parent.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"Missing or invalid table: {key}")
    return value


def network_errors(profile):
    network = table(profile, "network")
    if network.get("enabled") is not True:
        yield "workspace-net networking disabled"
    domains = table(network, "domains")
    if domains.get("*") == "allow":
        yield "wildcard egress is not a CLI requirement"
    for tool, hosts in DOMAINS.items():
        for host in hosts:
            if domains.get(host) != "allow":
                yield f"{tool} requires {host}"


def unsafe_wrangler_grant(profile, home):
    base = home / "Library/Preferences/.wrangler"
    for section, enabled in (("workspace_roots", True), ("filesystem", "write")):
        for key, access in table(profile, section).items():
            path = Path(key)
            if access != enabled:
                continue
            if ".." in path.parts or base.is_relative_to(path):
                return True
            if path.is_relative_to(base) and not path.is_relative_to(base / "logs"):
                return True
    return False


def path_errors(profiles, home):
    roots = table(table(profiles, "workspace-net"), "workspace_roots")
    for path in ROOTS:
        if roots.get(str(home / path)) is not True:
            yield f"missing writable ~/{path}"
    for name in ("workspace-net", "readonly-net"):
        profile = table(profiles, name)
        if table(profile, "filesystem").get(str(home / ".codex/.env")) != "deny":
            yield f"{name} must deny the 1Password FIFO"
        if unsafe_wrangler_grant(profile, home):
            yield f"{name} must restrict Wrangler writes to logs"


def policy_errors(config, home):
    profiles = table(config, "permissions")
    if config.get("default_permissions") != "workspace-net":
        yield "unexpected default permission profile"
    yield from network_errors(table(profiles, "workspace-net"))
    yield from path_errors(profiles, home)
    settings = table(table(config, "shell_environment_policy"), "set")
    if settings.get("WRANGLER_SEND_METRICS") != "false":
        yield "wrangler telemetry must be disabled"
    if settings.get("CIRCLECI_CLI_TELEMETRY_OPTOUT") != "1":
        yield "circleci telemetry must be disabled"


def classify(result):
    output = result.stdout.lower()
    if b"failed to write to log file" in output:
        return "log write failed"
    if b"desktop app" in output and result.returncode:
        return "Desktop connection failed"
    if b"not signed in" in output:
        return "account signed out"
    if b"not authenticated" in output or b"not logged in" in output:
        return "authentication unavailable"
    if b"operation not permitted" in output or b"eperm" in output:
        return "permission denied"
    if b"not on the allowlist" in output or b"connect tunnel failed" in output:
        return "network restricted"
    return f"exit {result.returncode}" if result.returncode else "ok"


def run_quietly(command):
    return subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=15,
        check=False,
    )


def probe(command):
    try:
        result = run_quietly(command)
    except FileNotFoundError:
        return "missing"
    except subprocess.TimeoutExpired:
        return "timeout"
    except OSError:
        return "cannot launch"
    return classify(result)


def run_checks(commands):
    failed = False
    for command in commands:
        status = probe(command)
        print(" ".join(command), status, flush=True)
        failed |= status != "ok"
    return int(failed)


def check_policy(path, home):
    try:
        config = tomllib.loads(path.read_text(encoding="utf-8"))
        errors = list(policy_errors(config, home))
    except (OSError, ValueError):
        print("Cannot read a complete CLI permission policy", file=sys.stderr)
        return 1
    for error in errors:
        print(error, file=sys.stderr)
    if not errors:
        print("CLI policy OK")
    return int(bool(errors))


def version_commands(tool):
    for name in TOOLS:
        if tool is None or name == tool:
            yield (name, "version" if name == "go" else "--version")


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--config", type=Path, default=SOURCE)
    group.add_argument("--installed", action="store_true")
    group.add_argument("--versions", action="store_true")
    group.add_argument("--services", action="store_true")
    parser.add_argument("--tool", choices=TOOLS, help="isolate a version probe")
    args = parser.parse_args()
    if args.tool and not args.versions:
        parser.error("--tool requires --versions")
    return args


def main():
    args = arguments()
    if args.versions:
        return run_checks(version_commands(args.tool))
    if args.services:
        return run_checks(SERVICES)
    if args.installed:
        return check_policy(Path.home() / ".codex/config.toml", Path.home())
    return check_policy(args.config, Path("~"))


if __name__ == "__main__":
    sys.exit(main())
