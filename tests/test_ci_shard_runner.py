import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stderr
from pathlib import Path

from scripts import run_ci_tests


def write_cli_fixture(root: Path) -> None:
    (root / "scripts").mkdir()
    (root / "tests").mkdir()
    (root / ".circleci").mkdir()
    shutil.copy2(Path(run_ci_tests.__file__), root / "scripts/run_ci_tests.py")
    modules = {
        "test_hook_active_turn": ("test_native", "test_other"),
        "test_hook_handlers": ("test_raw_api_merge_accepts_only_the_receipt_target",),
        "test_installation_route": (
            "test_partial_cutover_rolls_back_without_resuming_activation",
            "test_policy_transition_preserves_selected_preferences_and_exact_rollback",
            "test_extra",
            "test_another",
        ),
    }
    for module, methods in modules.items():
        source = "import unittest\n\nclass Demo(unittest.TestCase):\n"
        source += "".join(
            f"    def {method}(self):\n        pass\n" for method in methods
        )
        (root / f"tests/{module}.py").write_text(source)
    write_cli_manifest(root, "0" * 64)


def write_cli_manifest(root: Path, digest: str) -> None:
    (root / ".circleci/test-durations.json").write_text(
        json.dumps({"catalog_sha256": digest, "milliseconds": {"fixture": 10}})
    )


def run_cli(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-m", "scripts.run_ci_tests", *args],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )


class ShardRunnerTests(unittest.TestCase):
    def test_balances_known_cases_and_retains_unknown_cases(self):
        cases = ["preflight", "slow", "medium", "untimed", "fast"]
        weights = {"preflight": 8, "slow": 9, "medium": 5, "fast": 1}
        groups = run_ci_tests.assignment(cases, 3, weights, ["preflight"])
        self.assertEqual(
            groups, [["preflight", "medium"], ["slow"], ["untimed", "fast"]]
        )
        run_ci_tests.verify_assignment(cases, groups)
        reserved = run_ci_tests.assignment(cases, 3, weights, ["preflight"], 12)
        self.assertEqual(reserved[0], ["preflight"])
        run_ci_tests.verify_assignment(cases, reserved)

    def test_related_long_cases_spread_without_stranding_short_cases(self):
        weights = {"pre": 27, "other": 33, "hooks.a": 26, "hooks.b": 24, "hooks.c": 1}
        catalog = list(weights)
        groups = run_ci_tests.assignment(catalog, 3, weights, ["pre"])
        self.assertEqual(groups, [["pre", "hooks.b"], ["other"], ["hooks.a", "hooks.c"]])
        run_ci_tests.verify_assignment(catalog, groups)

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

    def test_cli_succeeds_and_propagates_invalid_input_and_test_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_cli_fixture(root)
            plan = run_cli(root, "0", "2", "--plan")
            self.assertEqual(plan.returncode, 0, plan.stderr)
            data = json.loads(plan.stdout)
            self.assertEqual(list(map(len, data["assignments"])), [5, 2])
            self.assertEqual(
                data["assignments"][0][0], "test_hook_active_turn.Demo.test_native"
            )
            self.assert_cli_rejected(root, ("2", "2"), 2, "invalid shard index")
            self.assert_cli_rejected(root, ("0", "2"), 1, "locked catalog")
            write_cli_manifest(root, data["catalog_sha256"])
            good = run_cli(root, "0", "2")
            self.assertEqual(good.returncode, 0, good.stderr)
            self.assertIn("Ran 5 tests", good.stderr)
            fixture = root / "tests/test_hook_active_turn.py"
            fixture.write_text(
                fixture.read_text().replace(
                    "def test_native(self):\n        pass",
                    "def test_native(self):\n        self.fail('intentional fixture failure')",
                )
            )
            self.assert_cli_rejected(
                root,
                ("0", "2"),
                1,
                "intentional fixture failure",
                "CI completion missing",
            )

    def assert_cli_rejected(self, root, args, status, *messages):
        result = run_cli(root, *args)
        self.assertEqual(result.returncode, status, result.stderr)
        for message in messages:
            self.assertIn(message, result.stderr)
