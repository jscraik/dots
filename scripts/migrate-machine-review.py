"""Migrate sealed machine review evidence to a redacted, non-authorizing proposal."""

import argparse
import hashlib
import importlib.util
import json
import sys
import tomllib
from pathlib import Path

RUNNER_HOSTS = (
    "cloud-images.ubuntu.com",
    "keyserver.ubuntu.com",
    "osv-vulnerabilities.storage.googleapis.com",
    "ports.ubuntu.com",
)
DOCS_HOST = "mcp.eu.tessl.io"
NETWORK = ("permissions", "workspace-net", "network", "domains")


def installer():
    source = Path(__file__).resolve().parents[1] / "codex/scripts/install-codex.py"
    spec = importlib.util.spec_from_file_location("lineage_installer", source)
    if not spec or not spec.loader:
        raise ValueError("installer unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def require(ok):
    if not ok:
        raise ValueError("unverified machine lineage")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def pinned(api, path, digest):
    raw = api.SCOPE.read_regular(path, 2 * 1024 * 1024)
    require(sha(raw) == digest)
    return raw


def generation(api, state, home, digest):
    marker = api.sealed_state(state, home)
    require(marker["mode"] == "machine")
    plan = api.load_plan(
        state, digest, verified_context=marker, package_root=state / "payload"
    )
    result = api.load_result(state, plan)
    require(result["status"] == "applied" and plan["home"] == str(home))
    require(marker["package_digest"] == plan["package_digest"])
    return marker, plan


def compatibility(api):
    return api.module(
        "lineage_compat", api.ROOT / "codex/scripts/desktop_compatibility.py"
    )


def policy_review(api, state, marker, consent):
    files = {row["path"]: row["sha256"] for row in marker["files"]}
    require("codex/.previous-desktop-review.json" not in files)
    data = pinned(
        api, state / "payload" / api.MACHINE_POLICY, files[api.MACHINE_POLICY]
    )
    policy = json.loads(data, object_pairs_hook=api.SCOPE.unique)
    proof = policy["project_review"]
    require(isinstance(proof, dict) and "studio" in proof)
    require(
        policy["predecessor"]
        == {k: proof[k] for k in ("plan_sha256", "reference_sha256")}
    )
    require(compatibility(api).equal(api.read_json(consent), proof))
    return proof


def state_path(api, ref):
    data = json.loads(ref, object_pairs_hook=api.SCOPE.unique)
    return api.SCOPE.physical(Path(data["state_dir"]))


def previous(api, home, state, plan, proof):
    backups = state / "backups"
    ref = pinned(api, backups / ".dots-package.json", proof["reference_sha256"])
    api._projects.validate_project_proof(proof, ref)
    require(plan["before"][".dots-package.json"]["sha256"] == sha(ref))
    prior = state_path(api, ref)
    require(prior != state)
    _, old = generation(api, prior, home, proof["plan_sha256"])
    require(old["expected"][".dots-package.json"]["sha256"] == sha(ref))
    require(
        sha(proof["baseline_config"].encode())
        == old["expected"]["config.toml"]["sha256"]
    )
    raw = pinned(api, backups / "config.toml", proof["observed_config_sha256"])
    require(plan["before"]["config.toml"]["sha256"] == sha(raw))


def machine(api, home, args):
    ref = pinned(api, home / ".codex/.dots-package.json", args.marker)
    state = state_path(api, ref)
    marker, plan = generation(api, state, home, args.plan)
    require(plan["expected"][".dots-package.json"]["sha256"] == sha(ref))
    proof = policy_review(api, state, marker, args.consent)
    pinned(api, args.bindings, proof["bindings_sha256"])
    previous(api, home, state, plan, proof)
    expected = pinned(
        api,
        state / "prepared-desktop-config.toml",
        plan["expected"]["config.toml"]["sha256"],
    )
    return proof, tomllib.loads(expected.decode())


def project_delta(compat, before, after):
    require(all(k in after and compat.equal(after[k], v) for k, v in before.items()))
    additions = sorted(after.keys() - before.keys())
    require(all(after[k] == {"trust_level": "trusted"} for k in additions))
    return additions


def runner_hosts(config):
    docs = config["mcp_servers"]["tessl-docs"]
    require(
        docs["url"] == f"https://{DOCS_HOST}/mcp"
        and docs.get("enabled", True) is True
        and docs["disabled_tools"] == ["execute_write"]
    )
    return (*RUNNER_HOSTS, DOCS_HOST)


def safari_change(config):
    path = ["mcp_servers", "safari-mcp"]
    safari = config["mcp_servers"]["safari-mcp"]
    require(safari == {"command": "/usr/bin/safaridriver", "args": ["--mcp"]})
    safari.update(required=False, startup_timeout_sec=30)
    return {"path": path, "after": {"present": True, "value": safari}}


def runner_changes(config):
    domains = config
    for key in NETWORK:
        domains = domains[key]
    require(type(domains) is dict)
    hosts = runner_hosts(config)
    require(domains.keys().isdisjoint(hosts))
    rows = [safari_change(config)]
    for host in hosts:
        domains[host] = "allow"
        rows.append(
            {"path": [*NETWORK, host], "after": {"present": True, "value": "allow"}}
        )
    return rows


def proposal(api, home, baseline, text, *, successor=None):
    live = tomllib.loads(text)
    compat = compatibility(api)
    require(compat.equal(baseline["permissions"], live["permissions"]))
    require(
        compat.equal(compat.get(baseline, ("hooks",)), compat.get(live, ("hooks",)))
    )
    additions = project_delta(compat, baseline["projects"], live["projects"])
    require(str(home) in additions)
    additions.remove(str(home))
    api._projects.canonical_workspaces(home, additions)
    digest = render_successor(compat, text, home, live, successor)
    return digest, [sha(k.encode()) for k in additions]


def render_successor(compat, text, home, live, successor):
    row = {"path": ["projects", str(home)], "after": {"present": False}}
    del live["projects"][str(home)]
    changes = [row]
    if successor is not None:
        changes.extend(runner_changes(live))
    proposed = compat.overlay(text, changes)
    require(compat.equal(tomllib.loads(proposed), live))
    digest = sha(proposed.encode())
    if successor is not None:
        require(digest == successor)
    return digest


def reviewed_runner(api, home, baseline, args):
    """Bind the proposed transition separately from the applied consent."""
    if args.runner_successor is None:
        require(args.runner_review is None and args.runner_bindings is None)
        return None
    require(args.runner_review is not None)
    review = api.read_json(args.runner_review)
    return verify_runner_inputs(api, home, baseline, args, review)


def verify_runner_inputs(api, home, baseline, args, review):
    reference = pinned(api, home / ".codex/.dots-package.json", args.marker)
    api._projects.validate_project_proof(review, reference)
    api._generation.runner_review(review, args.runner_successor)
    require(review["plan_sha256"] == args.plan)
    require(review["observed_config_sha256"] == args.observed)
    pinned(api, args.runner_bindings or args.bindings, review["bindings_sha256"])
    require(
        compatibility(api).equal(tomllib.loads(review["baseline_config"]), baseline)
    )
    return sorted(
        sha(str(p).encode()) for p in api._projects.reviewed_workspaces(review, home)
    )


def migrate(args):
    api = installer()
    home = api.SCOPE.physical(args.home)
    proof, baseline = machine(api, home, args)
    reviewed = reviewed_runner(api, home, baseline, args)
    path = home / ".codex/config.toml"
    raw = pinned(api, path, args.observed)
    digest, projects = proposal(
        api, home, baseline, raw.decode(), successor=args.runner_successor
    )
    require(reviewed is None or sorted(projects) == reviewed)
    pinned(api, path, args.observed)
    pinned(api, home / ".codex/.dots-package.json", args.marker)
    return report(args, proof, digest, projects)


def report(args, proof, digest, projects):
    return dict(
        status="review_required",
        activation=False,
        plan=args.plan,
        observed=args.observed,
        previous_plan=proof["plan_sha256"],
        proposed_sha256=digest,
        exclude_home=True,
        runner_successor_verified=args.runner_successor is not None,
        remaining_project_hashes=projects,
    )


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    runner_arguments(parser)
    for name in ("home", "bindings", "consent"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("marker", "plan", "observed"):
        parser.add_argument("--" + name, required=True)
    return parser.parse_args()


def main():
    try:
        print(json.dumps(migrate(arguments()), sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
        print(json.dumps({"status": "blocked_validation", "activation": False}))
        return 2
    return 0


def runner_arguments(parser):
    parser.add_argument(
        "--runner-review", type=Path, help="Proposed Studio project review JSON"
    )
    parser.add_argument(
        "--runner-successor",
        help="Require the independently pinned Studio runner TOML digest (offline only)",
    )
    parser.add_argument(
        "--runner-bindings",
        type=Path,
        help="Proposed bindings if different from the applied --bindings",
    )


if __name__ == "__main__":
    sys.exit(main())
