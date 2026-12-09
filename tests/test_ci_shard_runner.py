import io
import unittest
from collections import Counter
from contextlib import redirect_stderr

from scripts import run_ci_tests


class ShardRunnerTests(unittest.TestCase):
    def test_balances_known_cases_and_retains_unknown_cases(self):
        cases = ["preflight", "slow", "medium", "untimed", "fast"]
        weights = {"preflight": 8, "slow": 9, "medium": 5, "fast": 1}
        groups = run_ci_tests.assignment(cases, 3, weights, ["preflight"])
        self.assertEqual(
            groups, [["preflight", "medium"], ["slow"], ["untimed", "fast"]]
        )
        run_ci_tests.verify_assignment(cases, groups)

    def test_duplicate_plan_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "exactly once"):
            run_ci_tests.verify_assignment(["first", "second"], [["first"], ["first"]])

    def test_divergent_worker_catalog_is_rejected(self):
        expected = run_ci_tests.catalog_digest(["first", "second"])
        for catalog in (["first"], ["second", "first"], ["first", "third"]):
            with (
                self.subTest(catalog=catalog),
                self.assertRaisesRegex(ValueError, "locked catalog"),
            ):
                run_ci_tests.verify_catalog(catalog, expected)

    def test_missing_duplicate_or_foreign_completion_is_visible(self):
        for completed in (
            Counter({"first": 1}),
            Counter({"first": 2, "second": 1}),
            Counter({"first": 1, "second": 1, "foreign": 1}),
        ):
            with self.subTest(completed=completed), redirect_stderr(io.StringIO()):
                self.assertFalse(
                    run_ci_tests.verify_completion(["first", "second"], completed)
                )

    def test_fail_fast_returns_failure_and_reports_unfinished_cases(self):
        def fail():
            raise AssertionError("planned failure")

        first = unittest.FunctionTestCase(fail)
        second = unittest.FunctionTestCase(lambda: None)
        selected = {first.id(): first, second.id(): second}
        with redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(run_ci_tests.run_selected(list(selected), selected), 1)
        self.assertIn("planned failure", errors.getvalue())
        self.assertIn(f"CI completion missing (1): {second.id()}", errors.getvalue())
