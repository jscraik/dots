"""Exercise standalone helper contracts in disposable homes."""

import json
import os
import unittest

from helper_fixture import HelperFixture
from policy_fixture import PolicyFixture


class HelperContractTests(unittest.TestCase):
    def setUp(self):
        self.fixture = HelperFixture(self)
        self.repo = self.fixture.repo

    def invoke(self, script, *args, code=0):
        result = self.fixture.helper(script, *map(str, args))
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout

    def test_metadata_preserves_locks_and_recovers_after_owner_removal(self):
        args = ("git_metadata_core.py", "--repo-root", self.repo, "--json")
        self.assertEqual(json.loads(self.invoke(*args))["status"], "pass")
        for name in ("index.lock", "HEAD.lock"):
            with self.subTest(name=name):
                path = self.repo / ".git" / name
                path.write_bytes(b"owned")
                os.utime(path, (1, 1))
                report = json.loads(self.invoke(*args, code=78))
                self.assertTrue(report["reason_codes"])
                self.assertEqual(path.read_bytes(), b"owned")
                path.unlink()
        self.assertEqual(json.loads(self.invoke(*args))["status"], "pass")
        blocked = json.loads(self.invoke(*args, "--no-write-probe", code=78))
        self.assertIn("metadata_write_probe_disabled", blocked["reason_codes"])

    def test_metadata_invalid_usage_is_diagnostic(self):
        report = self.invoke("git_metadata_core.py", "--lock-max-age-seconds", "bad", code=64)
        self.assertIn("invalid_usage", report)

    def test_routing_requires_the_instruction_tree(self):
        args = ("validate-instruction-routing.py", "--root", self.repo)
        self.assertIn("OK", self.invoke(*args))
        (self.fixture.codex / "instructions/README.md").write_text("Missing links\n")
        self.assertIn("README.md", self.invoke(*args, code=1))

    def test_sweep_needs_fresh_artifacts_in_both_roots(self):
        first, second = (self.repo / name for name in ("collector", "usage"))
        args = ("daily_sweep_evidence_preflight.py", "--session-collector-root", first,
                "--usage-data-root", second, "--now", "200000", "--max-age-hours", "1")
        self.assertIn("missing", json.loads(self.invoke(*args, code=1))["blocked_reason"])
        for root in (first, second):
            root.mkdir()
            artifact = root / "events.json"
            artifact.write_text("{}")
            os.utime(artifact, (199999, 199999))
        self.assertEqual(json.loads(self.invoke(*args))["status"], "pass")
        os.utime(first / "events.json", (1, 1))
        self.assertEqual(json.loads(self.invoke(*args, code=1))["status"], "blocked")

    def test_summary_does_not_replace_good_output_after_invalid_input(self):
        args = ("render-agent-artifact-summary.py", "--root", self.repo)
        self.assertIn("No agent run manifests", self.invoke(*args))
        path = self.repo / "artifacts/agent-runs/a/manifest.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"status": "blocked", "agent_role": "reviewer",
                                    "accountability": {"blocked_reason": "missing evidence"}}))
        target = self.repo / "summary.md"
        self.invoke(*args, "--out", target)
        before = target.read_text()
        for text in ("reviewer", "missing evidence", "Manifests: 1"):
            self.assertIn(text, before)
        for bad in ("[]", "{"):
            path.write_text(bad)
            self.assertIn("manifest", self.invoke(*args, "--out", target, code=1))
            self.assertEqual(target.read_text(), before)


class ReviewHistoryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = HelperFixture(self)
        self.packet = self.fixture.repo / "packet.json"
        self.evidence = "https://github.com/example/project/pull/7"
        self.identity = dict(base_sha="a" * 40, head_sha="b" * 40,
                             policy_revision="c" * 40, reviewed_scope=["main.py"])

    def run_record(self, day):
        return dict(self.identity, run_id=f"run_{day}", outcome="completed",
                    reviewer="actor_reviewer", observed_at=f"2026-01-0{day}T12:00:00Z",
                    evidence_ref=self.evidence, findings=[], responses=[], rechecks=[])

    def report(self, *runs, code=0):
        packet = dict(self.identity, schema_version="review-finding-history/v1",
                      repository="example/project", pr_number=7, author="actor_author", runs=runs)
        source = json.dumps(packet)
        self.packet.write_text(source)
        result = self.fixture.helper("pr_finding_history.py", str(self.packet))
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertEqual(self.packet.read_text(), source)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["readiness_claimed"])
        return payload

    def test_observation_needs_an_independent_recheck(self):
        first, second = self.run_record(1), self.run_record(2)
        shared = dict(subject="finding_one", evidence_ref=self.evidence)
        first["findings"] = [dict(shared, anchor="save", invariant="persist changes",
                                  path="main.py", line=1, lens="correctness", consequence="lost edits",
                                  confidence="confirmed", severity="P1", blocking=True)]
        self.assertEqual(self.report(first)["reconciliation_status"], "blocked")
        second["responses"] = [dict(shared, action="fix", reason="save before returning")]
        second["rechecks"] = [dict(shared, result="verified_fixed", reviewer="actor_peer",
                                   reason="checked saved data", checked_head=self.identity["head_sha"])]
        fixed = self.report(first, second)
        self.assertEqual(fixed["reconciliation_status"], "no_blocking_findings")
        self.identity["head_sha"] = "d" * 40
        self.assertEqual(self.report(first, second)["reconciliation_status"], "unverified")

    def test_reject_inconsistent_evidence(self):
        first = self.run_record(1)
        for change in ({"run_id": "run_1"}, {"evidence_ref": self.evidence + "0"},
                       {"observed_at": first["observed_at"]}, {"reviewed_scope": ["../x"]}):
            with self.subTest(change=change):
                result = self.report(first, self.run_record(2) | change, code=2)
                self.assertEqual(result["status"], "invalid")


class StaticPolicyTests(unittest.TestCase):
    def test_static_policy_distinguishes_native_validation(self):
        fixture = PolicyFixture(self)
        result = fixture.script("validate-execpolicy-rules.py", "--static-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("native execpolicy cases were not run", result.stdout)
        rules = fixture.codex / "rules/default.rules"
        rules.write_text("")
        result = fixture.script("validate-execpolicy-rules.py", "--static-only")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

    def test_scratch_self_check_leaves_config_intact(self):
        fixture = PolicyFixture(self)
        config = fixture.codex / "config.toml"
        before = config.read_bytes()
        result = fixture.script("scrub-codex-scratch-projects.py", "--self-test", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["removed_count"], 1)
        self.assertEqual(config.read_bytes(), before)
