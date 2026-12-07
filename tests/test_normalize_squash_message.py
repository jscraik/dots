"""Exercise the squash message command through standard input and output."""

import subprocess
import sys
import unittest
from pathlib import Path

COMMAND = Path(__file__).resolve().parents[1] / "scripts/normalize-squash-message.py"
TRAILER = "Co-authored-by: Codex <noreply@openai.com>"


def run_command(message: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(COMMAND), *args],
        input=message, text=True, capture_output=True, check=False, timeout=10,
    )


class NormalizeSquashMessageTests(unittest.TestCase):
    def test_git_hub_multi_commit_body(self) -> None:
        paragraphs = ["First commit.\n\n", "Second commit.\n\n", "Third commit.\n\n", "---------\n\n"]
        original = "\n\n".join(paragraph + TRAILER for paragraph in paragraphs) + "\n"
        self.assertEqual(run_command(original, "--check").returncode, 1)

        result = run_command(original)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines().count(TRAILER), 1)
        self.assertTrue(result.stdout.endswith(TRAILER + "\n"))
        for paragraph in paragraphs:
            self.assertIn(paragraph, result.stdout)
        self.assertEqual(run_command(result.stdout, "--check").returncode, 0)

    def test_keeps_other_trailers_in_order_and_groups_the_footer(self) -> None:
        message = (
            "Fix guide.\n\n"
            "Co-authored-by: Reviewer <reviewer@example.invalid>\n"
            "co-AUTHORED-by : codex <NOREPLY@OPENAI.COM>\n"
            "Signed-off-by: Author <author@example.invalid>\n"
            "BREAKING CHANGE: First line\n"
            "  continued explanation\n"
        )
        expected = "\n".join(
            line for line in message.splitlines() if not line.startswith("co-AUTHORED-by")
        ) + "\n" + TRAILER + "\n"
        self.assertEqual(run_command(message).stdout, expected)
        self.assertEqual(run_command(expected).stdout, expected)
        self.assertEqual(run_command(expected, "--check").returncode, 0)

    def test_keeps_git_recognized_mixed_trailer_paragraph(self) -> None:
        signoff = "Signed-off-by: Author <author@example.invalid>"
        message = f"Fix guide.\n\n{signoff}\nRelated to the rollout\n"
        result = run_command(message)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, message + TRAILER + "\n")
        parsed = subprocess.run(
            ["git", "interpret-trailers", "--parse", "--no-divider"],
            input=result.stdout, text=True, capture_output=True, check=True, timeout=5,
        )
        self.assertEqual(parsed.stdout.splitlines(), [signoff, TRAILER])
        self.assertEqual(run_command(result.stdout, "--check").returncode, 0)

    def test_preserves_a_body_containing_only_trailers(self) -> None:
        coauthor = "Co-authored-by: Reviewer <reviewer@example.invalid>"
        expected = coauthor + "\n" + TRAILER + "\n"
        result = run_command(coauthor + "\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, expected)
        self.assertEqual(run_command(expected, "--check").returncode, 0)

    def test_supplies_missing_trailer_and_checks_final_placement(self) -> None:
        self.assertEqual(run_command("").stdout, TRAILER + "\n")
        self.assertEqual(run_command("Summary\n").stdout, "Summary\n\n" + TRAILER + "\n")
        for invalid in ("Summary\n", TRAILER + "\n\nSummary\n", TRAILER.lower() + "\n"):
            with self.subTest(invalid=invalid):
                result = run_command(invalid, "--check")
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
