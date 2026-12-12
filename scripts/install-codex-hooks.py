"""Publish a signed hook release without republishing the installed policy."""

import hashlib
import importlib.util
import json
import os
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "dots_hook_installer", ROOT / "codex/scripts/install-codex.py"
)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("Cannot load the reviewed Dots installer")
INSTALLER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(INSTALLER)
SCOPE = INSTALLER.SCOPE
REFERENCE = ".dots-package.json"
TARGETS = {
    "hooks": "codex/hooks",
    "scripts": "codex/scripts",
    REFERENCE: "codex/.runtime-source.json",
}
STAGING = ".copy-hook-release"
SOURCE_PATHS = {
    ".gitignore",
    "codex/hooks/lifeos-codex.sh",
    "codex/hooks/pre-tool-use-dispatch.sh",
    "codex/hooks/pre-tool-use-guard.sh",
    "codex/hooks/user-prompt-submit.sh",
    "codex/hooks/post-tool-use-review.sh",
    "codex/hooks/stop-guard.sh",
    "codex/hooks/pre-commit-tests.sh",
    "codex/hooks/permission-request-guard.sh",
    "codex/hooks/subagent-stop.sh",
    "codex/hooks/pre-scaffold-typecheck.sh",
    "codex/hooks/pr-readiness-guard.sh",
    "codex/scripts/admit-hook-fixture.py",
    "codex/scripts/deployment_scope.py",
    "codex/scripts/install-codex.py",
    "codex/templates/projection-provenance.json",
    "codex/templates/handler-provenance.json",
    "codex/templates/reconciliation-provenance.json",
    "docs/validation.md",
    "docs/installation.md",
    "scripts/install-codex-hooks.py",
}
CI_CATALOG = ".circleci/test-durations.json"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def reference_bytes(state):
    return json.dumps(
        {"schema_version": 1, "state_dir": str(state)}, sort_keys=True
    ).encode()


def file_rows(rows):
    return {row["path"]: row for row in rows}


def selected_changes(previous, candidate):
    before, after = (file_rows(item["files"]) for item in (previous, candidate))
    changed = {
        name
        for name in before.keys() | after.keys()
        if before.get(name) != after.get(name)
    }
    validate_changed_paths(changed, after)
    return [after[name] for name in sorted(changed & SOURCE_PATHS)]


def validate_changed_paths(changed, after):
    for name in sorted(changed):
        if name not in after or (
            name not in SOURCE_PATHS
            and name != CI_CATALOG
            and not name.startswith("tests/")
        ):
            raise ValueError(
                "Hook release includes an unrelated source change: " + name
            )


def registered_worktree(path):
    root = SCOPE.physical(path)
    inventory = INSTALLER.git_output(
        ROOT, "worktree", "list", "--porcelain", "-z", text=False
    )
    if b"worktree " + os.fsencode(root) not in inventory.split(b"\0"):
        raise ValueError("Select a registered worktree of the trusted Dots repository")
    query = ("rev-parse", "--path-format=absolute", "--git-common-dir")
    if (
        Path(INSTALLER.git_output(ROOT, *query).strip()).resolve()
        != Path(INSTALLER.git_output(root, *query).strip()).resolve()
    ):
        raise ValueError("Selected release checkout belongs to another Git repository")
    return root


def verified_source(revision, home, source_root=None):
    root = ROOT if source_root is None else registered_worktree(source_root)
    source = INSTALLER.source_candidate(root, revision)
    env = INSTALLER.child_environment() | {
        "HOME": str(home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
    }
    if signature_status(revision, env):
        raise ValueError("Hook release requires a verified signed source commit")
    return source


def signature_status(revision, env):
    git = INSTALLER.system_executable("git")
    return subprocess.run(
        [git, "--no-replace-objects", "verify-commit", revision],
        cwd=ROOT,
        env=env,
        capture_output=True,
        check=False,
        timeout=20,
    ).returncode


def release_source(state, source):
    prior = INSTALLER.read_json(state / "origin.json")
    if prior["files"] != INSTALLER.read_json(
        state / "payload/codex/.public-source.json"
    ):
        raise ValueError("Predecessor origin differs from its sealed source inventory")
    INSTALLER.git_output(
        ROOT, "merge-base", "--is-ancestor", prior["revision"], source["revision"]
    )
    verify_prior_tree(prior)
    return selected_changes(prior, source)


def verify_prior_tree(prior):
    entries = INSTALLER.git_output(
        ROOT, "ls-tree", "-rz", "--full-tree", prior["revision"], text=False
    )
    expected = sorted(
        f"100{row['mode']:o} blob {row['git_object']}\t{row['path']}".encode()
        for row in prior["files"]
    )
    if sorted(filter(None, entries.split(b"\0"))) != expected:
        raise ValueError("Predecessor origin differs from its Git tree")


def active_predecessor(home, pin):
    raw = SCOPE.read_regular(home / ".codex" / REFERENCE)
    reference = json.loads(raw, object_pairs_hook=SCOPE.unique)
    if set(reference) != {"schema_version", "state_dir"} or raw != reference_bytes(
        reference["state_dir"]
    ):
        raise ValueError("Invalid active policy reference")
    state = SCOPE.physical(Path(reference["state_dir"]))
    marker = INSTALLER.sealed_state(state, home, marker_digest=pin)
    SCOPE.validate_inventory(
        marker, INSTALLER.read_json(state / "payload/codex/projection-map.json")
    )
    if raw != SCOPE.read_regular(state / "payload" / TARGETS[REFERENCE]):
        raise ValueError("Active policy reference differs from its seal")
    return state, marker


def metadata(state, source):
    return {
        TARGETS[REFERENCE]: reference_bytes(state),
        "codex/.public-source.json": json.dumps(source["files"], indent=2).encode(),
    }


def published_mode(row):
    return 0o500 if row["mode"] & 0o111 else 0o400


def verify_policy_files(previous, current, changes, source, state):
    mutable = {"files", "package_digest", "state_dir"}
    if current.keys() != previous.keys() or any(
        current[key] != previous[key] for key in previous.keys() - mutable
    ):
        raise ValueError("Hook release changed the sealed policy scope")
    expected = expected_inventory(previous, changes, source, state)
    if file_rows(current["files"]) != expected:
        raise ValueError(
            "Hook release differs from the signed changes and unchanged policy"
        )


def expected_inventory(previous, changes, source, state):
    expected = file_rows(previous["files"])
    for row in changes:
        name = row["path"]
        expected[name] = {
            "path": name,
            "sha256": row["sha256"],
            "mode": published_mode(row),
        }
    for name, raw in metadata(state, source).items():
        expected[name] = {"path": name, "sha256": digest(raw), "mode": 0o400}
    return expected


def package_files(state, prior, marker, source, changes):
    files = {
        row["path"]: (raw, published_mode(row))
        for row, raw in zip(changes, INSTALLER.source_blobs(ROOT, changes), strict=True)
    }
    files.update({name: (raw, 0o400) for name, raw in metadata(state, source).items()})
    for row in marker["files"]:
        if row["path"] not in files:
            raw = SCOPE.read_regular(prior / "payload" / row["path"])
            if digest(raw) != row["sha256"]:
                raise ValueError("Previously sealed dependency changed: " + row["path"])
            files[row["path"]] = raw, row["mode"]
    return files


def materialize(state, prior, marker, source, changes):
    payload = state / "payload"
    files = package_files(state, prior, marker, source, changes)
    for name, (raw, mode) in files.items():
        target = payload / name
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        INSTALLER.write(target, raw, mode)
    rows = SCOPE.fingerprint(payload)
    successor = marker | {
        "files": rows,
        "package_digest": SCOPE.identity(rows),
        "state_dir": str(state),
    }
    seal_payload(payload, successor)
    return successor


def seal_payload(payload, successor):
    INSTALLER.write(
        payload / "codex/.deployment.json",
        json.dumps(successor, indent=2).encode(),
        0o400,
    )
    for directory in sorted(
        (p for p in payload.rglob("*") if p.is_dir()), reverse=True
    ):
        directory.chmod(0o500)
        INSTALLER.sync_installation_directory(directory)
    payload.chmod(0o500)
    INSTALLER.sync_installation_directory(payload)


def snapshot(path):
    identity = INSTALLER.copy_identity(path)
    record = INSTALLER.describe(path)
    if identity is None or identity != INSTALLER.copy_identity(path):
        raise ValueError("Hook target is missing or changed: " + path.name)
    return {"identity": list(identity), "record": record}


def verify_targets(records, state):
    if set(records) != TARGETS.keys():
        raise ValueError("Hook release contains unrelated targets")
    for name, relative in TARGETS.items():
        expected = INSTALLER.semantic(INSTALLER.describe(state / "payload" / relative))
        if not INSTALLER.same(records[name]["record"], expected):
            raise ValueError("Hook target differs from its sealed bytes: " + name)


def verify_registration(home, prior, successor):
    relative = "codex/hooks/hooks.json"
    original = SCOPE.read_regular(prior / "payload" / relative)
    if (
        SCOPE.read_regular(home / ".codex/hooks.json") != original
        or SCOPE.read_regular(successor / "payload" / relative) != original
    ):
        raise ValueError("Hook registration differs from the sealed policy")


def initial_config_backup(prior, marker):
    record = marker["before"]["config.toml"]
    if record["kind"] != "file":
        return None
    try:
        content = SCOPE.read_regular(prior / "backups/config.toml")
    except FileNotFoundError as error:
        raise ValueError("Predecessor configuration backup is missing") from error
    if len(content) != record["size"] or digest(content) != record["sha256"]:
        raise ValueError("Predecessor configuration backup changed")
    return content


def retain_config_backup(state, content):
    if content is None:
        return
    backups = state / "backups"
    backups.mkdir(mode=0o700)
    INSTALLER.write(backups / "config.toml", content, 0o400)
    INSTALLER.sync_installation_directory(backups)


def snapshot_hook_targets(home, prior):
    before = {name: snapshot(home / ".codex" / name) for name in TARGETS}
    verify_targets(before, prior)
    verify_registration(home, prior, prior)
    return before


def prepare_hook_package(home, state, prior, marker, source, changes, backup):
    state.mkdir(mode=0o700)
    retain_config_backup(state, backup)
    successor = materialize(state, prior, marker, source, changes)
    sealed = INSTALLER.sealed_state(
        state, home, package_digest=successor["package_digest"]
    )
    verify_policy_files(marker, sealed, changes, source, state)
    return sealed


def prepare_hook_staging(state, before):
    staging = state / STAGING
    staging.mkdir(mode=0o700)
    for name, relative in TARGETS.items():
        INSTALLER.copy_resource(state / "payload" / relative, staging / name)
    after = {name: snapshot(staging / name) for name in TARGETS}
    if any(
        before[name]["identity"][0] != after[name]["identity"][0] for name in TARGETS
    ):
        raise ValueError("Hook publication requires the same filesystem as the runtime")
    return after


def save_hook_plan(state, source, plan):
    INSTALLER.save(state / "origin.json", source)
    INSTALLER.save(state / INSTALLER.HOOK_RELEASE_PLAN, plan)
    INSTALLER.sync_installation_directory(state)
    return {
        "status": "prepared",
        "plan_digest": digest(SCOPE.read_regular(state / INSTALLER.HOOK_RELEASE_PLAN)),
    }


def reviewed_marker(pin):
    if not isinstance(pin, str) or len(pin) != 64 or set(pin) - set("0123456789abcdef"):
        raise ValueError("A reviewed predecessor marker SHA-256 is required")
    return pin


def validate_transition(marker):
    if "codex/.policy-transition.json" in file_rows(marker["files"]):
        raise ValueError(
            "For a policy transition, roll back active hook releases before a full update"
        )


def prepare(home, state, revision, pin):
    source = verified_source(revision, home)
    prior, marker = active_predecessor(home, reviewed_marker(pin))
    validate_transition(marker)
    backup = initial_config_backup(prior, marker)
    changes = release_source(prior, source)
    before = snapshot_hook_targets(home, prior)
    sealed = prepare_hook_package(home, state, prior, marker, source, changes, backup)
    after = prepare_hook_staging(state, before)
    plan = dict(home=str(home), revision=revision, previous=str(prior))
    plan.update(previous_marker=pin, previous_package=marker["package_digest"])
    plan.update(package=sealed["package_digest"], before=before, after=after)
    return save_hook_plan(state, source, plan)


def read_hook_plan(state, plan_digest):
    raw = SCOPE.read_regular(state / INSTALLER.HOOK_RELEASE_PLAN)
    if digest(raw) != plan_digest:
        raise ValueError("Hook release plan digest mismatch")
    return json.loads(raw, object_pairs_hook=SCOPE.unique)


def verified_release_source(home, state, plan, source_root):
    source = verified_source(plan["revision"], home, source_root)
    origin = INSTALLER.read_json(state / "origin.json")
    if source_root is not None:
        recorded_root = origin.get("root")
        if not isinstance(recorded_root, str) or not Path(recorded_root).is_absolute():
            raise ValueError("Recorded hook release checkout is invalid")
        # Checkout location is diagnostic. Signature, HEAD, Git tree and every
        # blob still come from the explicitly selected clean checkout.
        source = source | {"root": recorded_root}
    if plan["home"] != str(home) or origin != source:
        raise ValueError("Hook release differs from the reviewed source or host")
    return source


def verify_release_targets(home, state, plan, prior):
    verify_targets(plan["before"], prior)
    verify_targets(plan["after"], state)
    verify_registration(home, prior, state)


def verify_release_toolchain(state):
    if INSTALLER.hook_toolchain_snapshot() != INSTALLER.read_json(
        state / "payload/codex/scripts/.hook-toolchain.json"
    ):
        raise ValueError("Protected hook toolchain changed after preparation")


def predecessor_seal(home, prior, plan, operation):
    # Older digest-pinned plans must still be able to restore their original targets.
    pin = plan.get("previous_marker")
    if operation != "rollback" or "previous_marker" in plan:
        reviewed_marker(pin)
    return INSTALLER.sealed_state(
        prior, home, package_digest=plan["previous_package"], marker_digest=pin
    )


def load_release(home, state, plan_digest, *, operation="check", source_root=None):
    if operation not in {"apply", "check", "rollback"}:
        raise ValueError("Invalid hook release operation")
    plan = read_hook_plan(state, plan_digest)
    source = verified_release_source(home, state, plan, source_root)
    prior = SCOPE.physical(Path(plan["previous"]))
    old = predecessor_seal(home, prior, plan, operation)
    new = INSTALLER.sealed_state(state, home, package_digest=plan["package"])
    if operation != "rollback":
        initial_config_backup(state, new)
    verify_policy_files(old, new, release_source(prior, source), source, state)
    verify_release_targets(home, state, plan, prior)
    verify_release_toolchain(state)
    return plan


def orientation(runtime, staging, plan, name):
    pair = snapshot(runtime / name), snapshot(staging / name)
    before, after = plan["before"][name], plan["after"][name]
    if pair == (before, after):
        return False
    if pair == (after, before):
        return True
    raise ValueError("Hook target changed outside the release: " + name)


def journal_snapshot(path, remaining):
    current = snapshot(path)
    inode = current["identity"][1]
    if inode in remaining and current["record"]["kind"] == "directory":
        mode = remaining.pop(inode)
        if current["record"]["mode"] not in (mode, mode | 0o200):
            raise ValueError("Directory recovery mode changed")
        current["record"]["mode"] = mode
    return current


def verify_journal_targets(runtime, staging, plan, entries):
    """Allow only journalled temporary owner-write bits on exact release directories."""
    remaining = {row["inode"]: row["mode"] for row in entries}
    if len(remaining) != len(entries):
        raise ValueError("Duplicate hook recovery inode")
    for name in TARGETS:
        expected = [plan[edge][name] for edge in ("before", "after")]
        for parent in (runtime, staging):
            current = journal_snapshot(parent / name, remaining)
            if current not in expected:
                raise ValueError("Hook target changed outside the release: " + name)
            expected.remove(current)
    if remaining:
        raise ValueError("Directory rename journal differs from reviewed targets")


def reassigned_devices(runtime, staging, plan):
    """Require one device change and either reviewed orientation per pair."""
    name = next(iter(TARGETS))
    old = plan["before"][name]["identity"][0]
    new = snapshot(runtime / name)["identity"][0]
    rebound = rebind_plan(plan, old, new)
    if old == new:
        raise ValueError("Hook release has no filesystem reassignment")
    INSTALLER.recover_rename_permissions(
        staging.parent,
        runtime,
        verified_devices=(old, new),
        verify=lambda entries: verify_journal_targets(
            runtime, staging, rebound, entries
        ),
    )
    for name in TARGETS:
        orientation(runtime, staging, rebound, name)
    return old, new


def rebind_snapshot(row, old, new):
    device, inode = row["identity"]
    record = row["record"]
    if device != old or record.get("device", old) != old:
        raise ValueError("Hook receipt has inconsistent device identity")
    if "device" in record:
        record = dict(record, device=new)
    return {"identity": [new, inode], "record": record}


def rebind_plan(plan, old, new):
    return plan | {
        edge: {name: rebind_snapshot(row, old, new) for name, row in plan[edge].items()}
        for edge in ("before", "after")
    }


def record_device_recovery(home, state, plan, plan_digest):
    old, new = reassigned_devices(home / ".codex", state / STAGING, plan)
    receipt = {
        "schema_version": 1,
        "plan_digest": plan_digest,
        "state_dir": str(state),
        "recorded_device": old,
        "current_device": new,
    }
    raw = (json.dumps(receipt, sort_keys=True) + "\n").encode()
    pin = digest(raw)
    path = state / f"hook-device-recovery-{pin}.json"
    INSTALLER.publish_desktop_review(path, raw)
    INSTALLER.sync_installation_directory(state)
    if SCOPE.read_regular(path) != raw:
        raise ValueError(
            "Hook device recovery receipt differs from its reviewed content"
        )
    return {
        "status": "recorded",
        "device_recovery_sha256": pin,
        "source_revision": plan["revision"],
    }


def load_device_recovery(state, plan, plan_digest, pin):
    path = state / f"hook-device-recovery-{pin}.json"
    raw = SCOPE.read_regular(path, 4096)
    if digest(raw) != pin:
        raise ValueError("Hook device recovery digest mismatch")
    receipt = json.loads(raw, object_pairs_hook=SCOPE.unique)
    fields = {
        "schema_version",
        "plan_digest",
        "state_dir",
        "recorded_device",
        "current_device",
    }
    if (
        set(receipt) != fields
        or receipt["schema_version"] != 1
        or receipt["plan_digest"] != plan_digest
        or receipt["state_dir"] != str(state)
    ):
        raise ValueError("Hook device recovery does not match this release")
    old, new = (receipt[key] for key in ("recorded_device", "current_device"))
    if (
        any(type(device) is not int or device < 0 for device in (old, new))
        or old == new
    ):
        raise ValueError("Invalid hook device recovery identities")
    return rebind_plan(plan, old, new)


def publish(home, state, plan, action, exchange):
    runtime, staging = home / ".codex", state / STAGING
    if action == "check":
        name = next(iter(TARGETS))
        current = INSTALLER.copy_identity(runtime / name)
        if current is not None and current[0] != plan["before"][name]["identity"][0]:
            old, new = reassigned_devices(runtime, staging, plan)
            raise ValueError(
                f"Hook release is intact but filesystem device changed from {old} to {new}; "
                "the original receipt cannot authorize exchanges"
            )
    INSTALLER.recover_rename_permissions(
        state,
        runtime,
        verify=lambda entries: verify_journal_targets(runtime, staging, plan, entries),
    )
    orientations = {name: orientation(runtime, staging, plan, name) for name in TARGETS}
    if action == "check":
        if not all(orientations.values()):
            raise ValueError("Hook release is not fully active")
        return {"status": "applied", "source_revision": plan["revision"]}
    forward = action == "apply"
    for name in TARGETS if forward else reversed(TARGETS):
        if orientation(runtime, staging, plan, name) != forward:
            with INSTALLER.renameable_directories(
                state, staging / name, runtime / name
            ):
                exchange(staging / name, runtime / name)
        # A retry may follow a successful exchange and failed directory sync.
        INSTALLER.sync_installation_directory(runtime)
        INSTALLER.sync_installation_directory(staging)
        if orientation(runtime, staging, plan, name) != forward:
            raise ValueError("Hook publication did not match the reviewed generation")
    return {
        "status": "applied" if forward else "rolled_back",
        "source_revision": plan["revision"],
    }


def validate_state_location(home, state):
    if (
        state == home
        or not state.is_relative_to(home)
        or state.is_relative_to(home / ".codex")
        or state.is_relative_to(ROOT)
        or ROOT.is_relative_to(state)
    ):
        raise ValueError(
            "Hook release requires private state outside Codex and the checkout"
        )


def prepare_from_args(home, state, args):
    if not args.source_revision or args.bindings or args.plan_digest:
        raise ValueError(
            "Hook preparation requires a signed revision and predecessor marker"
        )
    return prepare(home, state, args.source_revision, args.previous_marker_sha256)


def dispatch(args):
    if args.operation == "prepare-hooks":
        reviewed_marker(args.previous_marker_sha256)
    home = SCOPE.target_home(Path(os.environ["HOME"]), "machine")
    state = SCOPE.physical(args.state_dir)
    validate_state_location(home, state)
    with INSTALLER.installation_lock(home, existing_only=True):
        if args.operation == "prepare-hooks":
            return prepare_from_args(home, state, args)
        return publish_reviewed(home, state, args)


def publish_reviewed(home, state, args):
    if not args.plan_digest:
        raise ValueError("An exact hook release plan digest is required")
    plan = load_release(
        home,
        state,
        args.plan_digest,
        # Recording remount evidence makes no activation claim. A later
        # check or apply independently enforces marker and backup checks.
        operation="rollback" if args.record_device_recovery else args.operation,
        source_root=args.release_source,
    )
    if args.record_device_recovery:
        return record_device_recovery(home, state, plan, args.plan_digest)
    if args.device_recovery_sha256:
        plan = load_device_recovery(
            state, plan, args.plan_digest, args.device_recovery_sha256
        )
    helper = INSTALLER.module(
        "hook_release_exchange",
        state / "payload/codex/scripts/repair-runtime-config-drift.py",
    )
    return publish(home, state, plan, args.operation, helper._exchange_paths)
