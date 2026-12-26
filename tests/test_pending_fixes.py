"""Check reconciled public fixes through real disposable operator paths."""
import json
import re
import unittest
from unittest.mock import patch

from helper_fixture import HelperFixture, fixture_batches


class FixtureBatchTests(unittest.TestCase):
    def test_slow_cases_are_split_without_losing_or_reordering_cases(self):
        cases = ["slow", "new", "slower", "quick"]
        weights = {"slow": 1000, "slower": 1050, "quick": 10}
        with patch("helper_fixture.NESTED_MILLISECONDS", weights):
            self.assertEqual(fixture_batches(cases), [["slower", "quick"], ["slow", "new"]])
            parts = [fixture_batches(cases, part=i) for i in (0, 1)]
            self.assertEqual(parts, [[["slower"], ["quick"]], [["slow"], ["new"]]])
            self.assertCountEqual([case for groups in parts for group in groups for case in group], cases)
            with self.assertRaises(ValueError):
                fixture_batches(["new"], part=0)
            self.assertEqual(fixture_batches(["new"]), [["new"]])
            for invalid in ([], ["slow", "slow"]):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    fixture_batches(invalid)


class PendingFixTests(unittest.TestCase):
    def setUp(self):
        self.fixture = HelperFixture(self)
        self.addCleanup(self.fixture.assert_preserved, self)

    def test_original_hook_regressions_with_supported_denial_part_1(self):
        self.assert_fixture_suite('test_pending_hook_findings.py', timeout=90, part=0)

    def test_original_hook_regressions_with_supported_denial_part_2(self):
        self.assert_fixture_suite('test_pending_hook_findings.py', timeout=90, part=1)

    def test_unsupported_handler_ask_is_denied(self):
        handler = self.fixture.codex / 'hooks/pr-readiness-guard.sh'
        response = json.dumps({'hookSpecificOutput': {'permissionDecision': 'ask'}})
        handler.write_text("#!/bin/sh\nprintf '%s\\n' '" + response + "'\n")
        result = self.fixture.run('pre-tool-use-dispatch.sh',
            {'tool_input': {'command': 'gh pr create --base main'}})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        output = json.loads(result.stdout)['hookSpecificOutput']
        self.assertEqual(output['permissionDecision'], 'deny')
        self.assertIn('unsupported ask decision', output['permissionDecisionReason'])

    def test_direct_syntax_does_not_grant_execution_authority(self):
        candidate = self.fixture.home / 'unadmitted candidate'
        for relative, command in (
            ('scripts/validate-codestyle.sh', 'bash scripts/validate-codestyle.sh'),
            ('codex/scripts/verify-work.sh', 'bash codex/scripts/verify-work.sh --fast'),
            ('scripts/verify-work.sh', 'bash scripts/verify-work.sh --fast --all'),
        ):
            with self.subTest(command=command):
                path = candidate / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('#!/bin/sh\ntouch SHOULD_NOT_RUN\nexit 97\n')
                result = self.fixture.run('pre-tool-use-dispatch.sh',
                    {'cwd': str(candidate), 'tool_input': {'command': command}})
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                reason = json.loads(result.stdout)['hookSpecificOutput']['permissionDecisionReason']
                self.assertIn('not admitted', reason)
                self.assertIn('Direct syntax alone does not grant execution authority', reason)
                self.assertNotIn('Run the command directly so its policy handler', reason)
                self.assertFalse((candidate / 'SHOULD_NOT_RUN').exists())

    def test_reconciled_review_evidence_suites(self):
        # The maintained loader includes native Codex, structured CodeRabbit,
        # and maintainer acceptance. HelperDependencyTests owns review requests.
        cases = self.assert_fixture_suite('test_pr_readiness.py', timeout=180)
        self.assertFalse(any('test_pr_review_request.' in case for case in cases),
                         'The dedicated review-request wrapper already runs these cases')

    def test_two_stage_publications(self):
        self.assert_fixture_suite('test_pr_coderabbit_defaults.py', timeout=90)

    def assert_fixture_suite(self, pattern, timeout, *, part=None):
        completed = []
        failures = []
        for assigned, result in self.fixture.parallel_accepted_tests(pattern, timeout, part=part):
            cases = re.findall(r'^test_\w+ \(([^)]+)\)', result.stderr, re.MULTILINE)
            if result.returncode or "skipped=" in result.stderr or cases != assigned:
                failures.append(
                    f"Expected {len(assigned)} completed cases starting with {assigned[0]}; "
                    f"observed {len(cases)} case names, exit {result.returncode}.\n"
                    f"{result.stdout}{result.stderr}"
                )
            completed.extend(cases)
        self.assertFalse(failures, "\n".join(failures))
        self.assertTrue(completed, 'The maintained loader executed no named regressions')
        return completed
