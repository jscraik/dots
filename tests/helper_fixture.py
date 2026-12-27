"""Accepted helper resources assembled exclusively inside the owned test HOME."""

import importlib.util
import json
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from time import monotonic

from coverage_fixture import fixture_python_no_bytecode
from policy_fixture import ROOT, PolicyFixture


# Local coverage profile on d8e3ff6. Only cases over two seconds need individual
# weights. The other 297 cases averaged 61 ms. These are scheduling hints only.
NESTED_MILLISECONDS = {
    "test_pr_readiness.PrReadinessTests.test_coderabbit_reply_wrapper_preserves_review_boundaries": 85417,
    "test_pr_readiness.PrReadinessTests.test_completed_source_verdict_does_not_turn_failed_review_into_clearance": 37840,
    "test_pending_hook_findings.HookFindingRegressionTests.test_hostile_same_worktree_scripts_remain_inert_in_every_permission_mode": 24791,
    "test_pr_readiness.PrReadinessTests.test_coderabbit_fixed_learning_appendix_is_decoration": 24186,
    "test_pr_readiness.PrReadinessTests.test_plain_coderabbit_mention_is_decoration_in_complete_reply": 17121,
    "test_pending_hook_findings.HookFindingRegressionTests.test_ambiguous_commit_targets_do_not_run_tests": 14394,
    "test_pending_hook_findings.HookFindingRegressionTests.test_quoted_and_negated_prompt_examples_are_not_blocked": 13971,
    "test_pr_readiness.PrReadinessTests.test_coderabbit_inspection_disclosure_is_not_arbitrary_verdict_prose": 13552,
    "test_pending_hook_findings.HookFindingRegressionTests.test_commit_is_denied_without_executing_repository_tests": 12235,
    "test_pending_hook_findings.HookFindingRegressionTests.test_cross_worktree_targets_never_execute_validation": 11988,
    "test_pr_readiness.PrReadinessTests.test_source_inspection_reports_retain_complete_envelopes_and_provenance": 11904,
    "test_pending_hook_findings.HookFindingRegressionTests.test_tool_working_directory_cannot_expand_active_worktree": 8912,
    "test_pending_hook_findings.HookFindingRegressionTests.test_missing_active_directory_cannot_use_tool_directory_as_authority": 6091,
    "test_pr_readiness.PrReadinessTests.test_coderabbit_reply_requires_analysis_evidence": 5244,
    "test_pending_hook_findings.HookFindingRegressionTests.test_post_tool_feedback_classifies_stderr_without_persisting_raw_output": 5178,
    "test_pending_hook_findings.HookFindingRegressionTests.test_git_metadata_keeps_writable_git_and_mise_config_inert": 4978,
    "test_pr_readiness.PrReadinessTests.test_coderabbit_learning_disclosure_is_context_not_clearance": 4973,
    "test_pending_hook_findings.HookFindingRegressionTests.test_lifeos_uses_same_prompt_boundary": 4948,
    "test_pr_readiness.PrReadinessTests.test_coderabbit_metadata_verification_disclosure_requires_complete_layout": 4619,
    "test_pr_readiness.PrReadinessTests.test_valid_provider_controls_isolate_each_clearance_rejection": 4556,
    "test_pr_readiness.PrReadinessTests.test_tool_trace_fences_do_not_hide_unknown_review_content": 4436,
    "test_pr_readiness.PrReadinessTests.test_coderabbit_command_trace_rejects_additional_blank_lines": 4343,
    "test_pr_readiness.PrReadinessTests.test_native_bot_clearance_formats_are_identity_and_head_bound": 3655,
    "test_pr_readiness.PrReadinessTests.test_parser_timeout_stops_descendant_work": 3041,
    "test_pending_hook_findings.HookFindingRegressionTests.test_same_worktree_symlink_components_are_rejected_before_git": 2522,
}


def fixture_batches(cases, *, part=None):
    if part is not None:
        # Both hook tests partition the same ordered catalogue before balancing workers.
        parts = balanced_groups(cases)
        if len(parts) != 2 or part not in (0, 1):
            raise ValueError("Expected two nonempty fixture partitions")
        cases = parts[part]
    return balanced_groups(cases)


def balanced_groups(cases):
    from scripts.run_ci_tests import place_cases, verify_assignment

    if not cases:
        raise ValueError("Empty fixture catalogue")
    loads = [0] * min(2, len(cases))
    locations = place_cases(cases, NESTED_MILLISECONDS, loads, fallback=61)
    groups = [[] for _ in loads]
    for case in cases:
        groups[locations[case]].append(case)
    verify_assignment(cases, groups)
    return groups


class HelperFixture(PolicyFixture):
    def __init__(self, testcase):
        super().__init__(testcase)
        self.provenance = json.loads(
            (ROOT / "codex/templates/helper-provenance.json").read_text()
        )
        for row in self.provenance["files"]:
            source = ROOT / row["path"]
            relative = row["path"].removeprefix("tests/fixtures/configs-contract/")
            target = self.repo / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        for name in (
            "codex/scripts/helper_fixture_scope.py",
            "codex/scripts/tests/test_pr_coderabbit_defaults.py",
            "codex/templates/helper-provenance.json",
            "codex/scripts/adapt-hook-fixture-event.py",
            "codex/scripts/core-hook-fixture-manifest.py",
            "AGENTS.md",
            "README.md",
            ".gitignore",
        ):
            target = self.repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, target)
        self.env.update(
            {
                "GH_CONFIG_DIR": str(self.home / ".config/gh"),
                "DOTS_FIXTURE_ROOT": str(self.home),
                "PYTHONPATH": str(self.codex / "scripts"),
                "GH_PROMPT_DISABLED": "1",
                "GIT_TERMINAL_PROMPT": "0",
            }
        )
        self.env.pop("CODEX_VALIDATION_UV_PYTHON", None)
        self.env["CODEX_VALIDATION_PYTHON"] = sys.executable

    def prepare_governance_inputs(self):
        """Create fictional workspace observations; never import private records."""
        docs = self.codex / "docs/hooks-governance"
        example = self.home / "dev/example-project"
        example.mkdir()
        (example / "prek.toml").write_text("[tools]\n")
        (example / "Makefile").write_text(
            "hooks-pre-commit:\n\techo fixture\nhooks-pre-push:\n\techo fixture\nhooks-commit-msg:\n\techo fixture\n"
        )
        (example / "example.py").write_text(
            'def public_example():\n    """Synthetic public API."""\n    return 1\n'
        )
        (example / "package.json").write_text(
            json.dumps(
                {
                    "simple-git-hooks": {
                        "commit-msg": "node scripts/synthetic-commit-policy.js $1"
                    }
                }
            )
        )
        manifest = docs / "repo-scope.manifest.json"
        manifest.write_text(
            json.dumps(
                {
                    "workspace_root": str(self.home / "dev"),
                    "repos": {"in_scope": ["example-project"], "excluded": []},
                }
            )
        )
        inventory = docs / "repo-profile-matrix.json"
        result = self.helper(
            "hook-governance/inventory_repos.py",
            "--manifest",
            str(manifest),
            "--out",
            str(inventory),
        )
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        rules = json.loads((docs / "public-api-rules.yaml").read_text())
        rules["repositories"]["example-project"] = {
            "public_api_rule_id": "fixture-public",
            "public_api_rule_version": "2026-11-11",
            "framework_mapping_source": "explicit-synthetic-fixture",
            "rules": [],
        }
        (docs / "public-api-rules.yaml").write_text(json.dumps(rules))
        (docs / "docstring-ratchet-metrics.json").write_text(
            json.dumps(
                {
                    "schema_version": "docstring-ratchet-metrics.v1",
                    "repositories": {
                        "example-project": {
                            "false_positive_rate_weekly": [0.01, 0.01],
                            "unresolved_high_conf_suppressions_over_7d": 0,
                        }
                    },
                }
            )
        )
        result = self.helper(
            "hook-governance/generate_conformance.py",
            "--manifest",
            str(manifest),
            "--inventory",
            str(inventory),
            "--out-mode",
            "repo-local",
        )
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        report = self.home / "synthetic-workflow.json"
        report.write_text(
            json.dumps({"items": [], "schema_version": "fixture-workflow/v1"})
        )
        self.env["CODEX_WORKFLOW_PRIORITY_GATE_REPORT"] = str(report)
        # The duplication validator needs a real, local target-history baseline.
        for arguments in (
            ["add", "."],
            [
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "synthetic validator fixture",
            ],
            ["update-ref", "refs/heads/main", "HEAD"],
            ["update-ref", "refs/remotes/origin/main", "HEAD"],
        ):
            subprocess.run(
                ["git", "-C", str(self.repo), *arguments],
                env=self.env,
                check=True,
                capture_output=True,
                timeout=15,
            )
        result = self.project()
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)

    def helper(self, name, *arguments, timeout=90, extra_env=None):
        command = ["bash"] if name.endswith(".sh") else fixture_python_no_bytecode(self.repo)
        return subprocess.run(
            [*command, str(self.codex / "scripts" / name), *arguments],
            cwd=self.codex,
            env=self.env | (extra_env or {}),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def accepted_tests(self, pattern, timeout=120):
        return subprocess.run(
            [
                *fixture_python_no_bytecode(self.repo),
                "-m",
                "unittest",
                "discover",
                "-s",
                str(self.codex / "scripts/tests"),
                "-p",
                pattern,
                "-v",
            ],
            env=self.env,
            cwd=self.repo,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def discover_accepted_cases(self, pattern, deadline):
        directory = self.codex / "scripts/tests"
        pythonpath = os.pathsep.join((str(directory), str(self.repo), self.env["PYTHONPATH"]))
        env = self.env | {"PYTHONPATH": pythonpath}
        catalog = subprocess.run(
            [sys.executable, "-B", __file__, str(directory), pattern],
            cwd=self.repo, env=env, capture_output=True, text=True, check=False,
            timeout=max(0, deadline - monotonic()),
        )
        if catalog.returncode:
            raise RuntimeError(f"Fixture discovery failed: {catalog.stderr}")
        return json.loads(catalog.stdout), env

    def compile_review_sources(self):
        """Share bytecode only inside this fixture, never parser results."""
        for name in ("pr-readiness.py", "migration_scope.py"):
            source = self.codex / "scripts" / name
            filename = os.path.basename(importlib.util.cache_from_source(str(source)))
            cache = source.parent / "__pycache__" / filename
            py_compile.compile(
                str(source), cfile=str(cache), doraise=True,
                invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH,
            )

    def parallel_accepted_tests(self, pattern, timeout, *, part=None):
        """Run both balanced groups under one deadline, including discovery."""
        deadline = monotonic() + timeout
        if pattern == "test_pr_readiness.py":
            self.compile_review_sources()
        cases, env = self.discover_accepted_cases(pattern, deadline)
        with ThreadPoolExecutor(max_workers=2) as workers:
            jobs = [
                workers.submit(self.run_accepted_cases, batch, env, deadline)
                for batch in fixture_batches(cases, part=part)
            ]
            return [job.result() for job in jobs]

    def run_accepted_cases(self, cases, env, deadline):
        # Never let one worker's temporary Git projects enter another's TMPDIR.
        scratch = tempfile.mkdtemp(prefix="batch-", dir=self.temp)
        env = env | {"TMPDIR": scratch}
        result = subprocess.run(
            [*fixture_python_no_bytecode(self.repo), "-m", "unittest", "-v", *cases],
            cwd=self.repo, env=env, capture_output=True, text=True, check=False,
            timeout=max(0, deadline - monotonic()),
        )
        return cases, result


def fixture_case_ids(suite):
    for case in suite:
        if isinstance(case, unittest.TestSuite):
            yield from fixture_case_ids(case)
        else:
            yield case.id()


if __name__ == "__main__":
    directory, pattern = sys.argv[1:]
    suite = unittest.defaultTestLoader.discover(directory, pattern=pattern)
    ids = list(fixture_case_ids(suite))
    for error in unittest.defaultTestLoader.errors:
        print(error, file=sys.stderr)
    if unittest.defaultTestLoader.errors or not ids or len(ids) != len(set(ids)):
        raise SystemExit("Fixture discovery failed or returned an invalid case catalogue")
    print(json.dumps(ids))
