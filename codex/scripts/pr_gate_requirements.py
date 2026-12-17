"""PR readiness requirements."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]


def _required_check_record(context: Any, app_id: Any) -> dict[str, Any]:
    if not isinstance(context, str) or not context or context != context.strip():
        raise ValueError("required check context is missing or malformed")
    if app_id is None or (type(app_id) is int and app_id == -1):
        normalized_app_id = None
    elif type(app_id) is int and app_id > 0:
        normalized_app_id = app_id
    else:
        raise ValueError("required check App identity is malformed")
    return {"context": context, "app_id": normalized_app_id}


def _required_check_sort_key(item: dict[str, Any]) -> tuple[str, int]:
    app_id = item["app_id"]
    return item["context"], -1 if app_id is None else app_id


def _provider_inventory(root: Path, path: str, hostname: str, *, paginate: bool=False):
    command = ["gh", "api", path, "--hostname", hostname]
    if paginate:
        command.extend(["--paginate", "--slurp"])
    return api.run_command(command, root, check=False)


def _required_policy_payloads(root: Path, slug: str, branch: str, hostname: str):
    encoded = quote(branch, safe="")
    branch_path = f"repos/{slug}/branches/{encoded}"
    result = api._provider_inventory(root, branch_path, hostname)
    if result.returncode:
        return None, "required-check branch policy inventory unavailable"
    rules_path = f"repos/{slug}/rules/branches/{encoded}?per_page=100"
    rules = api._provider_inventory(root, rules_path, hostname, paginate=True)
    if rules.returncode:
        return None, "required-check ruleset inventory unavailable"
    return (branch_path, result.stdout, rules.stdout), None


def _exact_base_snapshot(branch: object, ref: str, head: str) -> dict:
    if (
        not isinstance(branch, dict)
        or branch.get("name") != ref
        or not isinstance(branch.get("commit"), dict)
        or branch["commit"].get("sha") != head
        or not isinstance(branch.get("protected"), bool)
    ):
        raise ValueError("branch identity or protection state is malformed")
    return branch


def _record_pages(value: object, diagnostic: str) -> list[list[dict]]:
    if not isinstance(value, list) or not value or any(
        not isinstance(page, list) or any(not isinstance(record, dict) for record in page)
        for page in value
    ):
        raise ValueError(diagnostic)
    return value


def _classic_inventory_needed(protection: object, summary: object, contexts: object) -> bool:
    if protection is None:
        return True
    if not isinstance(protection, dict):
        return False
    if not isinstance(summary, dict) or not isinstance(summary.get("checks"), list) or not isinstance(contexts, list):
        return True
    return any(
        not any(isinstance(check, dict) and check.get("context") == context and "app_id" in check
                for check in summary["checks"])
        for context in contexts
    )


def _fetch_classic_protection(root: Path, branch_path: str, hostname: str) -> object:
    classic = api._provider_inventory(root, branch_path + "/protection", hostname)
    payload = json.loads(classic.stdout)
    if not classic.returncode:
        return payload
    if (not isinstance(payload, dict)
            or payload.get("message") != "Branch not protected"
            or payload.get("status") != "404"
            or "HTTP 404" not in classic.stderr):
        raise ValueError("classic branch protection inventory unavailable")
    return {"required_status_checks": None}


def _classic_protection(root: Path, branch: dict, branch_path: str, hostname: str):
    observed = branch.get("protection")
    summary = observed.get("required_status_checks") if isinstance(observed, dict) else None
    contexts = summary.get("contexts") if isinstance(summary, dict) else None
    # No classic checks can contribute when the authenticated branch has no protection.
    if branch["protected"] is False and observed is None:
        return {"required_status_checks": None}, False, contexts
    if api._classic_inventory_needed(observed, summary, contexts):
        return api._fetch_classic_protection(root, branch_path, hostname), True, contexts
    return observed, False, contexts


def _sorted_required_checks(checks: list[dict]) -> list[dict]:
    return sorted(
        {api._required_check_sort_key(item): item for item in checks}.values(),
        key=api._required_check_sort_key,
    )


def _classic_check_records(checks: list, contexts: list, fetched: bool) -> list[dict]:
    records = []
    for check in checks:
        if not isinstance(check, dict) or "app_id" not in check:
            raise ValueError("branch required-status check is malformed")
        records.append(api._required_check_record(check.get("context"), check["app_id"]))
    represented = {row["context"] for row in records}
    for context in contexts:
        if context in represented:
            continue
        if fetched:
            raise ValueError("classic protection is missing a required App identity")
        records.append(api._required_check_record(context, None))
    return api._sorted_required_checks(records)


def _classic_policy_fields(required: object, fetched: bool) -> tuple[str | None, list[dict]]:
    if required is None:
        return None, []
    if not isinstance(required, dict):
        raise ValueError("branch required-status policy is malformed")
    contexts, checks = required.get("contexts"), required.get("checks")
    if not isinstance(contexts, list) or not isinstance(checks, list):
        raise ValueError("branch required-status identities are malformed")
    enforcement = required.get("enforcement_level")
    if enforcement is not None and not isinstance(enforcement, str):
        raise ValueError("branch required-status enforcement is malformed")
    return enforcement, api._classic_check_records(checks, contexts, fetched)


def _branch_policy_source(root: Path, branch: dict, branch_path: str, hostname: str) -> dict:
    protection, fetched, summary = api._classic_protection(root, branch, branch_path, hostname)
    if not isinstance(protection, dict):
        raise ValueError("branch protection details are malformed")
    if "required_status_checks" not in protection:
        raise ValueError("branch required-status policy inventory is unavailable")
    enforcement, checks = api._classic_policy_fields(protection["required_status_checks"], fetched)
    if isinstance(summary, list) and any(
        not any(item["context"] == context for item in checks) for context in summary
    ):
        raise ValueError("branch protection details do not cover the summary contexts")
    return dict(kind="branch_protection", protected=branch["protected"],
                enforcement_level=enforcement, required_status_checks=checks)


def _ruleset_checks(parameters: object) -> tuple[bool | None, bool | None, list[dict]]:
    if not isinstance(parameters, dict):
        raise ValueError("required-status ruleset entries are malformed")
    entries = parameters.get("required_status_checks")
    if not isinstance(entries, list) or not entries:
        raise ValueError("required-status ruleset entries are malformed")
    strict = parameters.get("strict_required_status_checks_policy")
    creation = parameters.get("do_not_enforce_on_create")
    if strict is not None and not isinstance(strict, bool):
        raise ValueError("required-status ruleset strictness is malformed")
    if creation is not None and not isinstance(creation, bool):
        raise ValueError("required-status ruleset creation policy is malformed")
    return strict, creation, api._normalized_ruleset_checks(entries)


def _normalized_ruleset_checks(entries: list) -> list[dict]:
    identities = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("required-status ruleset check is malformed")
        identities.append(api._required_check_record(entry.get("context"), entry.get("integration_id")))
    return api._sorted_required_checks(identities)


def _required_ruleset_source(rule: dict) -> dict:
    ruleset_id = rule.get("ruleset_id")
    if type(ruleset_id) is not int or ruleset_id <= 0:
        raise ValueError("required-status ruleset identity is malformed")
    strict, creation, checks = api._ruleset_checks(rule.get("parameters"))
    for field in ("ruleset_source_type", "ruleset_source", "ruleset_name"):
        if rule.get(field) is not None and not isinstance(rule[field], str):
            raise ValueError("required-status ruleset metadata is malformed")
    return dict(kind="ruleset", id=ruleset_id, name=rule.get("ruleset_name"),
                source=rule.get("ruleset_source"), source_type=rule.get("ruleset_source_type"),
                strict=strict, do_not_enforce_on_create=creation, required_status_checks=checks)


def _required_ruleset_sources(pages: list[list[dict]]) -> list[dict] | None:
    sources = []
    for rule in (rule for page in pages for rule in page):
        kind = rule.get("type")
        if not isinstance(kind, str) or not kind:
            raise ValueError("ruleset rule type is malformed")
        if kind == "workflows":
            return None
        if kind == "required_status_checks":
            sources.append(api._required_ruleset_source(rule))
    return sorted(sources, key=lambda item: item["id"])


def _repository_default(root: Path, slug: str, hostname: str) -> str:
    result = api._provider_inventory(root, f"repos/{slug}", hostname)
    if result.returncode:
        raise ValueError("repository metadata unavailable")
    repository = json.loads(result.stdout)
    if not isinstance(repository, dict) or str(repository.get("full_name")).lower() != slug.lower():
        raise ValueError("repository identity mismatch")
    default = repository.get("default_branch")
    if not isinstance(default, str) or not default or default.strip() != default:
        raise ValueError("repository default branch missing or malformed")
    return default


def _required_policy_record(slug: str, branch: str, head: str, sources: list[dict], default: str) -> dict:
    required = [check for source in sources for check in source["required_status_checks"]]
    policy = dict(schema_version=api.REQUIRED_CHECK_POLICY_SCHEMA, repository=slug,
                  base_branch=branch, base_sha=head, default_branch=default, sources=sources,
                  required_checks=api._sorted_required_checks(required))
    policy["digest"] = hashlib.sha256(
        json.dumps(policy, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return policy


def _parse_required_policy(root: Path, slug: str, branch: str, head: str, hostname: str,
                           payloads: tuple[str, str, str]) -> tuple[dict, str | None]:
    branch_path, branch_json, rules_json = payloads
    observed_branch, observed_rules = json.loads(branch_json), json.loads(rules_json)
    record = api._exact_base_snapshot(observed_branch, branch, head)
    pages = api._record_pages(observed_rules, "ruleset pages are malformed")
    classic = api._branch_policy_source(root, record, branch_path, hostname)
    rulesets = api._required_ruleset_sources(pages)
    if rulesets is None:
        return {}, "required workflow policy cannot be authenticated by the required-check lane"
    default = _repository_default(root, slug, hostname)
    return api._required_policy_record(slug, branch, head, [classic, *rulesets], default), None


def _required_check_policy(root: Path, slug: str, base_branch: Any, base_sha: Any,
                           hostname: str) -> tuple[dict[str, Any], str | None]:
    """Read the complete provider policy for one exact base ref."""
    if not isinstance(base_branch, str) or not base_branch or not isinstance(base_sha, str) or not api.SHA_RE.fullmatch(base_sha):
        return {}, "required-check policy requires an exact PR base branch and commit"
    payloads, error = api._required_policy_payloads(root, slug, base_branch, hostname)
    if payloads is None:
        return {}, error
    try:
        return api._parse_required_policy(root, slug, base_branch, base_sha, hostname, payloads)
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        return {}, f"required-check policy inventory malformed: {exc}"
