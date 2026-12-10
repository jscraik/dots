"""Check managed requirements and rule files in an admitted policy source."""

from __future__ import annotations

import importlib
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any


try:
    import tomllib
except ModuleNotFoundError:
    try:
        tomllib = importlib.import_module("tomli")
    except ModuleNotFoundError:
        tomllib = None


REQUIREMENT_KEYS = {"allowed_approval_policies", "allowed_sandbox_modes", "mcp_servers"}
APPROVAL_POLICIES = {"untrusted", "on-request", "never"}
SANDBOX_MODES = {"read-only", "workspace-write", "danger-full-access", "external-sandbox"}
EXPECTED_RULE_NAMES = {
    "automation.rules",
    "default.rules",
    "foundation.rules",
    "guard.rules",
    "pr.rules",
    "project.rules",
    "workflow-guardrails.md",
}


def effective_rule_paths(rules_dir: Path) -> list[Path]:
    """Return the complete canonical runtime rule set."""
    return sorted(rules_dir.glob("*.rules"), key=lambda path: path.name)


def _rule_targets(
    paths: list[Path], rules_dir: Path,
) -> tuple[dict[str, str], dict[Path, list[str]], str | None]:
    aliases: dict[str, str] = {}
    canonical_owners: dict[Path, list[str]] = {}
    for path in paths:
        resolved = path.resolve()
        canonical_owners.setdefault(resolved, []).append(path.name)
        if not path.is_symlink():
            continue
        if resolved.parent != rules_dir.resolve():
            return aliases, canonical_owners, f"rule alias {path.name} resolves outside {rules_dir}: {resolved}"
        aliases[path.name] = resolved.name
    return aliases, canonical_owners, None


def validate_rule_aliases(rules_dir: Path) -> tuple[bool, str]:
    """Reject compatibility aliases and duplicate rule targets."""
    aliases, owners, error = _rule_targets(effective_rule_paths(rules_dir), rules_dir)
    if error:
        return False, error
    if aliases:
        return False, f"rule aliases are retired; use canonical files: {aliases}"
    duplicates = {str(target): names for target, names in owners.items() if len(names) > 1}
    if duplicates:
        return False, f"unexpected duplicate canonical rule targets: {duplicates}"
    return True, f"PASS canonical rules ({len(effective_rule_paths(rules_dir))} loaded paths)"


def validate_default_rule_hygiene(rules_dir: Path) -> tuple[bool, str]:
    """Keep the default layer limited to the two durable auth canaries."""
    policy = (rules_dir / "default.rules").read_text(encoding="utf-8")
    expected_canaries = ("OLLAMA_API_KEY", "CIRCLECI_CLI_TOKEN")
    if policy.count("prefix_rule(") != len(expected_canaries):
        return False, "default.rules must contain exactly the two durable auth canaries"
    if any(policy.count(canary) != 3 for canary in expected_canaries):
        return False, "default.rules auth canary patterns or examples are incomplete"
    decisions = [value for _, value in re.findall(r"\bdecision\s*=\s*(['\"])([^'\"]+)\1", policy)]
    if decisions != ["allow", "allow"]:
        return False, "default.rules must contain exactly two allow decisions"
    return True, "PASS default.rules durable exception boundary (2 auth canaries)"


def _requirements_identity_table(data: dict[str, Any], section: str) -> dict[str, Any]:
    parts = section.split(".")
    if len(parts) != 3 or parts[0] != "mcp_servers" or parts[2] != "identity":
        raise ValueError(f"unsupported TOML section: {section}")
    servers = data.setdefault("mcp_servers", {})
    if not isinstance(servers, dict):
        raise ValueError("mcp_servers must be a table")
    server = servers.setdefault(parts[1], {})
    if not isinstance(server, dict):
        raise ValueError(f"mcp_servers.{parts[1]} must be a table")
    identity = server.setdefault("identity", {})
    if not isinstance(identity, dict):
        raise ValueError(f"mcp_servers.{parts[1]}.identity must be a table")
    return identity


def _load_simple_requirement(raw_line: str, line: str, current: dict[str, Any] | None, data: dict[str, Any]) -> None:
    if "=" not in line:
        raise ValueError(f"unsupported TOML line: {raw_line}")
    key, value = [part.strip() for part in line.split("=", 1)]
    if current is not None:
        current[key] = json.loads(value)
    elif key in {"allowed_approval_policies", "allowed_sandbox_modes"}:
        data[key] = json.loads(value)
    else:
        raise ValueError(f"unsupported TOML key: {key}")


def _parse_simple_requirements(raw_text: str) -> dict[str, Any]:
    data: dict[str, Any] = {}
    current: dict[str, Any] | None = None
    for raw_line in raw_text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            current = _requirements_identity_table(data, line.strip("[]"))
        else:
            _load_simple_requirement(raw_line, line, current, data)
    return data


def load_requirements_toml(path: Path) -> dict[str, Any]:
    raw_text = path.read_text()
    if tomllib is not None:
        return tomllib.loads(raw_text)
    return _parse_simple_requirements(raw_text)


def _requirements_constraint_error(data: dict[str, Any]) -> str | None:
    unexpected = set(data) - REQUIREMENT_KEYS
    if unexpected:
        return f"requirements.toml has unsupported keys: {sorted(unexpected)}"
    policies = data.get("allowed_approval_policies")
    if not isinstance(policies, list) or not policies:
        return "requirements.toml must define allowed_approval_policies"
    if any(policy not in APPROVAL_POLICIES for policy in policies):
        return "requirements.toml allowed_approval_policies contains an unsupported policy"
    modes = data.get("allowed_sandbox_modes")
    if not isinstance(modes, list) or "read-only" not in modes:
        return "requirements.toml allowed_sandbox_modes must include read-only"
    if any(mode not in SANDBOX_MODES for mode in modes):
        return "requirements.toml allowed_sandbox_modes contains an unsupported mode"
    return None


def _has_nonempty_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _requirements_server_error(name: str, server: Any) -> str | None:
    prefix = f"requirements.toml mcp_servers.{name}"
    if not isinstance(server, dict):
        return f"{prefix} must be a table"
    identity = server.get("identity")
    if not isinstance(identity, dict):
        return f"{prefix}.identity must be a table"
    if _has_nonempty_text(identity.get("command")) == _has_nonempty_text(identity.get("url")):
        return f"{prefix}.identity must set exactly one of command or url"
    return None


def _validate_requirements_identities(data: dict[str, Any]) -> tuple[bool, str]:
    servers = data.get("mcp_servers")
    if not isinstance(servers, dict) or not servers:
        return False, "requirements.toml must define one or more mcp_servers identities"
    for name, server in sorted(servers.items()):
        error = _requirements_server_error(name, server)
        if error:
            return False, error
    return True, f"PASS requirements.toml ({len(servers)} MCP identities)"


def validate_requirements(path: Path) -> tuple[bool, str]:
    try:
        data = load_requirements_toml(path)
    except (OSError, ValueError) as exc:
        return False, f"requirements.toml failed to parse: {exc}"
    error = _requirements_constraint_error(data)
    return (False, error) if error else _validate_requirements_identities(data)


def _require_fixture_files(
    requirements: Path, config: Path, rules_dir: Path, require_path: Callable[[Path], Path],
) -> None:
    for path in (requirements, config, *rules_dir.iterdir()):
        require_path(path)
        if not path.is_file() or path.is_symlink() or path.stat().st_nlink != 1:
            raise ValueError("Canonical controls must be separate regular fixture files")


def _require_baseline(requirements: Path, config: Path) -> None:
    data = load_requirements_toml(requirements)
    if tomllib is None:
        raise ValueError("A TOML parser is required to verify the canonical config")
    policy = tomllib.loads(config.read_text())
    identities = {
        name: {"identity": {"url": policy["mcp_servers"][name]["url"]}}
        for name in ("openaiDeveloperDocs", "codex-repo")
    }
    if data != {
        "allowed_approval_policies": ["on-request", "never"],
        "allowed_sandbox_modes": ["read-only", "workspace-write"],
        "mcp_servers": identities,
    }:
        raise ValueError("Managed constraints disagree with the accepted baseline or canonical identities")


def require_fixture_controls(
    requirements: Path, config: Path, rules_dir: Path, adopted: Callable[[], set[str]],
    require_path: Callable[[Path], Path],
) -> None:
    if {path.name for path in rules_dir.iterdir()} != EXPECTED_RULE_NAMES | adopted():
        raise ValueError("Canonical rule inventory changed")
    _require_fixture_files(requirements, config, rules_dir, require_path)
    _require_baseline(requirements, config)
