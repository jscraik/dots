"""Exercise structured provider evidence through the readiness entrypoint."""

from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from codex.scripts.tests.test_pr_readiness import MODULE

ASSETS = "https://storage.googleapis.com/coderabbit_public_assets/"


def details(title: str, body: str) -> str:
    return f"<details><summary><strong>{title}</strong></summary><dl><dd><br>\n{body}\n</dd></dl></details>"


def section(name: str, body: str) -> str:
    return f"<!-- {name}_start -->\n{body}\n<!-- {name}_end -->"


class StructuredCodeRabbitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.head, self.base = "a" * 40, "b" * 40
        self.slug = "example/project"
        if self._testMethodName.startswith("test_dots_notifier_assertion"):
            self.head = "0246dcea7306d2fc88e064a6131edce786370353"
            self.slug = "jscraik/dots"
        if self._testMethodName in {
            "test_observed_grammar_note_and_placeholder_controls_keep_native_binding",
            "test_observed_grammar_and_controls_reject_changed_or_unknown_findings",
        }:
            self.head = "4d940dd7d9d74459cbea0da683814fe218330e21"
            self.slug = "jscraik/rSearch"
        number = 7
        if self._testMethodName == "test_exact_dots_rollup_note_is_scoped_to_the_reviewed_candidate":
            self.head, self.slug, number = "a8c0d2b3335c178592adb7584fe7fff0f3e8be72", "jscraik/dots", 51
        self.run_id = "11111111-2222-4333-8444-555555555555"
        self.pr = {"number": number, "url": f"https://github.com/{self.slug}/pull/{number}", "headRefOid": self.head,
                   "baseRefOid": self.base, "headRefName": "codex/test", "reviews": [], "author": {"login": "owner"}}
        self.review_url = f"https://app.coderabbit.ai/change-stack/{self.slug}/pull/{number}?scope=fixture"
        self.config = (f"- **Configuration used**: Repository: {self.slug}/.coderabbit.yaml\n"
                       "- **Review profile**: ASSERTIVE\n- **Plan**: Essentials\n"
                       f"- **Run ID**: `{self.run_id}`\n")
        info = details("⚙️ Run configuration", self.config) + details("📥 Commits",
            f"Reviewing files that changed from the base of the PR and between {self.base} and {self.head}.")
        info += details("📒 Files selected for processing: 1", "* `code.py`")
        recent = "No actionable comments were generated in the recent review.\n" + details("ℹ️ Recent review info", info)
        context = details("Additional context used", details("Remote MCP Linear", "Task context from the linked issue."))
        recent += section("review_details", details("📜 Recent review details", context))
        coverage = json.dumps({"sourceCommitId": self.head, "coveredCommitId": self.head, "kind": "reviewed"})
        risk = (f"<!-- final_review_risk_label\n**Merge Risk:** **⚪ Minimal** · up to `{self.head[:5]}`\n-->\n"
                f"<!-- final_review_risk_coverage:{coverage} -->\nA bounded configuration change.")
        table = ("| Check name | Status | Explanation |\n| --- | --- | --- |\n"
                 f"| Safety | ![Passed]({ASSETS}pre-merge-checks-passed.svg) | Contract preserved. |\n")
        passed = (f'Pre-merge checks: <sup><picture><img src="{ASSETS}pre-merge-checks-counter-passed-14-v2.svg" '
                  'width="14" height="14" align="middle" alt="Passed" title="Passed"></picture></sup> 1')
        self.body = ("<!-- coderabbit-ai-generated:v1 -->\n"
                     "<!-- This is an auto-generated comment: summarize by coderabbit.ai -->\n"
                     + section("review_stack_entry", f'<a href="{self.review_url}&amp;cs_source=review_comment">Explain Change →</a>')
                     + section("recent_review", recent)
                     + section("walkthrough", details("Summary", "The configuration now records complete evidence."))
                     + f'<details><summary><strong>Merge Risk:</strong> <strong>Minimal</strong> · up to <code>{self.head[:5]}</code></summary><dl><dd><br>\n'
                     + section("final_review_risk", risk) + "</dd></dl></details>"
                     + section("pre_merge_checks_walkthrough", details(passed, table + details("Full details: Safety", "**Explanation**\nContract preserved."))))
        self.entry = {"id": 42, "node_id": "IC_fixture", "user": {"id": 136622811, "login": "coderabbitai[bot]", "type": "Bot"},
                      "body": self.body, "created_at": "2026-11-01T10:00:00Z", "updated_at": "2026-11-01T10:02:00Z",
                      "html_url": f"{self.pr['url']}#issuecomment-42"}
        bot = {"login": "coderabbitai", "__typename": "Bot"}
        pending = ("<!-- This is an auto-generated comment: review in progress by coderabbit.ai -->\n"
                   + details("Review info", details("Run configuration", self.config + f"- **Commit**: [{self.head[:7]}](<https://github.com/{self.slug}/commit/{self.head}>)\n"))
                   + "<!-- end of auto-generated comment: review in progress by coderabbit.ai -->")
        edits = [{"id": "UCE_terminal", "createdAt": self.entry["updated_at"], "updatedAt": self.entry["updated_at"],
                  "editedAt": self.entry["updated_at"], "editor": bot, "deletedAt": None, "diff": self.body},
                 {"id": "UCE_start", "createdAt": "2026-11-01T10:02:00Z", "updatedAt": "2026-11-01T10:02:00Z",
                  "editedAt": self.entry["created_at"], "editor": bot, "deletedAt": None, "diff": pending}]
        self.history = {"id": self.entry["node_id"], "databaseId": 42, "url": self.entry["html_url"], "body": self.body,
                        "createdAt": self.entry["created_at"], "updatedAt": self.entry["updated_at"],
                        "lastEditedAt": self.entry["updated_at"], "includesCreatedEdit": True, "author": bot,
                        "userContentEdits": {"totalCount": 2, "pageInfo": {"hasNextPage": False}, "nodes": edits}}
        check_summary = ("Result: Success - Review completed\nRun ID: `aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee`\n"
                         f"CodeRabbit Review: [Open CodeRabbit Review]({self.review_url})\n\n| Step | Status | Time |\n| --- | --- | --- |\n"
                         + "".join(f"| {step} | Completed | 1s |\n" for step in (
                             "Prepare review scope", "Prepare repository workspace", "Run analysis checks", "Generate review feedback", "Publish review results"))
                         + "| Time taken | | 2m |")
        self.check = {"id": 50, "name": "CodeRabbit", "head_sha": self.head, "app": {"id": 347564, "slug": "coderabbitai"},
                      "status": "completed", "conclusion": "success", "started_at": "2026-11-01T10:00:02Z",
                      "completed_at": "2026-11-01T10:02:03Z", "details_url": self.review_url,
                      "pull_requests": [{"number": number, "url": f"https://api.github.com/repos/{self.slug}/pulls/{number}",
                                         "head": {"sha": self.head, "ref": "codex/test", "repo": {"url": f"https://api.github.com/repos/{self.slug}"}},
                                         "base": {"sha": self.base, "repo": {"url": f"https://api.github.com/repos/{self.slug}"}}}],
                      "output": {"title": "Finished", "summary": check_summary, "text": None, "annotations_count": 0}}

    def candidate(self, *, body=None, checks=None, history=None, snapshot=True, paths=None, pull_inventory=()):
        paths = ["code.py"] if paths is None else paths
        entry, hist = copy.deepcopy(self.entry), copy.deepcopy(self.history if history is None else history)
        if body is not None:
            entry["body"] = hist["body"] = hist["userContentEdits"]["nodes"][0]["diff"] = body
        selected = [self.check] if checks is None else checks
        pull_responses = iter(pull_inventory)

        def command(args, *_args, **_kwargs):
            if args[:2] == ["git", "merge-base"]:
                return subprocess.CompletedProcess(args, 0, self.base, "")
            if args[:3] == ["git", "diff", "--name-only"]:
                return subprocess.CompletedProcess(args, 0, "\0".join(paths) + "\0", "")
            if args[:3] == ["gh", "api", "graphql"]:
                return subprocess.CompletedProcess(args, 0, json.dumps({"data": {"node": hist}}), "")
            if args[:2] == ["gh", "api"] and "check-runs" in args[2]:
                return subprocess.CompletedProcess(args, 0, json.dumps([{"check_runs": selected}]), "")
            if args == ["gh", "api", f"repos/{self.slug}/commits/{self.head}/pulls?per_page=100",
                        "--hostname", "github.com", "--paginate", "--slurp"]:
                pages = next(pull_responses, None)
                return subprocess.CompletedProcess(args, int(pages is None), json.dumps(pages), "")
            raise AssertionError(f"Unexpected command: {args}")

        with (patch.object(MODULE, "repository_slug", return_value=(self.slug, None)),
              patch.object(MODULE, "changed_paths", return_value=paths),
              patch.object(MODULE, "run_command", side_effect=command),
              patch.object(MODULE, "_codex_completion_snapshot", return_value=(snapshot, None if snapshot else "changed"))):
            return MODULE.coderabbit_completion_review(Path.cwd(), self.pr, self.head, [], [entry])

    def test_compact_check_table_requires_a_pass_for_every_name(self):
        start = self.body.index("| Check name |")
        end = self.body.index("<details>", start)
        passed = f"![Passed]({ASSETS}pre-merge-checks-passed.svg)&nbsp;"
        table = f"| Check | Explanation |\n| :- | :- |\n| {passed}Safety | Contract preserved. |\n"
        body = self.body[:start] + table + self.body[end:]
        self.assertIsNotNone(self.candidate(body=body)[0])
        for changed in ("", passed.replace("Passed", "Failed"), passed.replace("passed.svg", "failed.svg")):
            self.assertIsNone(self.candidate(body=body.replace(passed, changed))[0])

    def low_risk_summary(self):
        assets = ASSETS + "review-finding-badges-v1/score-v1/"
        badge = (f'<picture><source media="(prefers-color-scheme: dark)" srcset="{assets}4-dark.svg">'
                 f'<img src="{assets}4.svg" width="300" alt="Review score 4/5 · Low merge risk"></picture>')
        before, rest = self.body.split("<details><summary><strong>Merge Risk:")
        region = rest.split("<br>\n", 1)[1].split("</dd>", 1)[0]
        after = rest.split("</dd></dl></details>", 1)[1]
        return badge, before + badge + "\n\n" + region.replace("⚪ Minimal", "🔵 Low") + after

    def linked_risk_report(self):
        badge, body = self.low_risk_summary()
        target = self.review_url.replace("?", f"/commits/{self.head}/runs/{self.run_id}/overview?") + "&cs_focus=merge-risk"
        link = target.replace("&", "&amp;")
        linked = f'<a href="{link}"><picture><source media="(prefers-color-scheme: dark)" srcset="{ASSETS}review-finding-badges-v1/risk-link-v1/1-dark.svg"><img src="{ASSETS}review-finding-badges-v1/risk-link-v1/1.svg" width="300" alt="Minimal merge risk · Level 1 of 5 · Why this level? Open details in Change Stack"></picture></a>'
        end = "<!-- final_review_risk_end -->"
        return body.replace(badge, linked).replace("🔵 Low", "⚪ Minimal").replace(
            end, f"<!-- final_review_risk_target {target} -->\n" + end)

    def test_linked_risk_requires_matching_run_scope_target_and_native_check(self):
        body = self.linked_risk_report()
        result, error = self.candidate(body=body)
        self.assertIsNone(error)
        self.assertEqual(result["completion_evidence"]["summary_body"], body)
        self.assertIsNone(self.candidate(body=body, checks=[])[0])
        for old, new in (("/runs/" + self.run_id, "/runs/" + "b" * 36),
                         ("/commits/" + self.head, "/commits/" + self.base),
                         ("scope=fixture&amp;cs_focus", "scope=foreign&amp;cs_focus"),
                         ("&cs_focus=merge-risk", "&cs_focus=other"), ("⚪ Minimal", "🔵 Low"),
                         ("risk-link-v1/1.svg", "risk-link-v1/2.svg")):
            self.assertIn(old, body)
            self.assertIsNone(self.candidate(body=body.replace(old, new))[0])
        self.check_conflicting_linked_risk_heading(body)

    def check_conflicting_linked_risk_heading(self, body):
        conflict = "<details><summary><strong>Merge Risk:</strong> <strong>Low</strong> · up to <code>bbbbb</code></summary></details>"
        badge = f'<a href="{self.review_url.split("?")[0]}/commits/'
        self.assertIn(badge, body)
        self.assertIsNone(self.candidate(body=body.replace(badge, conflict + badge))[0])

    def test_linked_risk_without_navigation_scope_requires_unique_matching_check(self):
        body = self.linked_risk_report().replace("?scope=fixture&amp;cs_source=review_comment", "?cs_source=review_comment")
        self.assertIn("?cs_source=review_comment", body)
        self.assertIsNotNone(self.candidate(body=body)[0])
        other = {**self.check, "id": self.check["id"] + 1, "details_url": self.review_url.replace("fixture", "foreign")}
        for checks in ([], [other], [self.check, other]):
            self.assertIsNone(self.candidate(body=body, checks=checks)[0])
        self.assertIsNone(self.candidate(body=body.replace("scope=fixture", "scope=foreign"))[0])

    def default_branch_history(self):
        url = f"https://github.com/{self.slug}"
        config = (f"- **Source mode**: Default branch\n- **Repository**: [{self.slug}](<{url}>)\n"
                  f"- **Branch**: [main](<{url}/tree/main>)\n"
                  f"- **File**: [.coderabbit.yaml](<{url}/blob/{self.base}/.coderabbit.yaml>)\n"
                  f"- **Commit**: [{self.base[:7]}](<{url}/commit/{self.base}>)\n"
                  "- **Layers**: Repository YAML (base), Repository UI (inherited), Organization UI (inherited); Enforced overrides: Organization\n")
        config += self.config.split("\n", 1)[1]
        span = f"Reviewing files that changed from the base of the PR and between {self.base} and {self.head}."
        history = copy.deepcopy(self.history)
        node = history["userContentEdits"]["nodes"][1]
        active = details("Run configuration", config) + details("Commits", span)
        node["diff"] = MODULE._coderabbit_summary_adapter().PENDING_START + details("Review info", active) + MODULE._coderabbit_summary_adapter().PENDING_END
        return self.linked_risk_report().replace(self.config, config), history

    def test_default_branch_configuration_requires_both_bound_revisions(self):
        self.pr["baseRefName"] = "main"
        body, history = self.default_branch_history()
        self.assertIsNotNone(self.candidate(body=body, history=history)[0])
        self.assertIsNone(self.candidate(body=body, history=self.history)[0])
        self.assertIsNone(self.candidate(body=self.linked_risk_report(), history=history)[0])
        for old in ("/blob/" + self.base, "/tree/main", "/commit/" + self.base, "and " + self.head + "."):
            self.assertIn(old, body)
            self.assertIsNone(self.candidate(body=body.replace(old, "wrong"), history=history)[0])
            changed = copy.deepcopy(history)
            node = changed["userContentEdits"]["nodes"][1]
            self.assertIn(old, node["diff"])
            node["diff"] = node["diff"].replace(old, "wrong")
            self.assertIsNone(self.candidate(body=body, history=changed)[0])

    def test_default_branch_warning_retains_range_validation(self):
        _, history = self.default_branch_history()
        pending = history["userContentEdits"]["nodes"][1]
        adapter = MODULE._coderabbit_summary_adapter()
        args = (adapter, [pending], {"run_id": self.run_id}, self.slug, self.head)
        self.assertEqual(MODULE._rabbit_status_gate._warning_pending(*args, self.base), pending)
        with self.assertRaises(ValueError):
            MODULE._rabbit_status_gate._warning_pending(*args, self.head)

    def test_default_branch_layout_and_target(self):
        body, history = self.default_branch_history()
        self.pr["baseRefName"] = "release"
        self.assertIsNone(self.candidate(body=body, history=history)[0])
        self.pr["baseRefName"] = "main"
        decorated = body.replace("Default branch\n- **Repository", "Default branch<br>- **Repository")
        self.assertNotEqual(body, decorated)
        self.assertIsNotNone(self.candidate(body=decorated, history=history)[0])
        self.assertIsNone(self.candidate(body=decorated.replace("/tree/main", "/tree/release"), history=history)[0])

    def test_score_caption_binds_the_short_head(self):
        badge, report = self.low_risk_summary()
        caption = f"<br><sub>Up to <code>{self.head[:7]}</code></sub>"
        body = report.replace(badge, badge + caption)
        self.assertIsNotNone(self.candidate(body=body)[0])
        for invalid in (caption.replace(self.head[:7], self.base[:7]), caption * 2, caption + " Finding"):
            self.assertIsNone(self.candidate(body=report.replace(badge, badge + invalid))[0])

    def test_score_text_in_check_explanations_is_not_another_badge(self):
        badge, report = self.low_risk_summary()
        report = report.replace("Contract preserved.", "Review score reflects the bounded change.")
        self.assertIsNotNone(self.candidate(body=report)[0])
        self.assertIsNone(self.candidate(body=badge + report)[0])

    def test_minimal_score_requires_matching_label_and_assets(self):
        badge, body = self.low_risk_summary()
        minimal = badge.replace("4-dark.svg", "5-dark.svg").replace("4.svg", "5.svg").replace("4/5 · Low", "5/5 · Minimal")
        report = body.replace(badge, minimal).replace("🔵 Low", "⚪ Minimal")
        self.assertIsNotNone(self.candidate(body=report)[0])
        for changed in (report.replace("⚪ Minimal", "🔵 Low"), report.replace("5.svg", "4.svg"), badge + report):
            self.assertIsNone(self.candidate(body=changed)[0])

    def test_low_risk_score_requires_matching_label_head_and_coverage(self):
        badge, body = self.low_risk_summary()
        result, error = self.candidate(body=body)
        self.assertIsNone(error)
        self.assertEqual(result["completion_evidence"]["summary_body"], body)
        for before, after in (("4/5", "3/5"), ("🔵 Low", "⚪ Minimal"), ("🔵 Low", "🔴 High"), (badge, badge * 2),
                              (f"up to `{self.head[:5]}`", "up to `fffff`"), ("No actionable", "Two actionable"),
                              (f'"coveredCommitId": "{self.head}"', f'"coveredCommitId": "{"b" * 40}"')):
            with self.subTest(before=before):
                self.assertIsNone(self.candidate(body=body.replace(before, after))[0])

    def test_structured_summary_qualifies_with_distinct_native_check_id_and_retained_text(self):
        result, error = self.candidate()
        self.assertIsNone(error)
        self.assertIsNotNone(result)
        self.assertEqual(result["created_at"], self.entry["updated_at"])
        self.assertEqual(result["completion_evidence"]["check_pr_association"], "check_run")
        self.assertEqual(result["completion_evidence"]["summary_body"], self.body)
        picture = f'<picture><img src="{ASSETS}review-stack-buttons-v1/explain-change.svg" alt="Explain Change →" height="32"></picture>'
        self.assertIsNotNone(self.candidate(body=self.body.replace('>Explain Change →</a>', '>' + picture + '</a>'))[0])

    def test_elapsed_row_without_help_requires_complete_native_steps(self):
        summary = self.check["output"]["summary"] + "\n| Recorded elapsed | | 2m 54s 581ms |"
        check = {**self.check, "output": {**self.check["output"], "summary": summary}}
        result, error = self.candidate(checks=[check])
        self.assertIsNone(error)
        self.assertIsNotNone(result)
        self.assertEqual(result["completion_evidence"]["check_run_id"], check["id"])
        for bad in (summary + "\nUnresolved finding", summary.replace("Completed |", "Failed |"),
                    summary.replace("2m 54s 581ms", "unknown"), summary + "\n| Recorded elapsed | | 2s |"):
            with self.subTest(bad=bad):
                changed = {**check, "output": {**check["output"], "summary": bad}}
                self.assertIsNone(self.candidate(checks=[changed])[0])

    def test_native_completed_check_can_include_exact_elapsed_telemetry(self):
        footer = (
            "\n| Recorded elapsed | | 6m 22s 275ms |\n\n"
            "Recorded elapsed is measured from the earliest recorded dispatch or receipt of this review request "
            "until this status was prepared. It includes earlier attempts and waits, but excludes time before "
            "that point and delivery of this update."
        )
        summary = self.check["output"]["summary"] + footer
        check = {**self.check, "output": {**self.check["output"], "summary": summary}}
        result, error = self.candidate(checks=[check])
        self.assertIsNone(error)
        self.assertEqual(result["completion_evidence"]["check_run_id"], check["id"])
        for changed in (
            summary.replace("| Recorded elapsed | |", "| Recorded elapsed | Skipped |"),
            summary.replace("Generate review feedback | Completed", "Generate review feedback | Failed"),
            summary + "\nThe review did not complete.",
            summary.replace("It includes earlier attempts", "It excludes earlier attempts"),
        ):
            with self.subTest(summary=changed):
                self.assertIsNone(self.candidate(
                    checks=[{**check, "output": {**check["output"], "summary": changed}}])[0])

    def test_passing_governance_explanation_may_quote_check_titles(self):
        titles = 'The change retires attempts titled "Review rate limited" or "Review paused".'
        body = self.body.replace("Safety", "Governance Parity").replace(
            "**Explanation**\nContract preserved.", "**Explanation**\n" + titles)
        result, error = self.candidate(body=body)
        self.assertIsNone(error)
        self.assertEqual(result["completion_evidence"]["summary_body"], body)
        self.assertIsNone(self.candidate(body=body, checks=[])[0])

        for unchanged_gate in (
            body.replace("Governance Parity", "Safety"),
            body.replace("Contract preserved.", titles),
            body.replace(titles, titles + " The current review paused."),
            body.replace(titles, titles + " Actionable comments posted: 1"),
            body.replace(titles, titles + " " + titles),
            body.replace("![Passed]", "![Failed]"),
        ):
            with self.subTest(body=unchanged_gate):
                self.assertIsNone(self.candidate(body=unchanged_gate)[0])

    def test_exact_dots_rollup_note_is_scoped_to_the_reviewed_candidate(self):
        adapter = MODULE._coderabbit_summary_adapter()
        note = (
            "`1561-1561`: **Functional Correctness**\n\n"
            "Not a supported finding. The raw rollup for the replay commit d30afe7 does not contain the neutral or "
            "skipped CodeRabbit CheckRun rows that the comment says keep a verified retry blocked. The only CodeRabbit "
            "row there is the successful run 144399323687. Every other row is also SUCCESS, so the raw observation for "
            "that commit does not block. The blocking mechanism in `checks_lane` exists in the source, but its trigger "
            "is not observed in the producer output. The comment's `gh pr view` shape (`app` omitted, CLI 2.83.2) was not "
            "inspected and does not change this result.\n\n<!-- cr-comment:v1:7dea57b28bff096062dd4761 -->"
        )
        path = "codex/scripts/pr-readiness.py"
        selected = f"* `{path}`"
        content = details(path + ": 1", note)
        context = details("Additional comments: 1", content)
        body = self.body.replace("code.py", path).replace(
            "\n</dd></dl></details>\n<!-- review_details_end -->",
            "\n" + context + "\n</dd></dl></details>\n<!-- review_details_end -->")
        result, error = self.candidate(body=body, paths=[path])
        self.assertIsNone(error)
        self.assertEqual(result["completion_evidence"]["summary_body"], body)
        self.assertIsNone(self.candidate(body=body, paths=[path], checks=[])[0])
        self.assertIsNone(adapter.structured_summary(
            body.replace("/pull/51", "/pull/52"), self.slug, 52, self.head))
        for report, paths, slug, revision in (
            (content, selected, "example/dots", self.head),
            (content, selected, self.slug, self.base),
            (content, "", self.slug, self.head),
            (content.replace("Functional Correctness", "Security"), selected, self.slug, self.head),
        ):
            self.assertFalse(adapter._known_provider_assertion(
                "Additional comments: 1", report, paths, slug=slug, head=revision, number=51))

    def test_empty_native_pr_list_uses_one_independently_bound_pull(self):
        check = {**self.check, "pull_requests": []}
        pull = {**self.check["pull_requests"][0], "html_url": self.pr["url"]}
        result, error = self.candidate(checks=[check], pull_inventory=([[pull]], [[pull]]))
        self.assertIsNone(error)
        self.assertEqual(result["completion_evidence"]["check_pr_association"], "commit_pull_inventory")
        self.assertEqual(result["created_at"], self.entry["updated_at"])

        candidate_kwargs = {"checks": [check], "pull_inventory": ([[pull]], [[pull]])}
        self.assertEqual(self.review_lane(candidate_kwargs=candidate_kwargs)["status"], "pass")
        self.assertNotEqual(self.review_lane(candidate_kwargs=candidate_kwargs, codex=False)["status"], "pass")
        self.assertNotEqual(self.review_lane(candidate_kwargs=candidate_kwargs, unresolved=1)["status"], "pass")
        finding = {"user": self.entry["user"], "body": "P1: unsafe input",
                   "commit_id": self.head, "created_at": self.entry["updated_at"]}
        self.assertNotEqual(self.review_lane(candidate_kwargs=candidate_kwargs, inline=[finding])["status"], "pass")

        result, error = self.candidate(checks=[check], pull_inventory=([[pull]], [[pull], [pull]]))
        self.assertIsNone(result)
        self.assertIn("inventory changed", error)

    def test_older_empty_pr_list_does_not_add_a_lookup_to_selected_native_check(self):
        older = {**self.check, "id": 51, "pull_requests": [],
                 "completed_at": "2026-11-01T09:59:00Z"}
        pull = {**self.check["pull_requests"][0], "html_url": self.pr["url"]}
        result, error = self.candidate(checks=[older, self.check], pull_inventory=([[pull]], [[]]))
        self.assertIsNone(error)
        self.assertEqual(result["completion_evidence"]["check_pr_association"], "check_run")

    def test_empty_native_pr_list_rejects_unavailable_or_unbound_inventory(self):
        check = {**self.check, "pull_requests": []}
        pull = {**self.check["pull_requests"][0], "html_url": self.pr["url"]}
        for pages in (None, [], [[]], {"entries": [pull]}, [[pull], [pull]],
                      [[{**pull, "number": 8}]], [[{**pull, "html_url": self.pr["url"] + "8"}]],
                      [[{**pull, "head": {**pull["head"], "sha": self.base}}]],
                      [[{**pull, "base": {**pull["base"], "sha": self.head}}]],
                      [[{**pull, "head": {**pull["head"], "repo": {"url": "https://api.github.com/repos/fork/project"}}}]]):
            with self.subTest(pages=pages):
                self.assertIsNone(self.candidate(checks=[check], pull_inventory=(pages, pages))[0])
        for invalid in (
            {**check, "pull_requests": None},
            {**check, "pull_requests": [{**pull, "number": 8}]},
            {**check, "conclusion": "failure"},
            {**check, "app": {**check["app"], "id": 123}},
            {**check, "output": {**check["output"], "annotations_count": 1}},
        ):
            with self.subTest(check=invalid):
                self.assertIsNone(self.candidate(checks=[invalid], pull_inventory=([[pull]], [[pull]]))[0])
        incremental = self.body.replace(f"between {self.base} and", f"between {'c' * 40} and")
        self.assertIsNone(self.candidate(body=incremental, checks=[check], pull_inventory=([[pull]], [[pull]]))[0])

    def test_top_level_status_is_placed_in_structured_metadata_for_full_caller(self):
        verdict = "No actionable comments were generated in the recent review."
        body = self.body.replace('<!-- recent_review_start -->\n' + verdict + '\n',
            '<!-- recent_review_start -->\n<h6>\n').replace(
                '<!-- recent_review_end -->', '</h6>\n<!-- recent_review_end -->')
        header = '<!-- This is an auto-generated comment: summarize by coderabbit.ai -->'
        body = body.replace(header, header + '\n' + section('recent_review_status', verdict), 1)
        result, error = self.candidate(body=body)
        self.assertIsNone(error)
        self.assertIsNotNone(result)
        self.assertEqual(result['completion_evidence']['summary_body'], body)
        for bad in (body.replace(verdict, verdict + ' Fix another concern.'),
                    body.replace(section('recent_review_status', verdict),
                                 section('recent_review_status', verdict) * 2),
                    body.replace(header, header + '\nUnknown finding', 1)):
            with self.subTest(bad=bad):
                self.assertIsNone(self.candidate(body=bad)[0])

    def test_compact_checks_refresh_preserves_previous_explanations(self):
        before, rest = self.body.split("<!-- recent_review_start -->")
        after = rest.split("<!-- recent_review_end -->")[1]
        passed = f"![Passed]({ASSETS}pre-merge-checks-passed.svg)&nbsp;"
        table = (f"| Check | Explanation |\n| :- | :- |\n| {passed}Safety | Contract preserved. |\n"
                 f"| {passed}Validation | Validation passed. |\n")
        body = (before + after).replace("</sup> 1", "</sup> 2")
        refreshed = body[:body.index("| Check name |")] + table + body[body.index("<details>", body.index("| Check name |")):]
        self.assert_refresh_history(refreshed)
        self.assert_refresh_history(refreshed.replace("\n", "\r\n", 1), self.body.replace("\n", "\r\n"))

    def test_additive_check_preserves_rich_review_time_and_findings(self):
        extra = f"| Validation | ![Passed]({ASSETS}pre-merge-checks-passed.svg) | Validation passed. |"
        body = self.body.replace("</sup> 1", "</sup> 2").replace("Contract preserved. |", "Contract preserved. |\n" + extra)
        history = self.refreshed_history(body)
        with patch.dict(self.entry, {"updated_at": history["updatedAt"]}):
            result, error = self.candidate(body=body, history=history)
            self.assertIsNone(error)
            original = history["userContentEdits"]["nodes"][1]
            self.assertEqual(result["completion_evidence"]["publication_edit_id"], original["id"])
            self.assertEqual(result["completion_evidence"]["completed_at"], original["editedAt"])
            for bad in ("Review incomplete", "Validation passed. P1: open finding"):
                changed = body.replace("Validation passed.", bad)
                self.assertIsNone(self.candidate(body=changed, history=self.refreshed_history(changed))[0])

    def test_checks_refresh_needs_the_original_authenticated_review(self):
        before, rest = self.body.split("<!-- recent_review_start -->")
        after = rest.split("<!-- recent_review_end -->")[1]
        extra = f"| Validation | ![Passed]({ASSETS}pre-merge-checks-passed.svg) | Validation passed. |"
        refreshed = (before + after).replace("</sup> 1", "</sup> 2").replace(
            "Contract preserved. |", "Contract preserved. |\n" + extra)
        self.assert_refresh_history(refreshed)

    def assert_refresh_history(self, refreshed, rich=None):
        history = copy.deepcopy(self.history)
        edits = history["userContentEdits"]
        original = edits["nodes"][0]
        if rich is not None:
            original["diff"] = rich
        stamp = "2026-11-01T10:04:00Z"
        latest = {**original, "id": "UCE_checks", "diff": refreshed,
                  **dict.fromkeys(("createdAt", "updatedAt", "editedAt"), stamp)}
        edits["nodes"].insert(0, latest)
        edits["totalCount"] += 1
        history.update(body=refreshed, updatedAt=stamp, lastEditedAt=stamp)
        with patch.dict(self.entry, {"updated_at": stamp}):
            self.assert_refresh_proof(refreshed, history, original)
            self.assert_refresh_rejections(refreshed, history)
            self.assert_refresh_timing(refreshed, history, original, stamp)

    def assert_refresh_proof(self, refreshed, history, original):
        result, error = self.candidate(body=refreshed, history=history)
        self.assertIsNone(error)
        self.assertIsNotNone(result)
        proof = result["completion_evidence"]
        self.assertEqual(proof["summary_body"], refreshed)
        self.assertEqual(proof["rich_summary_body"], original["diff"])
        self.assertEqual(proof["publication_edit_id"], original["id"])
        self.assertEqual(proof["completed_at"], original["editedAt"])

    def assert_refresh_rejections(self, refreshed, history):
        extra = next(line for line in refreshed.splitlines() if line.endswith("Validation passed. |"))
        for changed in (refreshed + "Finding", refreshed.replace("Safety", "Other"),
                        refreshed.replace("![Passed]", "![Failed]"), refreshed.replace("A bounded", "New"),
                        refreshed.replace("Validation passed.", "Review incomplete"),
                        refreshed.replace("Contract preserved. |", "A new concern remains. |"),
                        refreshed.replace("**Explanation**\nContract preserved.", "**Explanation**\nNew concern."),
                        refreshed.replace("Validation passed.", "A new concern remains."),
                        refreshed.replace(extra + "\n", "").replace("</sup> 2", "</sup> 1")):
            self.assertIsNone(self.candidate(body=changed, history=history)[0])

    def assert_refresh_timing(self, refreshed, history, original, stamp):
        edits = history["userContentEdits"]
        for field, value in (("diff", self.body.replace("No actionable", "Two actionable")),
                             ("editor", {"login": "owner", "__typename": "User"})):
            with patch.dict(original, {field: value}):
                self.assertIsNone(self.candidate(body=refreshed, history=history)[0])
        late = {**self.check, "completed_at": stamp}
        self.assertIsNone(self.candidate(body=refreshed, history=history, checks=[late])[0])
        middle = "2026-11-01T10:03:00Z"
        edits["nodes"].insert(1, {**original, "id": "UCE_intermediate",
                                  **dict.fromkeys(("createdAt", "updatedAt", "editedAt"), middle)})
        edits["totalCount"] += 1
        interim = {**self.check, "completed_at": middle}
        self.assertIsNone(self.candidate(body=refreshed, history=history, checks=[interim])[0])

    def test_separate_status_accepts_only_additive_pass_refresh(self):
        compact, rich = self.compact_reports(False)
        row = f"| Validation | ![Passed]({ASSETS}pre-merge-checks-passed.svg) | Validation passed. |"
        refreshed = compact.replace("</sup> 1", "</sup> 2").replace(
            "Contract preserved. |", "Contract preserved. |\n" + row)
        self.assert_refresh_history(refreshed, rich)

    def test_checks_refresh_after_unchanged_compact_publication(self):
        compact, rich = self.compact_reports(False)
        row = f"| Validation | ![Passed]({ASSETS}pre-merge-checks-passed.svg) | Validation passed. |"
        refreshed = compact.replace("</sup> 1", "</sup> 2").replace(
            "Contract preserved. |", "Contract preserved. |\n" + row)
        history = copy.deepcopy(self.history)
        edits = history["userContentEdits"]
        original = edits["nodes"][0]
        original["diff"] = rich
        publication = self.published_compact_report(original, compact)
        publication["diff"] = compact
        self.check_compact_refresh(history, edits, original, publication, refreshed)

    def check_compact_refresh(self, history, edits, original, publication, refreshed):
        fields = ("createdAt", "updatedAt", "editedAt")
        stamp = "2026-11-01T10:04:00Z"
        latest = {**original, "id": "UCE_checks", "diff": refreshed, **dict.fromkeys(fields, stamp)}
        edits["nodes"][:0] = [latest, publication]
        edits["totalCount"] += 2
        history.update(body=refreshed, updatedAt=stamp, lastEditedAt=stamp)
        with patch.dict(self.entry, {"updated_at": stamp}):
            self.assert_refresh_proof(refreshed, history, original)
            for change in ({"diff": refreshed}, dict.fromkeys(fields, "2026-11-01T10:02:06Z")):
                with patch.dict(publication, change):
                    self.assertIsNone(self.candidate(body=refreshed, history=history)[0])

    def warning_body(self):
        warning = "Failed checks: 1 inconclusive ![Inconclusive](" + ASSETS + "pre-merge-checks-inconclusive.svg)"
        quoted = self.body.replace("Contract preserved. |", warning + " |")
        row = "<strong><sup><picture><img src=\"https://storage.googleapis.com/coderabbit_public_assets/pre-merge-checks-counter-failed-14-v2.svg\" width=\"14\" height=\"14\" align=\"middle\" alt=\"Failed\" title=\"Failed\"></picture></sup> Failed checks: 1 inconclusive</strong>\n\n| Check | Details |\n| :- | :- |\n| ![Inconclusive](https://storage.googleapis.com/coderabbit_public_assets/pre-merge-checks-inconclusive.svg)&nbsp;Validation Evidence | Missing proof |"
        title = "<details>\n<summary><strong>Pre-merge checks: <sup><picture><img src=\"https://storage.googleapis.com/coderabbit_public_assets/pre-merge-checks-counter-passed-14-v2.svg\" width=\"14\" height=\"14\" align=\"middle\" alt=\"Passed\" title=\"Passed\"></picture></sup> 5 · <sup><picture><img src=\"https://storage.googleapis.com/coderabbit_public_assets/pre-merge-checks-counter-inconclusive-14-v2.svg\" width=\"14\" height=\"14\" align=\"middle\" alt=\"Inconclusive\" title=\"Inconclusive\"></picture></sup> 1</strong></summary>\n<dl>\n<dd>\n<br>\n\n"
        start = self.body.index("<!-- pre_merge_checks_walkthrough_start -->")
        body = self.body[:start] + section("pre_merge_checks_walkthrough", title + row + "\n</dd>\n</dl>\n</details>")
        adapter = MODULE._coderabbit_summary_adapter()
        self.assertFalse(MODULE._rabbit_status_gate._summary_warning(quoted, self.head, adapter))
        return body

    def warning_fixture(self, body, newline="\n"):
        entry = {**self.entry, "body": body}
        hist = copy.deepcopy(self.history)
        nodes = hist["userContentEdits"]["nodes"]
        hist["body"] = nodes[0]["diff"] = body
        nodes[1]["diff"] = nodes[1]["diff"].replace("\n", newline)
        source = ([self.check], hist)
        def start(first, last):
            with patch.object(MODULE, "_coderabbit_native_sources", side_effect=[first, last]):
                return MODULE._edited_warning_start(Path.cwd(), self.slug, self.head, entry, self.pr)
        return start, source

    def test_updated_warning_requires_independent_native_binding(self):
        body = self.warning_body()
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                start, source = self.warning_fixture(body.replace("\n", newline), newline)
                self.assertEqual(start(source, source).isoformat(), "2026-11-01T10:00:00+00:00")
                terminal = source[1]["userContentEdits"]["nodes"][0]
                with patch.dict(terminal, diff=body.replace("\n", "\r\n", 1)), self.assertRaises(ValueError):
                    start(source, source)
        self.assertIsNone(self.candidate(body=body)[0])
        for invalid in (self.body, body.replace(self.head, self.base)):
            start, source = self.warning_fixture(invalid)
            with self.assertRaises(ValueError):
                start(source, source)

    def test_changed_explanation_allows_reinspection_only(self):
        recent, _ = MODULE._coderabbit_summary_adapter()._block(self.body, "recent_review")
        compact = self.body.replace(recent, "").replace("Contract preserved.", "Recheck this change.")
        _, source = self.warning_fixture(compact)
        hist = source[1]
        edits = hist["userContentEdits"]
        latest = edits["nodes"][0]
        edits["nodes"].insert(1, {**latest, "id": "full", "diff": self.body})
        edits["totalCount"] += 1
        stamp = "2026-11-01T10:03:00Z"
        latest.update(editedAt=stamp, createdAt=stamp, updatedAt=stamp)
        hist["lastEditedAt"] = stamp
        entry = {**self.entry, "body": compact}

        def inspect():
            with patch.object(MODULE, "_coderabbit_native_sources", return_value=source):
                return MODULE._edited_warning_start(Path.cwd(), self.slug, self.head, entry, self.pr)

        for second in ("00", "01"):
            updated = "2026-11-01T10:03:" + second + "Z"
            hist["updatedAt"] = entry["updated_at"] = updated
            with patch.dict(self.entry, updated_at=updated):
                self.assertIsNone(self.candidate(body=compact, history=hist)[0])
            self.assertEqual(inspect().isoformat(), "2026-11-01T10:00:00+00:00")
            for bad in (compact.replace(self.head, self.base), compact.replace("fixture", "other"),
                        compact.replace("Recheck this change.", "Contract preserved.")):
                with (patch.dict(entry, body=bad), patch.dict(hist, body=bad),
                      patch.dict(latest, diff=bad), self.assertRaises(ValueError)):
                    inspect()
            with patch.dict(latest, editor={"login": "other", "__typename": "User"}), self.assertRaises(ValueError):
                inspect()
        hist["updatedAt"] = entry["updated_at"] = "2026-11-01T10:03:02Z"
        with self.assertRaises(ValueError):
            inspect()

    def test_changed_explanation_after_compact_publication(self):
        compact, rich = self.compact_reports(False)
        changed = compact.replace("Contract preserved.", "Recheck this change.")
        history = self.compact_history(compact, rich)
        edits = history["userContentEdits"]["nodes"]
        edits[0]["diff"] = history["body"] = changed
        entry = {**self.entry, "body": changed, "updated_at": history["updatedAt"]}

        def inspect(checks=None):
            with patch.object(MODULE, "_coderabbit_native_sources", return_value=(checks or [self.check], history)):
                return MODULE._edited_warning_start(Path.cwd(), self.slug, self.head, entry, self.pr)

        self.assertEqual(inspect().isoformat(), "2026-11-01T10:00:02+00:00")
        with patch.dict(self.entry, updated_at=entry["updated_at"]):
            self.assertIsNone(self.candidate(body=changed, history=history)[0])
        for node, replacement in (
            (edits[1], {"editor": {"login": "owner", "__typename": "User"}}),
            (edits[1], {"diff": compact.replace("fixture", "other")}),
            (edits[1], {"diff": rich.replace(self.head, self.base)}),
            (edits[2], {"diff": compact}),
            (edits[3], {"diff": ""}),
        ):
            with self.subTest(replacement=replacement), patch.dict(node, replacement), self.assertRaises(ValueError):
                inspect()
        compact_check = {**self.check, "completed_at": "2026-11-01T10:02:09Z"}
        self.assertEqual(inspect([compact_check]), inspect())
        with self.assertRaises(ValueError):
            inspect([self.check, compact_check])
        with self.assertRaises(ValueError):
            inspect([{**self.check, "completed_at": "2026-11-01T10:02:11Z"}])

        edits[0]["diff"] = history["body"] = entry["body"] = compact
        self.assertIsNone(inspect([compact_check]))

    def test_warning_preserves_navigation_scope(self):
        body = self.warning_body()
        unscoped = body.replace("?scope=fixture&amp;", "?")
        start, source = self.warning_fixture(unscoped)
        self.assertEqual(start(source, source).isoformat(), "2026-11-01T10:00:00+00:00")
        start, source = self.warning_fixture(body.replace("?scope=fixture", "?scope=other"))
        with self.assertRaises(ValueError):
            start(source, source)

    def test_warning_rejects_unbound_check(self):
        start, (_, hist) = self.warning_fixture(self.warning_body())
        for modified in ({"head_sha": self.base}, {"conclusion": "failure"}, {"pull_requests": []},
                         {"completed_at": "2026-11-01T10:03:00Z"}, {"app": {"id": 0}}):
            bad = ([{**self.check, **modified}], hist)
            with self.subTest(change=modified), self.assertRaises(ValueError):
                start(bad, bad)

    def test_warning_rechecks_both_inventories(self):
        start, source = self.warning_fixture(self.warning_body())
        _, hist = source
        for bad in (([self.check, self.check], hist), ([], hist), (None, None)):
            with self.assertRaises(ValueError):
                start(bad, bad)
            with self.assertRaises(ValueError):
                start(source, bad)
        changed = copy.deepcopy(hist)
        changed["userContentEdits"]["nodes"][0]["editor"]["login"] = "someone"
        with self.assertRaises(ValueError):
            start(([self.check], changed), source)

    def test_compact_intermediate_check_cannot_supply_review_time(self):
        compact, rich = self.compact_reports(False)
        history = self.compact_history(compact, rich)
        middle = history["userContentEdits"]["nodes"][1]
        extra = f"| Validation | ![Passed]({ASSETS}pre-merge-checks-passed.svg) | Validation passed. |"
        middle["diff"] = compact.replace("</sup> 1", "</sup> 2").replace(
            "Contract preserved. |", "Contract preserved. |\n" + extra)
        check = {**self.check, "completed_at": "2026-11-01T10:02:07Z"}
        with patch.dict(self.entry, updated_at=history["lastEditedAt"]):
            self.assertIsNone(self.candidate(body=compact, history=history, checks=[check])[0])

    def test_compact_rerun_requires_unchanged_authenticated_rich_revision(self):
        self.check_compact_rerun(False)

    def test_compact_rerun_preserves_navigation_after_review(self):
        self.check_compact_rerun(True)
        self.check_compact_rerun(True, mixed_endings=True)

    def compact_reports(self, navigation_after):
        verdict = "No actionable comments were generated in the recent review."
        recent, _ = self.body.split("<!-- recent_review_start -->", 1)[1].split("<!-- recent_review_end -->")
        metadata = recent.strip().removeprefix(verdict).strip()
        compact = self.body.replace("<!-- recent_review_start -->" + recent + "<!-- recent_review_end -->", "")
        header = "<!-- This is an auto-generated comment: summarize by coderabbit.ai -->"
        compact = compact.replace(header, header + "\n" + section("recent_review_status", verdict), 1)
        review = section("recent_review", "<h6>\n" + metadata + "\n</h6>")
        rich = compact + "\n" + review
        if navigation_after:
            start = "<!-- review_stack_entry_start -->"
            compact = compact.replace(start, "\n" + start)
            rich = compact.replace(start, review + "\n" + start)
        return compact, rich

    def published_compact_report(self, original, compact):
        published = {**original, "id": "UCE_compact", "diff": compact,
                     **dict.fromkeys(("createdAt", "updatedAt", "editedAt"), "2026-11-01T10:02:05Z")}
        notice = section("approval_notice", (
            "**Automatic approval withheld**\n\n"
            "1 CodeRabbit review thread is still open and must be resolved first:\n\n"
            f"- [Thread 1]({self.pr['url']}#discussion_r42)\n\n"
            "Resolve them on the pull request, or post `@coderabbitai approve` as a new top-level comment to resolve them and request approval.\n\n"
            f"Commit: `{self.head[:12]}`."
        ))
        published["diff"] = compact.replace("<!-- recent_review_status_start -->",
                                             notice + "\n<!-- recent_review_status_start -->", 1)
        return published

    def compact_history(self, compact, rich):
        history = copy.deepcopy(self.history)
        original, pending = history["userContentEdits"]["nodes"]
        original["diff"] = rich
        published = self.published_compact_report(original, compact)
        terminal_time = "2026-11-01T10:06:00Z"
        terminal = {**published, "id": "UCE_later", "diff": compact,
                    **dict.fromkeys(("createdAt", "updatedAt", "editedAt"), terminal_time)}
        history.update(body=compact, updatedAt=terminal_time, lastEditedAt=terminal_time)
        prior_time = "2026-11-01T10:00:01Z"
        prior = {**terminal, "id": "UCE_previous_run",
                 **dict.fromkeys(("createdAt", "updatedAt", "editedAt"), prior_time)}
        pending.update(dict.fromkeys(("createdAt", "updatedAt", "editedAt"), "2026-11-01T10:00:02Z"))
        history["userContentEdits"].update(nodes=[terminal, published, original, pending, prior], totalCount=5)
        return history

    def assert_changed_review_rejected(self, history, compact, rich, check):
        verdict = "No actionable comments were generated in the recent review."
        for field, amended in (
            ("editor", {"login": "owner", "__typename": "User"}),
            ("diff", rich.replace(verdict, verdict + " A finding remains.")),
            ("diff", rich.replace("* `code.py`", "* `other.py`")),
        ):
            alternate = copy.deepcopy(history)
            alternate["userContentEdits"]["nodes"][2][field] = amended
            with self.subTest(field=field, amended=amended):
                self.assertIsNone(self.candidate(body=compact, history=alternate, checks=[check])[0])

    def assert_changed_publication_rejected(self, history, compact, check):
        terminal_time = history["lastEditedAt"]
        self.assertIsNone(self.candidate(body=compact + "\nUnknown finding", history=history, checks=[check])[0])
        changed = compact.replace("Explain Change →", "Change required")
        self.assertIsNone(self.candidate(body=changed, history=history, checks=[check])[0])
        self.assertIsNone(self.candidate(body=compact, history=history,
            checks=[{**check, "conclusion": "neutral"}])[0])
        self.assertIsNone(self.candidate(body=compact, history=history,
            checks=[{**check, "completed_at": terminal_time}])[0])

    def check_compact_rerun(self, navigation_after, *, mixed_endings=False):
        compact, rich = self.compact_reports(navigation_after)
        if mixed_endings:
            compact, rich = compact.replace("\n", "\r\n", 1), rich.replace("\n", "\r\n")
        history = self.compact_history(compact, rich)
        _, published, original, _, _ = history["userContentEdits"]["nodes"]
        check = {**self.check, "completed_at": "2026-11-01T10:02:07Z"}
        with patch.dict(self.entry, {"updated_at": history["lastEditedAt"]}):
            result, error = self.candidate(body=compact, history=history, checks=[check])
            self.assertIsNone(error)
            self.assertIsNotNone(result)
            evidence = result["completion_evidence"]
            self.assertEqual(evidence["summary_body"], compact)
            self.assertEqual(evidence["rich_summary_body"], rich)
            self.assertEqual(evidence["publication_edit_id"], published["id"])
            self.assertEqual(evidence["completed_at"], original["editedAt"])
            self.assert_changed_review_rejected(history, compact, rich, check)
            self.assert_changed_publication_rejected(history, compact, check)

    def test_scopeless_navigation_joins_only_authenticated_check_scope(self):
        body = self.body.replace("?scope=fixture&amp;cs_source=review_comment", "?cs_source=review_comment")
        result, error = self.candidate(body=body)
        self.assertIsNone(error)
        self.assertIsNotNone(result)
        self.assertEqual(result["completion_evidence"]["review_url"], self.review_url)
        competing = copy.deepcopy(self.check)
        competing["id"] += 1
        competing["details_url"] = self.review_url.replace("fixture", "other")
        self.assertIsNone(self.candidate(body=body, checks=[self.check, competing])[0])
        for suffix in ("&amp;cs_source=review_comment", "#fragment", "&amp;unknown=value"):
            with self.subTest(suffix=suffix):
                self.assertIsNone(self.candidate(body=body.replace("?cs_source=review_comment", "?cs_source=review_comment" + suffix))[0])
        for url in (self.review_url + "&scope=other", self.review_url + "#fragment", self.review_url + "&unknown=value"):
            check = copy.deepcopy(self.check)
            check["details_url"] = url
            self.assertIsNone(self.candidate(body=body, checks=[check])[0])

    def quoted_governance_fixture(self):
        notice = details("CI failures not shown inline: 1", (
            "**GitHub Check: governance/review**: governance/review\n\nConclusion: `failure`\n\n"
            f"[View job details](https://api.github.com/repos/{self.slug}/check-runs/76/annotations)\n\n"
            "```text\nCodeRabbit review unavailable — rate limited.\n```"))
        marker = "<details><summary><strong>Additional context used"
        body = self.body.replace(marker, notice + marker)
        run = {"id": 76, "name": "governance/review", "status": "completed", "conclusion": "success",
               "head_sha": self.head, "app": {"id": 6231130, "slug": "jscraik-governance"}}
        return notice, body, run

    def test_quoted_review_limit_requires_the_same_successful_governance_run(self):
        notice, body, run = self.quoted_governance_fixture()
        result, _ = self.candidate(body=body, checks=[self.check, run])
        self.assertEqual(result["completion_evidence"]["summary_body"], body)
        for change in ({"id": 75}, {"conclusion": "failure"}, {"head_sha": self.base}, {"app": {}},
                       {"name": "other"}, {"status": "in_progress"}):
            self.assertIsNone(self.candidate(body=body, checks=[self.check, run | change])[0])
        self.assertIsNone(self.candidate(body=body)[0])
        self.assertIsNone(self.candidate(body=body, checks=[self.check, run, run])[0])
        for bad in (notice + notice, notice.replace(self.slug, "other/repo"), notice.replace("limited.", "limited. Finding")):
            self.assertIsNone(self.candidate(body=body.replace(notice, bad), checks=[self.check, run])[0])

    def test_only_unchecked_verify_setup_immediately_before_review_is_display_text(self):
        setup = section("verify_invitation", '### CodeRabbit Verify\n\n- [ ] <!-- {"checkboxId":"run-qa-agent"} --> Set up Verify and test this PR')
        marker = "<!-- recent_review_start -->"
        report = self.body.replace(marker, "\n" + setup + "\n" + marker)
        result, error = self.candidate(body=report)
        self.assertIsNone(error)
        self.assertEqual(result["completion_evidence"]["summary_body"], report)
        for bad in (setup.replace("[ ]", "[x]"), setup * 2, setup.replace("run-qa-agent", "other"),
                    setup.replace("this PR", "this PR. Fix the issue."), setup + "\nUnknown text"):
            self.assertIsNone(self.candidate(body=report.replace(setup, bad))[0])

    def test_verify_invitation_is_presentation_only(self):
        banner = section("verify_invitation", (
            "<!-- verify-organization-approval -->\n### CodeRabbit Verify\n\n"
            "An organization admin or billing admin needs to authorize Verify usage. "
            "[Open Verify settings](<https://app.coderabbit.ai/verify/settings?providerRepository=123"
            f"&orgId={self.run_id}&orgProvider=github>)"))
        marker = "<!-- recent_review_start -->"
        body = self.body.replace(marker, "\n" + banner + "\n" + marker)
        self.assertIsNotNone(self.candidate(body=body)[0])
        self.assertIsNone(self.candidate(body=self.body.replace("actionable", "action" + banner + "able"))[0])
        self.assertIsNone(self.candidate(body=self.body.replace("Task context", banner + "Task context"))[0])
        for bad in (banner + banner, banner.replace("github>", "github&extra=x>"),
                    banner.replace("Verify usage.", "Verify usage. Review incomplete."), banner.replace("app.", "other.")):
            self.assertIsNone(self.candidate(body=body.replace(banner, bad))[0])

    def request_history(self, control):
        hist = copy.deepcopy(self.history)
        edits = hist["userContentEdits"]
        pending = edits["nodes"][-1]
        hist["createdAt"] = "2026-11-01T09:58:00Z"
        human = {"login": "owner", "__typename": "User"}
        clicked = control.replace("[ ]", "[x]") + "\r\n"
        edits["nodes"].extend([dict(pending, id="click", editor=human, diff=clicked, editedAt="2026-11-01T09:59:00Z"),
                               dict(pending, id="initial", diff=control + "\r\n", editedAt=hist["createdAt"])])
        edits["totalCount"] = 4
        return hist

    def assert_click_line_endings(self, hist, control):
        click, initial = hist["userContentEdits"]["nodes"][2:]
        checked = control.replace("[ ]", "[x]")
        for before in ("\n", "\r\n"):
            for after in ("\n", "\r\n"):
                with patch.dict(initial, diff=control + before), patch.dict(click, diff=checked + after):
                    self.assertIsNotNone(self.candidate(history=hist)[0], (control, before, after))

    def assert_invalid_clicks_rejected(self, hist):
        pending, click = hist["userContentEdits"]["nodes"][1:3]
        clicked, human = click["diff"], click["editor"]
        for change in ({"diff": clicked + "Extra"}, {"diff": clicked.replace("[x]", "[ ]")},
                       {"editor": dict(human, login="other")}, {"editedAt": pending["editedAt"]}):
            with patch.dict(click, change):
                self.assertIsNone(self.candidate(history=hist)[0])
        with patch.dict(pending, editor=human):
            self.assertIsNone(self.candidate(history=hist)[0])

    def test_only_exact_pre_run_request_clicks_preserve_bot_history(self):
        request = '> - [ ] <!-- {"checkboxId":"aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"} --> Trigger a manual review'
        demand = request.replace('"}', '","headCommitId":"' + self.head + '"}').replace(
            "Trigger a manual review", "**Run on-demand review**")
        for control in (request, demand):
            hist = self.request_history(control)
            with patch.dict(self.entry, created_at=hist["createdAt"]):
                self.assert_click_line_endings(hist, control)
                self.assert_invalid_clicks_rejected(hist)

    def test_committed_receipt_digests_match_reviewed_evidence(self):
        """The source note and candidate identity are private. Pin their independently replayed hashes."""
        parser = MODULE._coderabbit_summary_adapter()._CONTENT
        self.assertEqual(parser._RECEIPT_SCOPE, "a4c2c55752e9e2f1787dd90a7d290d6386f671dab6a64cfc64fca9bf3b59f9a9")
        self.assertEqual(parser._RECEIPT_NOTE, "020f3f9fb196b27225537de65c764a2f3becc1eaf297d009dd36633b93538764")

    def receipt_matcher(self, parser, content):
        def matches(body=content, files="* `.coderabbit.yaml`", slug=self.slug, head=self.head, number=7):
            return parser._known_provider_assertion("Additional comments: 1", body, files,
                                                    slug=slug, head=head, number=number)
        return matches

    def test_receipt_note_binds_scope_selected_file_and_exact_text(self):
        parser = MODULE._coderabbit_summary_adapter()._CONTENT
        scope = hashlib.sha256(f"{self.slug}#7@{self.head}".encode()).hexdigest()
        note = "The instruction matches the current receipt policy."
        digest = hashlib.sha256(note.encode()).hexdigest()
        content = details(".coderabbit.yaml: 1", note)
        matches = self.receipt_matcher(parser, content)
        with patch.object(parser, "_RECEIPT_SCOPE", scope), patch.object(parser, "_RECEIPT_NOTE", digest):
            self.assertTrue(matches())
            self.assertFalse(matches(content.replace("matches", "contradicts")))
            self.assertFalse(matches(content + content))
            self.assertFalse(matches(files=""))
            self.assertFalse(matches(slug="other/project"))
            self.assertFalse(matches(head=self.base))
            self.assertFalse(matches(number=8))

    def test_exact_self_check_timeout_is_retained_context_not_completion(self):
        marker = "<summary><strong>Additional context used</strong></summary>"
        timeout = details("Context from checks skipped due to timeout: 1", "* GitHub Check: CodeRabbit")
        body = self.body.replace("<details>" + marker, timeout + "<details>" + marker)
        result, error = self.candidate(body=body)
        self.assertIsNone(error)
        self.assertIsNotNone(result)
        self.assertEqual(result["completion_evidence"]["summary_body"], body)
        check = copy.deepcopy(self.check)
        check["conclusion"] = "failure"
        self.assertIsNone(self.candidate(body=body, checks=[check])[0])
        for bad in (timeout + timeout, timeout.replace(": 1", ": 2"), timeout.replace("CodeRabbit", "CodeRabbit\nExtra prose")):
            with self.subTest(bad=bad):
                self.assertIsNone(self.candidate(body=body.replace(timeout, bad))[0])

    def test_missing_ci_context_does_not_erase_current_ci_or_native_review_failures(self):
        marker = "<details><summary><strong>Additional context used</strong></summary>"
        timeout = details("Context from checks skipped due to timeout: 2",
                          "* GitHub Check: CodeRabbit\n* GitHub Check: Full repository validation")
        body = self.body.replace(marker, timeout + marker)
        result, error = self.candidate(body=body)
        self.assertIsNone(error)
        self.assertIsNotNone(result)
        self.assertEqual(result["completion_evidence"]["summary_body"], body)
        for state, expected in (("FAILURE", "fail"), ("PENDING", "blocked")):
            with self.subTest(state=state):
                pr = {**self.pr, "statusCheckRollup": [{"name": "Full repository validation", "state": state}]}
                self.assertEqual(MODULE.observed_checks_lane(pr, self.head)["status"], expected)
        self.assertNotEqual(MODULE.checks_lane({**self.pr, "statusCheckRollup": []}, self.head)["status"], "pass")
        failed = copy.deepcopy(self.check)
        failed["conclusion"] = "failure"
        self.assertIsNone(self.candidate(body=body, checks=[failed])[0])
        self.assertIsNone(self.candidate(body=body, checks=[])[0])
        stale = copy.deepcopy(self.check)
        stale["head_sha"] = self.base
        self.assertIsNone(self.candidate(body=body, checks=[stale])[0])
        for bad in (timeout.replace(": 2", ": 1"), timeout.replace(": 2", ": 0"),
                    timeout.replace("Full repository validation", "CodeRabbit"),
                    timeout.replace("Full repository validation", "Full repository validation\nFinding: unsafe"),
                    timeout.replace("Full repository validation", "<b>Full repository validation</b>"),
                    timeout + details("Context from checks skipped due to timeout: 1", "* GitHub Check: CodeQL")):
            with self.subTest(bad=bad):
                self.assertIsNone(self.candidate(body=body.replace(timeout, bad))[0])

    def approval_policy(self):
        return section("approval_policy_info", details("Automatic approval policy",
            f"Commit: `{self.head[:12]}`.\n\n"
            "| Setting | Effective value | Source |\n| :--- | :--- | :--- |\n"
            "| Automatic approvals | Enabled | Global configuration |\n"
            "| Merge risk | Minimal | Global configuration |\n"
            "| Security risk | Not set | Global configuration |\n\n"
            "**Not set** means no limit was configured after inheritance. Use `@coderabbitai configuration` to inspect the resolved settings and their sources."))

    def refreshed_history(self, body):
        hist = copy.deepcopy(self.history)
        hist["body"] = body
        hist["updatedAt"] = hist["lastEditedAt"] = "2026-11-01T10:03:00Z"
        old = hist["userContentEdits"]["nodes"][0]
        hist["userContentEdits"]["nodes"].insert(0, {
            **old, "id": "UCE_refresh", "diff": body,
            "createdAt": hist["updatedAt"], "updatedAt": hist["updatedAt"],
            "editedAt": hist["updatedAt"]})
        hist["userContentEdits"]["totalCount"] = 3
        return hist

    def test_policy_metadata_refresh_retains_original_clearance_time(self):
        body = self.body.replace("<details><summary><strong>⚙️ Run configuration", self.approval_policy() + "\n<details><summary><strong>⚙️ Run configuration", 1)
        hist = self.refreshed_history(body)
        self.entry["updated_at"] = hist["updatedAt"]
        result, error = self.candidate(body=body, history=hist)
        self.assertIsNone(error)
        self.assertIsNotNone(result)
        self.assertEqual(result["created_at"], "2026-11-01T10:02:00Z")
        self.assertEqual(result["completion_evidence"]["summary_body"], body)

    def delayed_policy_refresh(self):
        marker = "<!-- review_info_content -->"
        original = self.body.replace("<details><summary><strong>⚙️ Run configuration",
            marker + "\n<details><summary><strong>⚙️ Run configuration", 1)
        self.history["body"] = self.history["userContentEdits"]["nodes"][0]["diff"] = original
        body = original.replace(marker + "\n", marker + "\n\n" + self.approval_policy() + "\n\n", 1)
        history = self.refreshed_history(body)
        timestamp = "2026-11-01T10:02:07Z"
        history["updatedAt"] = history["lastEditedAt"] = self.entry["updated_at"] = timestamp
        history["userContentEdits"]["nodes"][0].update(
            createdAt=timestamp, updatedAt=timestamp, editedAt=timestamp)
        check = {**self.check, "completed_at": "2026-11-01T10:02:09Z"}
        return body, history, check

    def test_delayed_publication_joins_metadata_refresh_without_moving_clearance(self):
        body, history, check = self.delayed_policy_refresh()
        result, error = self.candidate(body=body, history=history, checks=[check])
        self.assertIsNone(error)
        self.assertIsNotNone(result)
        self.assertEqual(result["created_at"], "2026-11-01T10:02:00Z")
        self.assertEqual(result["completion_evidence"]["terminal_edit_id"], "UCE_terminal")
        self.assertEqual(result["completion_evidence"]["latest_edit_id"], "UCE_refresh")
        self.assertEqual(result["completion_evidence"]["publication_edit_id"], "UCE_refresh")
        self.assertEqual(result["completion_evidence"]["publication_at"], "2026-11-01T10:02:07Z")
        self.assertEqual(result["completion_evidence"]["summary_body"], body)

    def test_publication_windows_preserve_ambiguity_and_the_five_second_bound(self):
        body, history, check = self.delayed_policy_refresh()
        late = {**check, "completed_at": "2026-11-01T10:02:13Z"}
        self.assertIsNone(self.candidate(body=body, history=history, checks=[late])[0])
        for competing in (self.check, {**self.check, "conclusion": "failure"},
                          {**self.check, "app": {"id": 99, "slug": "other"}}):
            with self.subTest(competing=competing):
                self.assertIsNone(self.candidate(body=body, history=history, checks=[check, competing])[0])
        # One record in two overlapping windows is still one record.
        self.assertIsNotNone(self.candidate(body=body, history=history, checks=[self.check])[0])

    def test_metadata_gap_handling_cannot_normalise_business_text_or_unknown_padding(self):
        body, history, check = self.delayed_policy_refresh()
        for changed in (body.replace("Contract preserved.", "Contract  preserved."),
                        body.replace("<!-- review_info_content -->\n\n", "<!-- review_info_content -->\n\nUnknown finding\n"),
                        body.replace(self.approval_policy() + "\n\n", self.approval_policy() + "\n\n\n")):
            with self.subTest(changed=changed):
                self.assertIsNone(self.candidate(body=changed, history=history, checks=[check])[0])

    def test_delayed_publication_cannot_clear_intervening_or_same_second_findings(self):
        body, history, check = self.delayed_policy_refresh()
        self.entry["body"] = body
        arguments = {"body": body, "history": history, "checks": [check]}
        self.assertEqual(self.review_lane(candidate_kwargs=arguments)["status"], "pass")
        for timestamp in ("2026-11-01T10:02:00Z", "2026-11-01T10:02:01Z", "2026-11-01T10:02:06Z"):
            finding = {"user": self.entry["user"], "body": "P1: unsafe input",
                       "commit_id": self.head, "created_at": timestamp}
            with self.subTest(timestamp=timestamp):
                self.assertNotEqual(self.review_lane(inline=[finding], candidate_kwargs=arguments)["status"], "pass")

    def test_policy_metadata_is_not_a_verdict_or_place_for_unknown_text(self):
        for policy in (self.approval_policy().replace(self.head[:12], self.base[:12]),
                       self.approval_policy() + self.approval_policy(),
                       self.approval_policy().replace("Automatic approvals | Enabled", "Automatic approvals | Disabled"),
                       self.approval_policy().replace("their sources.", "their sources. A hidden concern remains.")):
            body = self.body.replace("<details><summary><strong>⚙️ Run configuration", policy + "\n<details><summary><strong>⚙️ Run configuration", 1)
            with self.subTest(policy=policy):
                self.assertIsNone(self.candidate(body=body)[0])

    def test_repository_ui_pending_metadata_needs_native_head_bound_check(self):
        config = ("- **Source mode**: Auto\n- **Repository**: Unavailable\n- **Branch**: Unavailable\n"
                  "- **File**: No configuration file from this repository applied\n- **Commit**: Unavailable\n"
                  "- **Layers**: Repository UI (base), Organization UI (inherited); Enforced overrides: Organization\n"
                  f"- **Review profile**: ASSERTIVE\n- **Plan**: Essentials\n- **Run ID**: `{self.run_id}`\n")
        body = self.body.replace(self.config, config)
        hist = copy.deepcopy(self.history)
        nodes = hist["userContentEdits"]["nodes"]
        nodes[0]["diff"] = hist["body"] = body
        nodes[1]["diff"] = nodes[1]["diff"].replace(self.config + f"- **Commit**: [{self.head[:7]}](<https://github.com/{self.slug}/commit/{self.head}>)\n", config)
        result, error = self.candidate(body=body, history=hist)
        self.assertIsNone(error)
        self.assertIsNotNone(result)
        self.assertIsNone(self.candidate(body=body, history=hist, checks=[])[0])
        self.assertIsNone(self.candidate(body=body, history=hist, checks=[{**self.check, "head_sha": self.base}])[0])

    def test_refresh_cannot_erase_changed_business_content_or_unknown_concerns(self):
        for body in (self.body.replace("Task context", "Changed task context"),
                     self.body.replace("Contract preserved.", "Validation passed. P1: unresolved finding."),
                     self.body.replace('"kind": "reviewed"', '"kind": "skipped"'),
                     self.body.replace("Contract preserved.", "A new concern remains."),
                     self.body.replace("A bounded configuration change.", "Changed risk rationale."),
                     self.body + "\nUnclassified concern"):
            hist = self.refreshed_history(body)
            self.entry["updated_at"] = hist["updatedAt"]
            with self.subTest(body=body):
                self.assertIsNone(self.candidate(body=body, history=hist)[0])

    def paused_notice(self):
        return (
            "<!-- This is an auto-generated comment: review paused by coderabbit.ai -->\n\n"
            "> [!NOTE]\n> ## Reviews paused\n> \n"
            "> It looks like this branch is under active development. To avoid overwhelming you with review comments due to an influx of new commits, CodeRabbit has automatically paused this review. You can configure this behavior by changing the `reviews.auto_review.auto_pause_after_reviewed_commits` setting.\n> \n"
            f"> - Last reviewed commit: {self.head}\n> \n"
            "> Use the following commands to manage reviews:\n"
            "> - `@coderabbitai resume` to resume automatic reviews.\n"
            "> - `@coderabbitai review` to trigger a single review.\n> \n"
            "> Use the checkboxes below for quick actions:\n"
            "> - [ ] <!-- {\"checkboxId\":\"11111111-2222-4333-8444-555555555555\"} --> Resume reviews\n"
            "> - [ ] <!-- {\"checkboxId\":\"22222222-3333-4444-8555-666666666666\"} --> Trigger review\n\n"
            "<!-- end of auto-generated comment: review paused by coderabbit.ai -->"
        )

    def provider_assertion(self):
        return details("Additional comments: 1", details("tests/ci-policy.test.ts: 1",
            "`88-89`: **Data Integrity & Integration**\n\n"
            "**The GitHub Actions identity assertion is consistent with the inspected provider contract.**\n\n"
            "The test pins the active provider to `github-actions`. The contract agrees, and it declares a `dual-provider` migration in `shadow` mode. The inspected files do not list CircleCI or Semgrep Cloud as required-check providers, so the comment's claim that this validator rejects them is not supported by repository evidence.\n\n"
            "<!-- cr-comment:v1:eef8ff526e12f7473ad5e1df -->"))

    def completed_observed_layout(self):
        body = self.body.replace("<!-- recent_review_start -->", self.paused_notice() + "\n<!-- recent_review_start -->")
        body = body.replace("\n</dd></dl></details>\n<!-- review_details_end -->",
            "\n" + self.provider_assertion() + "\n</dd></dl></details>\n<!-- review_details_end -->")
        controls = details("Finishing Touches", details("Generate unit tests (beta)",
            '- [ ] <!-- {"checkboxId": "11111111-2222-4333-8444-555555555555", "radioGroupId": "utg-output-choice-group-123"} --> Commit to this branch')
            + '\n- [ ] <!-- {"checkboxId":"custom-finishing-touch:harness%20docs%20parity-create-pr"} --> harness docs parity')
        return body + section("finishing_touch_checkbox", controls)

    def test_completed_trigger_is_only_display_text_in_mixed_line_endings(self):
        label = "Review completed - (Check again to review again)"
        notice = self.paused_notice().replace("Trigger review", label).replace("\n", "\r\n")
        marker = "<!-- recent_review_start -->"
        setup = section("verify_invitation", '### CodeRabbit Verify\n\n- [ ] <!-- {"checkboxId":"run-qa-agent"} --> Set up Verify and test this PR')
        body = self.body.replace(marker, notice + "\n" + setup.replace("\n", "\r\n") + "\n" + marker)
        result, error = self.candidate(body=body)
        self.assertIsNone(error)
        self.assertEqual(result["completion_evidence"]["summary_body"], body)
        self.assertIsNone(self.candidate(body=body, checks=[])[0])
        for bad in (body.replace(label, label + " Finding"), body.replace("[ ]", "[x]"),
                    body.replace("No actionable comments", "Two actionable comments")):
            self.assertIsNone(self.candidate(body=bad)[0])

    def test_completed_run_can_retain_exact_scheduling_controls_and_positive_assertion(self):
        body = self.completed_observed_layout()
        # The informational assertion is only admissible when its file is part
        # of this authenticated review's complete selected-file inventory.
        body = body.replace("code.py", "tests/ci-policy.test.ts")
        paths = ["tests/ci-policy.test.ts"]
        result, error = self.candidate(body=body, paths=paths)
        self.assertIsNone(error)
        self.assertIsNotNone(result)
        self.assertEqual(result["completion_evidence"]["summary_body"], body)
        for checks in ([], [{**self.check, "head_sha": self.base}], [{**self.check, "conclusion": "failure"}]):
            with self.subTest(checks=checks):
                self.assertIsNone(self.candidate(body=body, checks=checks, paths=paths)[0])
        self.assertIsNone(self.candidate(body=body, snapshot=False, paths=paths)[0])
        self.assertIsNone(self.candidate(body=body, paths=["other.py"])[0])
        for check in ({**self.check, "app": {"id": 99, "slug": "coderabbitai"}},
                      {**self.check, "status": "in_progress"},
                      {**self.check, "pull_requests": []}):
            with self.subTest(check=check):
                self.assertIsNone(self.candidate(body=body, paths=paths, checks=[check])[0])
        history = copy.deepcopy(self.history)
        history["userContentEdits"]["nodes"][1]["diff"] = "Missing authenticated pending run"
        self.assertIsNone(self.candidate(body=body, history=history, paths=paths)[0])

    def test_observed_controls_and_assertion_reject_unknown_or_changed_content(self):
        body = self.completed_observed_layout().replace("code.py", "tests/ci-policy.test.ts")
        for changed in (
            body.replace("Last reviewed commit: " + self.head, "Last reviewed commit: " + self.base),
            body.replace("Trigger review", "Trigger review. A concern remains."),
            body.replace("> - [ ]", "> - [x]", 1),
            body.replace('22222222-3333-4444-8555-666666666666', '11111111-2222-4333-8444-555555555555'),
            body.replace(self.paused_notice(), self.paused_notice() + self.paused_notice()),
            body.replace("--> harness docs parity", "--> Run arbitrary command"),
            body.replace('- [ ] <!-- {"checkboxId":"custom-finishing-touch:', '- [x] <!-- {"checkboxId":"custom-finishing-touch:'),
            body.replace('custom-finishing-touch:harness%20docs%20parity-create-pr', 'custom-finishing-touch:other-create-pr'),
            body.replace("**The GitHub Actions identity assertion is consistent", "**The GitHub Actions identity assertion is inconsistent"),
            body.replace("repository evidence.", "repository evidence. Fix a security defect."),
            body.replace("Additional comments: 1", "Additional comments: 2"),
            body.replace("<!-- cr-comment:v1:eef8ff526e12f7473ad5e1df -->", "<!-- cr-comment:v1:unknown -->"),
            body.replace(self.provider_assertion(), self.provider_assertion() + self.provider_assertion()),
            body.replace("tests/ci-policy.test.ts: 1", "other.py: 1"),
            body.replace("<!-- recent_review_start -->", MODULE._coderabbit_summary_adapter().PENDING_START + "\n<!-- recent_review_start -->"),
        ):
            with self.subTest(changed=changed):
                self.assertIsNone(self.candidate(body=changed, paths=["tests/ci-policy.test.ts"])[0])

    def dots_notifier_assertions(self):
        return details("Additional comments: 3",
            details("tests/policy_fixture.py: 1", "`22-22`: LGTM!\n\n<!-- cr-comment:v1:" + "a" * 24 + " -->")
            + details("tests/test_governance_port.py: 1", "`34-34`: LGTM!\n\n<!-- cr-comment:v1:" + "b" * 24 + " -->")
            + details("tests/test_policy_projection.py: 1",
                "`70-72`: **Maintainability & Code Quality**\n\n"
                "**The notifier-cutover path does not run canonical validation first.**\n\n"
                "For the notifier-only cleanup, `main` calls `_validate_notifier_cutover_snapshot` before any backup or write. That function invokes the runtime validator (`--runtime-config-stdin`), not `--config-stdin`. The canonical validator is not called anywhere in the repair script. The exit-75 stub therefore reaches the notifier-cutover check first, so the assertions test that check directly.\n\n"
                "<!-- cr-comment:v1:" + "c" * 24 + " -->"))

    def dots_notifier_body(self):
        paths = ["tests/policy_fixture.py", "tests/test_governance_port.py", "tests/test_policy_projection.py"]
        body = self.body.replace("Files selected for processing: 1", "Files selected for processing: 3")
        body = body.replace("* `code.py`", "\n".join("* `" + path + "`" for path in paths))
        body = body.replace("\n</dd></dl></details>\n<!-- review_details_end -->",
            "\n" + self.dots_notifier_assertions() + "\n</dd></dl></details>\n<!-- review_details_end -->")
        return body, paths

    def test_dots_notifier_assertion_retains_authenticated_completion(self):
        body, paths = self.dots_notifier_body()
        result, error = self.candidate(body=body, paths=paths)
        self.assertIsNone(error)
        self.assertIsNotNone(result)
        self.assertEqual(result["completion_evidence"]["summary_body"], body)
        for checks in ([], [{**self.check, "head_sha": self.base}],
                       [{**self.check, "conclusion": "failure"}],
                       [{**self.check, "status": "in_progress"}],
                       [{**self.check, "app": {"id": 99, "slug": "coderabbitai"}}]):
            with self.subTest(checks=checks):
                self.assertIsNone(self.candidate(body=body, paths=paths, checks=checks)[0])
        self.assertIsNone(self.candidate(body=body, paths=paths, snapshot=False)[0])

    def test_dots_notifier_assertion_rejects_changed_or_unbound_explanation(self):
        body, paths = self.dots_notifier_body()
        for changed in (body.replace("Additional comments: 3", "Additional comments: 4"),
                        body.replace("before any backup or write", "after a backup or write"),
                        body.replace("so the assertions test that check directly.",
                                     "so the assertions test that check directly. Fix a security issue."),
                        body.replace("`22-22`: LGTM!", "`22-22`: A concern remains."),
                        body.replace("tests/test_policy_projection.py: 1", "other.py: 1"),
                        body.replace("<!-- cr-comment:v1:" + "c" * 24 + " -->", "<!-- unknown -->")):
            with self.subTest(changed=changed):
                self.assertIsNone(self.candidate(body=changed, paths=paths)[0])
        self.assertIsNone(self.candidate(body=body, paths=["other.py"])[0])
        adapter = MODULE._coderabbit_summary_adapter()
        title, content = adapter._wrapper(self.dots_notifier_assertions())
        selected = "\n".join("* `" + path + "`" for path in paths)
        for slug, head in (("other/project", self.head), (self.slug, self.base)):
            with self.subTest(slug=slug, head=head):
                self.assertFalse(adapter._known_provider_assertion(title, content, selected, slug=slug, head=head))

    def test_unclassified_additional_comments_stay_blocked(self):
        extra = details("Additional comments: 1", details("code.py: 1", "An unmarked concern may remain."))
        body = self.body.replace("\n</dd></dl></details>\n<!-- review_details_end -->",
            "\n" + extra + "\n</dd></dl></details>\n<!-- review_details_end -->")
        self.assertIsNone(self.candidate(body=body)[0])

    def observed_grammar_note(self):
        return details("LanguageTool", details("docs/robin-review.md",
            '[grammar] ~20-~20: It appears that a noun is missing after “The”.\n'
            'Context: ...ndependent reviews.  ## Free allowance  The '
            '`ROBIN_CLOUDFLARE_API_TOKEN` and `ROBIN...\n\n(THE_CC)'))

    def test_stable_unit_test_controls_preserve_native_binding(self):
        controls = self.observed_placeholder_controls().replace("Generate unit tests (beta)", "Generate unit tests")
        body = self.body + controls
        result, error = self.candidate(body=body)
        self.assertIsNone(error)
        self.assertIsNotNone(result)
        self.assertEqual(result["completion_evidence"]["summary_body"], body)
        empty = details("Finishing Touches", details("Generate unit tests", ""))
        for invalid in (controls.replace("[ ]", "[x]"), controls.replace("Generate unit tests", "Generate tests"),
                        section("finishing_touch_checkbox", empty), controls.replace("Create a new PR", "Finding")):
            with self.subTest(invalid=invalid):
                self.assertIsNone(self.candidate(body=self.body + invalid)[0])
        self.assertIsNone(self.candidate(body=body, checks=[])[0])

    def test_simplify_controls_require_unchecked_paired_choices_and_native_check(self):
        controls = self.observed_placeholder_controls().replace("Generate unit tests (beta)", "Simplify code")
        controls = controls.replace("utg-output-choice-group-unknown_comment_id", "simplify-output-choice-group-123")
        setup = controls.replace("group-123", "group-unknown_comment_id")
        self.assertIsNotNone(self.candidate(body=self.body + setup)[0])
        for bad in (setup.replace("[ ]", "[x]"), setup.replace("unknown_comment_id", "123", 1),
                    setup.replace("unknown_comment_id", "unknown_comment_id_extra")):
            self.assertIsNone(self.candidate(body=self.body + bad)[0])
        self.assertIsNotNone(self.candidate(body=self.body + controls)[0])
        self.assertIsNone(self.candidate(body=self.body + controls, checks=[])[0])
        for invalid in (controls.replace("[ ]", "[x]"), controls.replace("123\"", "456\"", 1),
                        controls.replace("123\"", r"12\u0034" + '"', 1),
                        controls.replace("f47ac10b-58cc-4372-a567-0e02b2c3d479", "6ba7b810-9dad-11d1-80b4-00c04fd430c8"),
                        controls.replace("Create a new PR", "Finding"), controls.replace("simplify-", "utg-")):
            self.assertIsNone(self.candidate(body=self.body + invalid)[0])

    def observed_placeholder_controls(self):
        return section("finishing_touch_checkbox", details("Finishing Touches",
            details("Generate unit tests (beta)", '\n'.join(
                '- [ ] <!-- {"checkboxId":"' + uid + '", "radioGroupId":"utg-output-choice-group-unknown_comment_id"} --> ' + label
                for uid, label in (
                    ("6ba7b810-9dad-11d1-80b4-00c04fd430c8", "Commit to this branch"),
                    ("f47ac10b-58cc-4372-a567-0e02b2c3d479", "Create a new PR"))))))

    def grammar_body(self):
        return self.body.replace("code.py", "docs/robin-review.md").replace(
            '\n</dd></dl></details>\n<!-- review_details_end -->',
            '\n' + self.observed_grammar_note() + '\n</dd></dl></details>\n<!-- review_details_end -->')

    def test_observed_grammar_note_and_placeholder_controls_keep_native_binding(self):
        for grammar, controls in ((True, False), (False, True), (True, True)):
            with self.subTest(grammar=grammar, controls=controls):
                body = self.grammar_body() if grammar else self.body.replace("code.py", "docs/robin-review.md")
                if controls:
                    body += self.observed_placeholder_controls()
                result, error = self.candidate(body=body, paths=["docs/robin-review.md"])
                self.assertIsNone(error)
                self.assertIsNotNone(result)
                self.assertEqual(result["completion_evidence"]["summary_body"], body)
                self.assertEqual(result["created_at"], self.entry["updated_at"])
                self.assertIsNone(self.candidate(body=body, paths=["other.md"])[0])
                self.assertIsNone(self.candidate(body=body, paths=["docs/robin-review.md"], checks=[])[0])
                self.assertIsNone(self.candidate(body=body, paths=["docs/robin-review.md"], snapshot=False)[0])

    def test_observed_grammar_and_controls_reject_changed_or_unknown_findings(self):
        body = self.grammar_body() + self.observed_placeholder_controls()
        adapter = MODULE._coderabbit_summary_adapter()
        _, context = adapter._block(body, "recent_review")
        _, review_details = adapter._block(context, "review_details")
        _, children = adapter._details(adapter._wrapper(review_details)[1])
        title, note = adapter._wrapper(children[-1])
        selected = "* `docs/robin-review.md`"
        self.assertTrue(adapter._known_provider_assertion(title, note, selected, slug=self.slug, head=self.head))
        # The same diagnostic and selected path on changed underlying source
        # must not reuse an earlier source-specific false-positive decision.
        for slug, head in (("another/project", self.head), (self.slug, self.base)):
            self.assertFalse(adapter._known_provider_assertion(title, note, selected, slug=slug, head=head))
        for changed in (
            body.replace('~20-~20', '~21-~21'),
            body.replace('a noun is missing', 'a security check is missing'),
            body.replace('(THE_CC)', '(OTHER_RULE)'),
            body.replace('`ROBIN...', '`OTHER...'),
            body.replace(self.observed_grammar_note(), self.observed_grammar_note() + self.observed_grammar_note()),
            body.replace('(THE_CC)', '(THE_CC)\nFix another finding.'),
            body.replace('LanguageTool', 'Another tool'),
            body.replace('unknown_comment_id', 'unknown_comment_id_extra'),
            body.replace('unknown_comment_id', '0'),
            body.replace('- [ ]', '- [x]', 1),
            body.replace('Commit to this branch', 'Run arbitrary code'),
            body.replace('6ba7b810-9dad-11d1-80b4-00c04fd430c8', 'not-a-uuid'),
        ):
            with self.subTest(changed=changed):
                self.assertIsNone(self.candidate(body=changed, paths=["docs/robin-review.md"])[0])

    def test_incomplete_and_findings_content_does_not_qualify(self):
        for body in (self.body + "\nUnknown review section", self.body.replace("No actionable comments", "Actionable comments posted: 1"),
                     self.body.replace("Task context", "<!-- cr-indicator-types:potential_issue --> Task context"),
                     self.body.replace("Recent review info", "Review in progress"),
                     self.body.replace("pre-merge-checks-passed.svg", "pre-merge-checks-failed.svg"),
                     self.body.replace("⚪ Minimal", "🔴 High"),
                     self.body.replace("Full details: Safety", "Full details: Unknown"),
                     self.body.replace("processing: 1", "processing: 2")):
            with self.subTest(body=body):
                self.assertIsNone(self.candidate(body=body)[0])

    def test_native_identity_completion_and_ambiguity_fail_closed(self):
        for key, value in (("head_sha", self.base), ("app", {"id": 99, "slug": "coderabbitai"}),
                           ("status", "in_progress"), ("conclusion", "failure"), ("pull_requests", []),
                           ("completed_at", "2026-11-01T10:04:00Z"), ("started_at", "2026-11-01T10:01:00Z")):
            with self.subTest(key=key):
                self.assertIsNone(self.candidate(checks=[{**self.check, key: value}])[0])
        self.assertIsNone(self.candidate(checks=[self.check, {**self.check, "id": 51}])[0])
        changed = copy.deepcopy(self.check)
        changed["output"]["annotations_count"] = 1
        self.assertIsNone(self.candidate(checks=[changed])[0])

    def test_unverifiable_or_edited_history_cannot_move_clearance(self):
        for change in ("deleted", "editor", "pending_run", "terminal_time", "truncated", "unknown_diff"):
            hist = copy.deepcopy(self.history)
            nodes = hist["userContentEdits"]["nodes"]
            if change == "deleted":
                nodes[1]["deletedAt"] = self.entry["updated_at"]
            elif change == "editor":
                nodes[0]["editor"] = {"login": "owner", "__typename": "User"}
            elif change == "pending_run":
                nodes[1]["diff"] = nodes[1]["diff"].replace(self.run_id, "other")
            elif change == "terminal_time":
                nodes[0]["editedAt"] = "2026-11-01T10:03:00Z"
            elif change == "truncated":
                hist["userContentEdits"]["pageInfo"]["hasNextPage"] = True
            else:
                nodes[0]["diff"] = "unrecognised edit representation"
            with self.subTest(change=change):
                self.assertIsNone(self.candidate(history=hist)[0])
        self.assertIsNone(self.candidate(snapshot=False)[0])


    def notification(self):
        body = ('<!-- coderabbit-ai-generated:v1 -->\n\n'
                '<!-- This is an auto-generated reply by CodeRabbit -->\n'
                '<!-- CodeRabbit review command invocation: v2:' + 'a' * 64 + ' -->\n'
                '<details>\n<summary>Action performed</summary>\n<dl>\n<dd>\n<br>\n\n'
                'Full review finished.\n\n</dd>\n</dl>\n</details>')
        return {**self.entry, "id": 43, "body": body,
                "created_at": "2026-11-01T10:02:06Z", "updated_at": "2026-11-01T10:02:06Z"}

    def review_lane(self, *, notice=None, codex=True, unresolved=0, decision="", inline=None, candidate_kwargs=None):
        completion, error = self.candidate(**(candidate_kwargs or {}))
        self.assertIsNone(error)
        entries = [self.entry, self.notification() if notice is None else notice]
        review = {"state": "COMMENTED", "commit_id": self.head,
                  "user": {"login": "chatgpt-codex-connector[bot]", "type": "Bot"},
                  "submitted_at": "2026-11-01T10:02:10Z", "body": f"No findings for {self.head}."}
        pr = {**self.pr, "reviews": [review] if codex else [], "reviewDecision": decision}
        with (patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": unresolved, "truncated": False}, None)),
              patch.object(MODULE, "review_comments", return_value=(inline or [], None)),
              patch.object(MODULE, "issue_comments", return_value=(entries, None)),
              patch.object(MODULE, "codex_completion_review", return_value=(None, None)),
              patch.object(MODULE, "coderabbit_completion_review", return_value=(completion, None)),
              patch.object(MODULE, "review_requirement", return_value={"required_bot_review_count": 2})):
            return MODULE.reviews_lane(Path.cwd(), pr, self.head)

    def test_finished_notification_is_neutral_and_never_clearance(self):
        self.assertEqual(self.review_lane()["status"], "pass")
        self.assertNotEqual(self.review_lane(codex=False)["status"], "pass")
        self.assertFalse(MODULE._bot_review_is_acceptable({**self.notification(), "state": "COMMENTED"}, self.head))
        for changes in ({"body": self.notification()["body"] + "\nP1: unsafe input"},
                        {"body": self.notification()["body"].replace("Full review finished.", "Review failed.")},
                        {"user": {**self.entry["user"], "type": "User"}},
                        {"user": {**self.entry["user"], "id": 1}},
                        {"author": {"login": "coderabbitai", "type": "User"}}):
            with self.subTest(changes=changes):
                self.assertNotEqual(self.review_lane(notice={**self.notification(), **changes})["status"], "pass")

    def test_structured_completion_keeps_threads_changes_requested_and_later_findings_blocking(self):
        self.assertNotEqual(self.review_lane(unresolved=1)["status"], "pass")
        self.assertNotEqual(self.review_lane(decision="CHANGES_REQUESTED")["status"], "pass")
        for timestamp in (self.entry["updated_at"], "2026-11-01T10:02:11Z"):
            finding = {"user": self.entry["user"], "body": "P1: unsafe input",
                       "commit_id": self.head, "created_at": timestamp}
            self.assertNotEqual(self.review_lane(inline=[finding])["status"], "pass")

    def test_isolated_gate_import_does_not_need_repository_python_path(self):
        with tempfile.TemporaryDirectory() as directory:
            entrypoint = Path(MODULE.__file__).resolve()
            isolated = Path(directory) / entrypoint.name
            isolated.write_bytes(entrypoint.read_bytes())
            (isolated.parent / 'migration_scope.py').write_bytes(entrypoint.with_name('migration_scope.py').read_bytes())
            # Exercise the same pinned siblings as the installed isolated entry point.
            for component in entrypoint.parent.glob("pr_gate_*.py"):
                (isolated.parent / component.name).write_bytes(component.read_bytes())
            for script in (entrypoint, isolated):
                result = subprocess.run([sys.executable, "-I", str(script), "--help"],
                                        cwd=directory, capture_output=True, text=True, timeout=10, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("phase-aware, evidence-first", " ".join(result.stdout.split()))

    def test_context_cannot_hide_provider_tool_failures(self):
        for text in ("<!-- This is an auto-generated comment: all tool run failures by coderabbit.ai -->\nError: failed\n<!-- end of auto-generated comment: all tool run failures by coderabbit.ai -->",
                     "Review incomplete", "<!-- cr-indicator-types:potential_issue -->"):
            with self.subTest(text=text):
                self.assertIsNone(self.candidate(body=self.body.replace("Task context from the linked issue.", text))[0])


if __name__ == "__main__":
    unittest.main()
