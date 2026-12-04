"""Protect the Dots verifier's provider and credential boundaries."""

import base64
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from codex.scripts import pr_repair_ci as provider

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "codex/scripts"


class RepairVerifierTests(unittest.TestCase):
    def test_compares_hosted_commands_with_exact_source(self):
        source = (ROOT / ".circleci/config.yml").read_text()
        config = yaml.safe_load(source)
        job = config["workflows"]["repair-verification"]["jobs"][0][provider.JOB]
        self.assertEqual(job["filters"]["branches"]["only"], provider.BRANCH)
        self.assertEqual(job["context"], "dots-repair-verifier")

        def read(*args):
            if args[0] == "gh":
                return {
                    "type": "file", "encoding": "base64", "content": base64.encodebytes(source.encode()).decode()
                }
            if args[1] == "api":
                return {"source": source}
            return execution

        commands = [step["run"]["command"] for step in config["jobs"][provider.JOB]["steps"]
                    if isinstance(step, dict) and "run" in step]
        execution = {
            "id": "provider-job",
            "name": provider.JOB,
            "execution": 0,
            "steps": [{"type": "run", "outcome": "succeeded", "command": command}
                      for command in commands],
        }
        provider._verify_execution(read, "a" * 40, "pipeline", "provider-job")
        execution["steps"][0]["command"] += "\nfalse"
        with self.assertRaisesRegex(ValueError, "executed commands differ"):
            provider._verify_execution(read, "a" * 40, "pipeline", "provider-job")

    def test_latest_workflow_attempt_controls_clearance(self):
        first = {"name": provider.WORKFLOW, "id": "original",
                 "created_at": "2026-12-04T15:00:00Z", "status": "failed"}
        rerun = {"name": provider.WORKFLOW, "id": "rerun",
                 "created_at": "2026-12-04T16:12:00+01:00", "status": "success"}
        inventory = {"items": [rerun, first]}
        self.assertEqual(provider._latest_successful_workflow(inventory)["id"], "rerun")

        first["status"] = "success"
        rerun["status"] = "failed"
        with self.assertRaisesRegex(ValueError, "latest protected CircleCI workflow"):
            provider._latest_successful_workflow(inventory)
        rerun["created_at"] = "2026-12-04T16:00:00+01:00"
        with self.assertRaisesRegex(ValueError, "attempt time is ambiguous"):
            provider._latest_successful_workflow(inventory)
        with self.assertRaisesRegex(ValueError, "workflow inventory is incomplete"):
            provider._latest_successful_workflow({**inventory, "next_page_token": "unread"})

    def test_rechecks_latest_pipeline_after_reading_artifact(self):
        revision = "a" * 40
        initial = ("pipeline-original", "workflow-original", "job-original", 1)
        newer = ("pipeline-new", "workflow-new", "job-new", 2)
        workflow = {"name": provider.WORKFLOW, "id": initial[1],
                    "created_at": "2026-12-04T15:00:00Z", "status": "success"}

        def command(args):
            return json.dumps({"items": [] if args[-1].endswith("/artifacts") else [workflow]})

        arguments = {"repository": provider.REPOSITORY, "number": 58, "head": "b" * 40,
                     "inventory_digest": "c" * 64, "command": command}
        with (patch.object(provider, "_protected_revision", return_value=revision),
              patch.object(provider, "_verify_execution"),
              patch.object(provider, "_verified_artifact", return_value="fixture-artifact"),
              patch.object(provider, "_successful_job", side_effect=[initial, initial, initial, newer])):
            report = provider.protected_report(**arguments)
            self.assertEqual(report["run_id"], initial[0])
            with self.assertRaisesRegex(ValueError, "protected verifier run changed"):
                provider.protected_report(**arguments)

    def test_ci_identity_binds_credential_to_github_subprocess_only(self):
        revision = "a" * 40
        with tempfile.TemporaryDirectory(dir=Path("/tmp").resolve()) as fixture:
            with (patch.dict(os.environ, {"HOME": fixture, "DOTS_TEST_HOME": fixture}, clear=True),
                  patch.object(sys, "path", [str(SCRIPTS), *sys.path])):
                spec = importlib.util.spec_from_file_location("repair_producer", SCRIPTS / "verify-review-repairs.py")
                producer = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(producer)
        environment = {"CIRCLECI": "true", "CIRCLE_BRANCH": provider.BRANCH, "CIRCLE_PROJECT_ID": provider.PROJECT,
                       "CIRCLE_SHA1": revision, "CIRCLE_JOB": provider.JOB}
        with (patch.dict(os.environ, environment, clear=True),
              patch.object(producer.READINESS, "git", side_effect=[f"https://github.com/{provider.REPOSITORY}.git", ""]),
              patch.object(producer.READINESS, "run_command") as command):
            runner = producer.ci_github_runner(ROOT, revision, "fixture-token")
            runner(["git", "status"], ROOT)
            self.assertNotIn("env", command.call_args.kwargs)
            runner(["gh", "api", f"repos/{provider.REPOSITORY}"], ROOT)
            self.assertEqual(command.call_args.kwargs["env"]["GH_TOKEN"], "fixture-token")
            self.assertNotIn("GH_TOKEN", os.environ)
            self.assertNotIn("fixture-token", json.dumps(command.call_args.args[0]))
            os.environ["CIRCLE_BRANCH"] = "candidate"
            with self.assertRaisesRegex(ValueError, "dedicated CircleCI"):
                producer.ci_github_runner(ROOT, revision, "fixture-token")
