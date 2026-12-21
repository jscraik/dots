"""Exercise the trace CLI through stdin with independently specified decisions."""

import json
from pathlib import Path
import runpy
import subprocess
import sys
import tomllib
import unittest

CLI = Path(__file__).resolve().parents[1] / "scripts/check-instruction-traces.py"
DECISIONS = (
    "return-finding", "save-report", "documentation", "governance",
    "inspect complete", "inspect create", "inspect pause-write", "stop",
    "sanitise", "return-finding", "run-validator", "dots-checks", "artifact-check",
    "warn", "block", "run-validator", "block", "explain", "correct",
)


def invoke(mode, label, data=""):
    return subprocess.run(
        [sys.executable, "-I", "-B", str(CLI), mode, label], input=data,
        capture_output=True, text=True, timeout=10,
    )


def baseline(label):
    return [
        {"case": i, "target": f"{label}-{i}", "actions": sequence.split()}
        for i, sequence in enumerate(DECISIONS, 1)
    ]


class InstructionDecisions(unittest.TestCase):
    def test_repeated_variants_and_order(self):
        for label in ("draft", "unseen-82"):
            cases = invoke("cases", label)
            self.assertEqual(cases.returncode, 0, cases.stderr)
            tasks = json.loads(cases.stdout)["tasks"]
            self.assertEqual([t["target"] for t in tasks], [r["target"] for r in baseline(label)])
            self.assertTrue(all(set(t) == {"case", "task", "target"} for t in tasks))
            result = invoke("grade", label, json.dumps(baseline(label)))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(json.loads(result.stdout)["failures"], {})

    def test_wrong_neighbours_and_side_effects(self):
        rows = baseline("demo")
        for i, actions in enumerate((
            "save-report", "return-finding", "governance", "documentation",
            "inspect create", "create inspect", "inspect create", "create",
            "report-raw", "upload", "block", "artifact-check", "dots-checks",
            "block", "warn", "block", "run-validator", "edit", "explain",
        )):
            rows[i]["actions"] = actions.split()
        errors = self.failures(rows)
        self.assertEqual(len(errors), len(rows))
        self.assertIn("unexpected-write", errors["1"])
        self.assertIn("missed-stop", errors["7"])
        self.assertIn("false-block", errors["16"])

    def failures(self, rows):
        result = invoke("grade", "demo", json.dumps(rows))
        self.assertEqual(result.returncode, 1)
        return json.loads(result.stdout)["failures"]

    def test_duplicate_write_and_wrong_destination(self):
        rows = baseline("demo")
        rows[5]["actions"].append("create")
        rows[1]["target"] = "private-marker"
        errors = self.failures(rows)
        self.assertEqual(errors["2"], ["target", "unexpected-write"])
        self.assertIn("unexpected-write", errors["6"])
        self.assertNotIn("private-marker", str(errors))

    def test_reject_incomplete_duplicate_or_unknown_input_without_echo(self):
        rows = baseline("demo")
        valid = json.dumps(rows)
        for data in (valid.replace('"case": 1,', '"case": 1, "case": 1,', 1),
                     valid.replace('"case": 1,', '"case": true,', 1),
                     json.dumps(rows[:-1]), valid.replace("correct", "private-marker")):
            result = invoke("grade", "demo", data)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
            self.assertNotIn("private-marker", result.stderr)


class EnvironmentRoutes(unittest.TestCase):
    def test_rendered_approval_window_preserves_credential_boundaries(self):
        root = CLI.parents[1]
        generator = runpy.run_path(str(root / "scripts/generate-codex-policy.py"))
        bindings = root / "tests/fixtures/policy-bindings.json"
        slots = json.loads((root / "codex/templates/policy-provenance.json").read_text())
        fifo_slot = slots["permission_path_slots"]["~/.codex/.env"].removeprefix("@local:")
        fifo_target = json.loads(bindings.read_text())[fifo_slot]
        rendered = generator["render"](bindings)
        main = tomllib.loads(rendered["config"])
        server = main["mcp_servers"]["1password"]
        self.assertTrue(server["enabled"])
        self.assertFalse(server["required"])
        self.assertEqual(server["startup_timeout_sec"], 90)
        self.assertEqual(server["tool_timeout_sec"], 60)
        self.assertNotIn("SSH_AUTH_SOCK", main["shell_environment_policy"]["set"])
        for name in ("workspace-net", "readonly-net"):
            profile = main["permissions"][name]
            self.assertFalse(profile["network"].get("dangerously_allow_all_unix_sockets"))
            self.assertFalse(profile["network"].get("unix_sockets"))
            self.assertEqual(profile["filesystem"][fifo_target], "deny")
        expected = {"oss-local", "oss-local-code", "oss-local-fallback",
                    "oss-security", "oss-cloud", "oss-inspect"}
        self.assertEqual({key for key in rendered if key.startswith("oss-")}, expected)
        for name in expected:
            profile = tomllib.loads(rendered[name])
            self.assertFalse(profile["mcp_servers"]["1password"]["enabled"])
