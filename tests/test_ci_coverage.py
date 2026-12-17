"""Coverage is an exact comparison, including near the advisory target."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import check_ci_coverage as gate


def report(hit, total):
    return {
        "totals": {
            "covered_lines": hit,
            "num_statements": total,
            "missing_lines": total - hit,
        }
    }


class CoverageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.report = Path(tmp.name) / "coverage.json"

    def invoke(self, content, expected):
        self.report.write_text(json.dumps(content))
        command = [
            sys.executable,
            "-B",
            gate.__file__,
            str(self.report),
            gate.INITIAL_MAIN,
        ]
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=10, check=False
        )
        self.assertEqual(result.returncode, expected, result.stderr)
        return result.stdout + result.stderr

    def test_advisory_target_and_exact_comparison(self):
        hits, total = gate.INITIAL_COUNTS
        self.assertIn("not yet reached", self.invoke(report(hits, total), 0))
        self.assertIn("not yet reached", self.invoke(report(20417, 29119), 0))
        self.assertIn("90% target: reached", self.invoke(report(9, 10), 0))
        below = report(hits * 1000 - 1, total * 1000)
        self.assertIn("regressed", self.invoke(below, 1))

    def test_invalid_reports_cannot_clear(self):
        bad_count = report(4, 5)
        bad_count["totals"]["missing_lines"] = True
        invalid = report(4, 5)
        invalid["totals"]["missing_lines"] = 0
        for value in (
            {},
            report(0, 0),
            report(-1, 9),
            report(True, 1),
            report(6, 5),
            invalid,
            bad_count,
            report(0, 10),
        ):
            with self.subTest(value=value):
                self.assertIn("unavailable", self.invoke(value, 2))

    def prepare_pipeline(self):
        self.revision = "d" * 40
        self.identity = {
            "repo_full_name": "jscraik/dots",
            "branch": "main",
            "checkout_sha": self.revision,
        }
        self.pipeline = {
            "project_slug": gate.PROJECT,
            "id": "1" * 32,
            "trigger_parameters": {"github_app": self.identity},
        }
        self.workflow = {
            "pipeline_id": "11111111-1111-1111-1111-111111111111",
            "name": "dots-validation",
            "status": "success",
            "id": "2" * 32,
        }
        self.jobs = [
            {
                "project_slug": gate.PROJECT,
                "name": name,
                "status": "success",
                "id": str(i) * 32,
            }
            for i, name in enumerate(("validate", "coverage"), start=3)
        ]
        self.report.write_text(json.dumps(report(91, 100)))

    def compare(self, reference):
        pages = [
            {"items": [self.pipeline]},
            {"items": [self.workflow | {"status": "failed"}, self.workflow]},
            {"items": self.jobs},
            reference,
        ]
        with patch.object(gate, "fetch", side_effect=pages):
            return gate.main([str(self.report), self.revision])

    def test_running_main_waits_for_exact_workflow_then_compares(self):
        self.prepare_pipeline()
        running = self.workflow | {"status": "running"}
        for hits, expected in ((91, 0), (92, 1)):
            pages = [
                {"items": [self.pipeline]},
                {"items": [running]},
                {"items": [self.workflow]},
                {"items": self.jobs},
                report(hits, 100),
            ]
            with patch.object(gate, "fetch", side_effect=pages) as fetch, patch("time.sleep") as sleep:
                self.assertEqual(gate.main([str(self.report), self.revision]), expected)
                sleep.assert_called_once_with(60)
                self.assertEqual(fetch.call_args_list[1], fetch.call_args_list[2])

    def test_running_main_cannot_wait_indefinitely_or_switch_revision(self):
        self.prepare_pipeline()
        running = self.workflow | {"status": "running"}
        wrong = self.identity | {"checkout_sha": "a" * 40}
        other = self.pipeline | {"id": "5" * 32, "trigger_parameters": {"github_app": wrong}}
        pages = [{"items": [other, self.pipeline]}] + [{"items": [running]}] * 46
        with patch.object(gate, "fetch", side_effect=pages) as fetch, patch("time.sleep") as sleep:
            self.assertEqual(gate.main([str(self.report), self.revision]), 2)
            self.assertEqual(sleep.call_count, 45)
            self.assertEqual(fetch.call_count, 47)

    def test_unrelated_or_failed_workflow_never_triggers_wait(self):
        self.prepare_pipeline()
        for change in ({"name": "other"}, {"pipeline_id": "other"}, {"status": "failed"}):
            workflow = self.workflow | {"status": "running"} | change
            pages = [{"items": [self.pipeline]}, {"items": [workflow]}]
            with patch.object(gate, "fetch", side_effect=pages), patch("time.sleep") as sleep:
                self.assertEqual(gate.main([str(self.report), self.revision]), 2)
                sleep.assert_not_called()

    def test_main_measures_without_a_previous_report(self):
        self.report.write_text(json.dumps(report(1, 2)))
        with patch.object(
            gate, "fetch", side_effect=AssertionError("unexpected lookup")
        ):
            self.assertEqual(gate.main([str(self.report), "--publish-main"]), 0)
            self.assertEqual(gate.main([str(self.report), ""]), 2)
            self.report.write_text("{}")
            self.assertEqual(gate.main([str(self.report), "--publish-main"]), 2)

    def test_even_above_target_cannot_drop(self):
        self.prepare_pipeline()
        self.assertEqual(self.compare(report(92, 100)), 1)
        self.assertEqual(self.compare(report(91, 100)), 0)

    def test_mismatched_main_cannot_be_substituted(self):
        self.prepare_pipeline()
        for key, wrong in (
            ("branch", "other"),
            ("checkout_sha", "e" * 40),
            ("repo_full_name", "other/dots"),
        ):
            with self.subTest(key=key), patch.dict(self.identity, {key: wrong}):
                self.assertEqual(self.compare(report(1, 2)), 2)
        self.workflow["pipeline_id"] = "different"
        self.assertEqual(self.compare(report(1, 2)), 2)

    def test_missing_or_failed_reference_blocks(self):
        self.prepare_pipeline()
        for reference in (OSError("expired"), {}, report(1, 0)):
            self.assertEqual(self.compare(reference), 2)
        for job in self.jobs:
            with patch.dict(job, status="failed"):
                self.assertEqual(self.compare(report(1, 2)), 2)
        self.workflow["status"] = "failed"
        self.assertEqual(self.compare(report(1, 2)), 2)
        self.workflow["status"] = "success"
        self.jobs.pop()
        self.assertEqual(self.compare(report(1, 2)), 2)
