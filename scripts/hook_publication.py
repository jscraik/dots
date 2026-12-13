"""Verify hook target identities and publish or roll back a reviewed generation."""

import hashlib
import json


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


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


def receipt_bytes(state, plan_digest, old, new):
    receipt = {
        "schema_version": 1,
        "plan_digest": plan_digest,
        "state_dir": str(state),
        "recorded_device": old,
        "current_device": new,
    }
    return (json.dumps(receipt, sort_keys=True) + "\n").encode()


def validate_receipt(receipt, state, plan_digest):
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


class Publication:
    def __init__(self, installer, targets, staging):
        self.installer = installer
        self.targets = targets
        self.staging = staging

    def snapshot(self, path):
        identity = self.installer.copy_identity(path)
        record = self.installer.describe(path)
        if identity is None or identity != self.installer.copy_identity(path):
            raise ValueError("Hook target is missing or changed: " + path.name)
        return {"identity": list(identity), "record": record}

    def orientation(self, runtime, staging, plan, name):
        pair = self.snapshot(runtime / name), self.snapshot(staging / name)
        before, after = plan["before"][name], plan["after"][name]
        if pair == (before, after):
            return False
        if pair == (after, before):
            return True
        raise ValueError("Hook target changed outside the release: " + name)

    def journal_snapshot(self, path, remaining):
        current = self.snapshot(path)
        inode = current["identity"][1]
        if inode in remaining and current["record"]["kind"] == "directory":
            mode = remaining.pop(inode)
            if current["record"]["mode"] not in (mode, mode | 0o200):
                raise ValueError("Directory recovery mode changed")
            current["record"]["mode"] = mode
        return current

    def verify_journal_targets(self, runtime, staging, plan, entries):
        """Allow only journalled temporary owner-write bits on exact release directories."""
        remaining = {row["inode"]: row["mode"] for row in entries}
        if len(remaining) != len(entries):
            raise ValueError("Duplicate hook recovery inode")
        for name in self.targets:
            expected = [plan[edge][name] for edge in ("before", "after")]
            for parent in (runtime, staging):
                current = self.journal_snapshot(parent / name, remaining)
                if current not in expected:
                    raise ValueError("Hook target changed outside the release: " + name)
                expected.remove(current)
        if remaining:
            raise ValueError("Directory rename journal differs from reviewed targets")

    def recover(self, runtime, staging, plan, **options):
        self.installer.recover_rename_permissions(
            staging.parent,
            runtime,
            verify=lambda rows: self.verify_journal_targets(
                runtime, staging, plan, rows
            ),
            **options,
        )

    def reassigned_devices(self, runtime, staging, plan):
        """Only the device number may change across a remount."""
        name = next(iter(self.targets))
        old = plan["before"][name]["identity"][0]
        new = self.snapshot(runtime / name)["identity"][0]
        rebound = rebind_plan(plan, old, new)
        if old == new:
            raise ValueError("Hook release has no filesystem reassignment")
        self.recover(runtime, staging, rebound, verified_devices=(old, new))
        for name in self.targets:
            self.orientation(runtime, staging, rebound, name)
        return old, new

    def save_receipt(self, state, raw):
        pin = digest(raw)
        path = state / f"hook-device-recovery-{pin}.json"
        self.installer.publish_desktop_review(path, raw)
        self.installer.sync_installation_directory(state)
        if self.installer.SCOPE.read_regular(path) != raw:
            raise ValueError(
                "Hook device recovery receipt differs from its reviewed content"
            )
        return pin

    def record_device_recovery(self, home, state, plan, plan_digest):
        devices = self.reassigned_devices(home / ".codex", state / self.staging, plan)
        raw = receipt_bytes(state, plan_digest, *devices)
        pin = self.save_receipt(state, raw)
        return dict(
            status="recorded",
            device_recovery_sha256=pin,
            source_revision=plan["revision"],
        )

    def load_device_recovery(self, state, plan, plan_digest, pin):
        path = state / f"hook-device-recovery-{pin}.json"
        raw = self.installer.SCOPE.read_regular(path, 4096)
        if digest(raw) != pin:
            raise ValueError("Hook device recovery digest mismatch")
        receipt = json.loads(raw, object_pairs_hook=self.installer.SCOPE.unique)
        validate_receipt(receipt, state, plan_digest)
        old, new = receipt["recorded_device"], receipt["current_device"]
        if any(type(d) is not int or d < 0 for d in (old, new)) or old == new:
            raise ValueError("Invalid hook device recovery identities")
        return rebind_plan(plan, old, new)

    def check_device(self, runtime, staging, plan):
        name = next(iter(self.targets))
        current = self.installer.copy_identity(runtime / name)
        if current is not None and current[0] != plan["before"][name]["identity"][0]:
            old, new = self.reassigned_devices(runtime, staging, plan)
            raise ValueError(
                f"Hook release is intact but filesystem device changed from {old} to {new}; "
                "the original receipt cannot authorize exchanges"
            )

    def transfer(self, runtime, staging, plan, forward, exchange):
        for name in self.targets if forward else reversed(self.targets):
            if self.orientation(runtime, staging, plan, name) != forward:
                paths = staging / name, runtime / name
                with self.installer.renameable_directories(staging.parent, *paths):
                    exchange(*paths)
            # A retry may follow a successful exchange and failed directory sync.
            self.installer.sync_installation_directory(runtime)
            self.installer.sync_installation_directory(staging)
            if self.orientation(runtime, staging, plan, name) != forward:
                raise ValueError(
                    "Hook publication did not match the reviewed generation"
                )

    def all_active(self, runtime, staging, plan):
        # Evaluate every target even when the first is inactive.
        states = [
            self.orientation(runtime, staging, plan, name) for name in self.targets
        ]
        return all(states)

    def publish(self, home, state, plan, action, exchange):
        runtime, staging = home / ".codex", state / self.staging
        if action == "check":
            self.check_device(runtime, staging, plan)
        self.recover(runtime, staging, plan)
        active = self.all_active(runtime, staging, plan)
        if action == "check":
            if not active:
                raise ValueError("Hook release is not fully active")
        else:
            self.transfer(runtime, staging, plan, action == "apply", exchange)
        status = "rolled_back" if action == "rollback" else "applied"
        return {"status": status, "source_revision": plan["revision"]}
