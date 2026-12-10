"""Validate Codex execpolicy rules and the admin-enforced requirements baseline."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

from migration_scope import deployment_module, policy_source_root, require_policy_path, require_policy_scope


REPO_ROOT = policy_source_root(Path(__file__).resolve().parent.parent)
RULES_DIR = REPO_ROOT / "rules"
REQUIREMENTS_PATH = REPO_ROOT / "requirements.toml"
require_policy_scope()
require_policy_path(REPO_ROOT)
require_policy_path(RULES_DIR)
require_policy_path(REQUIREMENTS_PATH)


def _load_policy_component(filename: str) -> Any:
    source = REPO_ROOT / "scripts" / filename
    if source.is_symlink() or not source.is_file() or source.stat().st_nlink != 1:
        raise ValueError(f"Execpolicy component must be a separate regular file: {source}")
    path = require_policy_path(source)
    deployment = deployment_module()
    # Load the admitted source bytes so a leftover bytecode cache cannot change validation.
    content = deployment.read_regular(path) if deployment is not None else path.read_bytes()
    module = ModuleType(f"dots_{path.stem}")
    exec(compile(content, str(path), "exec"), module.__dict__)
    return module


STATIC = _load_policy_component("execpolicy_static.py")
FIXTURES = _load_policy_component("execpolicy_cases.py")


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(value, minimum)


EXEC_TIMEOUT_SEC = _env_int("CODEX_EXECPOLICY_TIMEOUT_SEC", 12)
EXEC_RETRIES = _env_int("CODEX_EXECPOLICY_RETRIES", 1, minimum=0)


def _mise_codex_bin() -> str | None:
    try:
        result = subprocess.run(
            ["mise", "which", "codex"], capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode == 0:
        return result.stdout.strip().splitlines()[-1]
    return None


def resolve_codex_bin() -> str:
    return os.getenv("CODEX_BIN") or _mise_codex_bin() or shutil.which("codex") or "codex"


def _collect_execpolicy_output(process: subprocess.Popen[str]) -> tuple[str, str]:
    try:
        return process.communicate(timeout=EXEC_TIMEOUT_SEC)
    except subprocess.TimeoutExpired as exc:
        os.killpg(process.pid, signal.SIGKILL)
        try:
            stdout, stderr = process.communicate(timeout=1)
        except subprocess.TimeoutExpired:
            stdout, stderr = exc.output or "", exc.stderr or ""
        raise subprocess.TimeoutExpired(exc.cmd, exc.timeout, output=stdout, stderr=stderr) from exc


def run_execpolicy_command(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    temporary_root = require_policy_path(Path(os.environ["TMPDIR"]))
    # The native CLI must only read synthetic state during matcher tests.
    with tempfile.TemporaryDirectory(prefix="dots-execpolicy-", dir=temporary_root) as codex_home:
        process = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            cwd=REPO_ROOT, env={**os.environ, "CODEX_HOME": codex_home}, start_new_session=True,
        )
        stdout, stderr = _collect_execpolicy_output(process)
        return subprocess.CompletedProcess(cmd, process.returncode, stdout, stderr)


def _rule_arguments(rules: list[Path]) -> list[str]:
    return [part for rule in rules for part in ("--rules", str(rule))]


def _case_rules(case: dict[str, Any], canonical_rules: list[Path]) -> list[Path]:
    paths: list[Path] = []
    for name in case["rules"]:
        if name == FIXTURES.CANONICAL_RULES_SENTINEL:
            paths.extend(canonical_rules)
        else:
            paths.append(RULES_DIR / name)
    return paths


def _run_case_attempt(
    cmd: list[str], name: str, attempt: int,
) -> tuple[subprocess.CompletedProcess[str] | None, Any, str]:
    progress = f"{attempt}/{EXEC_RETRIES + 1}"
    try:
        result = run_execpolicy_command(cmd)
    except subprocess.TimeoutExpired:
        return None, None, f"{name}: execpolicy check timed out after {EXEC_TIMEOUT_SEC}s (attempt {progress})"
    if result.returncode != 0:
        return result, None, f"{name}: exec failed with code {result.returncode} (attempt {progress})\n{result.stderr}"
    try:
        return result, json.loads(result.stdout), ""
    except json.JSONDecodeError as exc:
        return result, None, f"{name}: invalid JSON output on attempt {progress}: {exc}\n{result.stdout}"


def _run_case_with_retries(cmd: list[str], name: str) -> tuple[subprocess.CompletedProcess[str] | None, Any, str]:
    last_error = ""
    for attempt in range(1, EXEC_RETRIES + 2):
        result, payload, error = _run_case_attempt(cmd, name, attempt)
        if not error:
            return result, payload, last_error
        last_error = error
    return None, None, last_error


def _justification_error(case: dict[str, Any], payload: dict[str, Any], stdout: str) -> str | None:
    justification = case.get("justification_contains")
    if not justification:
        return None
    matched_rules = payload.get("matchedRules", [])
    if not isinstance(matched_rules, list):
        return f"{case['name']}: matchedRules must be an array"
    matches = [rule.get("prefixRuleMatch") for rule in matched_rules if isinstance(rule, dict)]
    if not any(justification in match.get("justification", "") for match in matches if isinstance(match, dict)):
        return f"{case['name']}: missing justification substring {justification!r}\n{stdout}"
    return None


def _case_result(case: dict[str, Any], payload: dict[str, Any], stdout: str) -> tuple[bool, str]:
    decision, expected = payload.get("decision"), case["expected_decision"]
    if decision != expected:
        return False, f"{case['name']}: expected decision {expected!r}, got {decision!r}\n{stdout}"
    error = _justification_error(case, payload, stdout)
    return (False, error) if error else (True, f"PASS {case['name']}")


def run_case(case: dict[str, Any], codex_bin: str, canonical_rules: list[Path]) -> tuple[bool, str]:
    rules = _rule_arguments(_case_rules(case, canonical_rules))
    cmd = [codex_bin, "execpolicy", "check", "--pretty", *rules, "--", *case["cmd"]]
    result, payload, error = _run_case_with_retries(cmd, case["name"])
    if payload is None or result is None:
        return False, error
    return _case_result(case, payload, result.stdout)


def execpolicy_cli_available(codex_bin: str) -> tuple[bool, str]:
    """Probe command availability without evaluating any policy assertion."""
    try:
        result = run_execpolicy_command([codex_bin, "execpolicy", "check", "--help"])
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return False, f"SKIP execpolicy CLI-backed cases: capability probe unavailable: {exc}"
    except OSError as exc:
        return False, f"execpolicy capability probe failed: {exc}"
    if result.returncode != 0:
        return False, f"execpolicy capability probe failed: {result.stderr}"
    return True, "PASS execpolicy CLI capability probe"


def _adopted_rule_target(name: str, managed: bool, targets: list[str]) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]+[.]rules", name):
        raise ValueError("Invalid reviewed local rule name")
    target = name if managed else f"local-adopted-{name}"
    if not target.startswith("local-adopted-") or target not in targets:
        raise ValueError("Invalid reviewed rule target")
    return target


def _verify_adopted_rules(metadata: dict[str, Any], read_regular: Callable[[Path], bytes]) -> set[str]:
    proof = metadata["proof"]
    managed = "previous_plan_sha256" in proof
    names = set()
    for name, digest in proof["rules"].items():
        target = _adopted_rule_target(name, managed, metadata["rule_targets"])
        if hashlib.sha256(read_regular(RULES_DIR / target)).hexdigest() != digest:
            raise ValueError("Adopted rule differs from the reviewed local file")
        names.add(target)
    return names


def adopted_rule_names() -> set[str]:
    adoption = REPO_ROOT / ".first-install-adoption.json"
    if not adoption.exists():
        return set()
    deployed = deployment_module()
    if deployed is None:
        raise ValueError("Local adoption rules require a sealed deployment")
    deployed.context()
    metadata = json.loads(deployed.read_regular(adoption))
    return _verify_adopted_rules(metadata, deployed.read_regular)


def validate_fixture_boundary() -> tuple[bool, str]:
    """Bind managed constraints to canonical input without installing system policy."""
    try:
        require_policy_scope()
        require_policy_path(Path(os.environ["TMPDIR"]))
        STATIC.require_fixture_controls(
            REQUIREMENTS_PATH, REPO_ROOT / "config.toml", RULES_DIR, adopted_rule_names, require_policy_path,
        )
    except (KeyError, OSError, TypeError, ValueError, RuntimeError) as exc:
        return False, f"Fixture controls boundary failed: {exc}"
    return True, "PASS fixture-only controls and exact canonical MCP identities"


def _parse_installed_rule_set(codex_bin: str, rules: list[Path]) -> bool:
    # Parse the full set without asserting an outcome that local restrictions can change.
    command = [codex_bin, "execpolicy", "check", *_rule_arguments(rules), "--", "/usr/bin/true"]
    try:
        return run_execpolicy_command(command).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _native_outcomes(codex_bin: str, cases: list[dict[str, Any]]) -> Iterator[tuple[bool, str]]:
    available, message = execpolicy_cli_available(codex_bin)
    yield available, message
    if not available:
        return
    adopted = adopted_rule_names()
    rules = STATIC.effective_rule_paths(RULES_DIR)
    if adopted and not _parse_installed_rule_set(codex_bin, rules):
        yield False, "Native Codex execpolicy rejected the complete installed rule set"
    canonical = [rule for rule in rules if rule.name not in adopted]
    for case in cases:
        yield run_case(case, codex_bin, canonical)


def _static_outcomes() -> Iterator[tuple[bool, str]]:
    yield STATIC.validate_requirements(REQUIREMENTS_PATH)
    yield STATIC.validate_rule_aliases(RULES_DIR)
    yield STATIC.validate_default_rule_hygiene(RULES_DIR)


def _report_outcomes(outcomes: list[tuple[bool, str]]) -> int:
    for ok, message in outcomes:
        if ok:
            print(message)
    failures = [message for ok, message in outcomes if not ok]
    for message in failures:
        print(message, file=sys.stderr)
    return int(bool(failures))


def _validate(static_only: bool) -> int:
    ok, message = validate_fixture_boundary()
    if not ok:
        print(message, file=sys.stderr)
        return 1
    outcomes = [(ok, message), *_static_outcomes()]
    if static_only:
        status = _report_outcomes(outcomes)
        print("Static controls only; native execpolicy cases were not run.")
        return status
    return _run_native_validation(outcomes)


def _run_native_validation(outcomes: list[tuple[bool, str]]) -> int:
    cases = FIXTURES.rule_cases(REPO_ROOT, Path.home())
    status = _report_outcomes([*outcomes, *_native_outcomes(resolve_codex_bin(), cases)])
    if status == 0:
        print(f"Validated {len(cases)} execpolicy cases plus current requirements.toml baseline.")
    return status


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--static-only",
        action="store_true",
        help="Check fixture constraints and rule hygiene without claiming native match coverage",
    )
    return _validate(parser.parse_args().static_only)


if __name__ == "__main__":
    raise SystemExit(main())
