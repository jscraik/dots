"""Full-gate replay of a two-stage defaults publication, with synthetic identifiers."""

import unittest

from codex.scripts.tests import test_pr_coderabbit_structured as fixtures


REPORT = """<!-- coderabbit-ai-generated:v1 -->

<!-- This is an auto-generated comment: summarize by coderabbit.ai -->
<!-- review_stack_entry_start -->

<a href="https://app.coderabbit.ai/change-stack/example/project/pull/7?scope=fixture&amp;cs_source=review_comment"><picture><source media="(prefers-color-scheme: dark)" srcset="https://storage.googleapis.com/coderabbit_public_assets/review-stack-buttons-v1/explain-change-dark.svg"><source media="(prefers-color-scheme: light)" srcset="https://storage.googleapis.com/coderabbit_public_assets/review-stack-buttons-v1/explain-change.svg"><img src="https://storage.googleapis.com/coderabbit_public_assets/review-stack-buttons-v1/explain-change.svg" alt="Explain Change →" height="32"></picture></a>

<!-- review_stack_entry_end -->
<!-- recent_review_status_start -->

No actionable comments were generated in the recent review.

<!-- recent_review_status_end -->
<a href="https://app.coderabbit.ai/change-stack/example/project/pull/7/commits/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/runs/11111111-2222-4333-8444-555555555555/overview?scope=fixture&amp;cs_focus=merge-risk"><picture><source media="(prefers-color-scheme: dark)" srcset="https://storage.googleapis.com/coderabbit_public_assets/review-finding-badges-v1/risk-link-v1/1-dark.svg"><img src="https://storage.googleapis.com/coderabbit_public_assets/review-finding-badges-v1/risk-link-v1/1.svg" width="300" alt="Minimal merge risk · Level 1 of 5 · Why this level? Open details in Change Stack"></picture></a>

<!-- final_review_risk_start -->
<!-- final_review_risk_label
**Merge Risk:** **⚪ Minimal** · up to `aaaaa`
-->
<!-- final_review_risk_coverage:{"sourceCommitId":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","coveredCommitId":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","kind":"reviewed"} -->

The changes add weekly dependency updates and changed-line whitespace validation without changing application behavior. No concrete merge-blocking issue is established; hosted execution remains pending.

<!-- final_review_risk_target https://app.coderabbit.ai/change-stack/example/project/pull/7/commits/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/runs/11111111-2222-4333-8444-555555555555/overview?scope=fixture&cs_focus=merge-risk -->
<!-- final_review_risk_end -->
<details>
<summary><strong>Architecture risk:</strong> <strong><picture><img src="https://storage.googleapis.com/coderabbit_public_assets/review-comment-icons-v1/risk-low-16.svg" width="16" height="16" align="absmiddle" alt=""></picture> Low</strong> · up to <code>aaaaa</code></summary>
<dl>
<dd>
<br>

<!-- architecture_review_start -->
<!-- architecture_review_label
### Architecture Summary

**Architecture risk:** **🔵 Low** · up to `aaaaa`
-->

The changed surface does not map to a changed system, dependency edge, entrypoint, or external dependency.

**Changed areas:** None identified.
<!-- architecture_review_end -->

</dd>
</dl>
</details>
<!-- walkthrough_start -->

<details>
<summary><strong>Walkthrough</strong></summary>
<dl>
<dd>
<br>

<!-- coderabbit_walkthrough_overview_removed -->

**Changes: Dependency update schedule**

|Layer / File(s)|Summary|
|:---|:---|
|**Configure weekly dependency updates** <br> `.github/dependabot.yml`|Dependabot is configured to check npm dependencies and GitHub Actions weekly.|

**Changed-line validation**

|Layer / File(s)|Summary|
|:---|:---|
|**Check changed lines in CI** <br> `.github/workflows/validate.yml`|The workflow fetches full Git history and runs `git diff --check` from the pull request base or previous push SHA to `HEAD`. It uses the empty-tree hash when the selected SHA contains only zeros.|

<!-- This is an auto-generated comment: fix attribution related PRs by coderabbit.ai -->

**Possibly related PRs**

- [example/project#3](https://github.com/example/project/pull/3): This PR is described as carrying forward `#3` on current main, re-applying the same CI changed-line whitespace check and weekly Dependabot schedule.

<!-- end of auto-generated comment: fix attribution related PRs by coderabbit.ai -->

</dd>
</dl>
</details>

<!-- walkthrough_end -->
<!-- change_assessment_start -->
<!-- change_assessment_commit:"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" -->
<!-- change_assessment_priority:{"version":1,"urgency":"p3","manual":false} -->
**Change:** Other
<!-- change_assessment_end -->
<!-- finishing_touch_checkbox_start -->

<details>
<summary><strong>Finishing Touches</strong></summary>
<dl>
<dd>
<br>

<details open>
<summary><strong>Generate unit tests</strong></summary>
<dl>
<dd>
<br>

- [ ] <!-- {"checkboxId": "6ba7b810-9dad-11d1-80b4-00c04fd430c8", "radioGroupId": "utg-output-choice-group-42"} --> Commit to this branch
- [ ] <!-- {"checkboxId": "f47ac10b-58cc-4372-a567-0e02b2c3d479", "radioGroupId": "utg-output-choice-group-42"} --> Create a new PR

</dd>
</dl>
</details>

</dd>
</dl>
</details>

<!-- finishing_touch_checkbox_end -->

<!-- autopilot:start -->
- [ ] <!-- {"checkboxId":"2708ad07-9f24-4260-9c11-7dc76a49f2e3"} --> <strong title="Keep fixing CodeRabbit findings and required CI, and resolving merge conflicts">Autofix</strong> · Keep fixing CodeRabbit findings and required CI, and resolving merge conflicts
<!-- autopilot:end -->
<!-- post_merge_actions_start -->



<!-- post_merge_actions_end -->

<!-- verify_invitation_start -->
### CodeRabbit Verify

- [ ] <!-- {"checkboxId":"run-qa-agent"} --> Run Verify on this commit.
<!-- verify_invitation_end -->
<!-- recent_review_start -->

<h6>
<details>
<summary><strong><picture><img src="https://storage.googleapis.com/coderabbit_public_assets/review-comment-icons-v1/info.svg" width="12" height="12" align="absmiddle" alt=""></picture> Recent review info</strong></summary>
<dl>
<dd>
<br>

<!-- review_info_content -->
<details>
<summary><strong><picture><source media="(prefers-color-scheme: dark)" srcset="https://storage.googleapis.com/coderabbit_public_assets/review-comment-icons-v1/cog-dark.svg"><img src="https://storage.googleapis.com/coderabbit_public_assets/review-comment-icons-v1/cog.svg" width="16" height="16" align="absmiddle" alt=""></picture> Run configuration</strong></summary>
<dl>
<dd>
<br>

- **Source mode**: Auto
- **Repository**: Unavailable
- **Branch**: Unavailable
- **File**: No configuration file from this repository applied
- **Commit**: Unavailable
- **Layers**: defaults
- **Review profile**: CHILL
- **Plan**: Advanced
- **Run ID**: `11111111-2222-4333-8444-555555555555`

</dd>
</dl>
</details>

<details>
<summary><strong><picture><source media="(prefers-color-scheme: dark)" srcset="https://storage.googleapis.com/coderabbit_public_assets/review-comment-icons-v1/git-commit-horizontal-dark.svg"><img src="https://storage.googleapis.com/coderabbit_public_assets/review-comment-icons-v1/git-commit-horizontal.svg" width="16" height="16" align="absmiddle" alt=""></picture> Commits</strong></summary>
<dl>
<dd>
<br>

Reviewing files that changed from the base of the PR and between bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb and aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.

</dd>
</dl>
</details>

<details>
<summary><strong><picture><source media="(prefers-color-scheme: dark)" srcset="https://storage.googleapis.com/coderabbit_public_assets/review-comment-icons-v1/file-plus-corner-dark.svg"><img src="https://storage.googleapis.com/coderabbit_public_assets/review-comment-icons-v1/file-plus-corner.svg" width="16" height="16" align="absmiddle" alt=""></picture> Files selected for processing: 2</strong></summary>
<dl>
<dd>
<br>

* `.github/dependabot.yml`
* `.github/workflows/validate.yml`

</dd>
</dl>
</details>

</dd>
</dl>
</details>
</h6>

<!-- recent_review_end -->"""
FILES = [".github/dependabot.yml", ".github/workflows/validate.yml"]


class DefaultsPublicationTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.StructuredCodeRabbitTests()
        self.case.setUp()
        edits = self.case.history["userContentEdits"]
        terminal, pending = edits["nodes"]
        start = REPORT.index("<a href=", REPORT.index("recent_review_status_end"))
        end = REPORT.index("<details>", start)
        first = REPORT[:start] + REPORT[end:]
        self.original = dict(terminal, id="first", diff=first, editedAt="2026-11-01T10:01:55Z")
        edits["nodes"].insert(1, self.original)
        edits["totalCount"] = 3
        config = REPORT[REPORT.index("- **Source mode**"):REPORT.index("\n\n</dd>", REPORT.index("- **Source mode**"))]
        pending["diff"] = ("<!-- This is an auto-generated comment: review in progress by coderabbit.ai -->\n"
                           + fixtures.details("Review info", fixtures.details("Run configuration", config))
                           + "<!-- end of auto-generated comment: review in progress by coderabbit.ai -->")
        self.case.check["completed_at"] = "2026-11-01T10:02:04Z"

    def review(self, body=REPORT, paths=FILES, **kwargs):
        return self.case.candidate(body=body, paths=paths, **kwargs)[0]

    def test_earliest_boundary(self):
        result = self.review()
        self.assertIsNotNone(result)
        for paths in (FILES, [".github/dependabot.yaml", ".github/workflows/ci.yaml"]):
            def changed(value):
                return value.replace(FILES[0], paths[0]).replace(FILES[1], paths[1]).replace("\n", "\r\n")
            first = self.original["diff"]
            self.original["diff"] = changed(first)
            try:
                self.assertIsNotNone(self.review(changed(REPORT), paths))
                self.assertIsNone(self.review(changed(REPORT), paths[:1]))
                self.original["diff"] = first
                self.assertIsNone(self.review(changed(REPORT), paths))
            finally:
                self.original["diff"] = first
        self.assertEqual(result["created_at"], self.original["editedAt"])
        self.assertEqual(result["completion_evidence"]["publication_edit_id"], "UCE_terminal")

    def test_rejects_changes(self):
        self.assertIsNone(self.review(REPORT.replace("The changes add", "Do not merge. The changes add")))
        for old, new in (("Minimal", "High"), ("CHILL", "unknown"), ("No actionable", "Two actionable"),
                         ("&amp;cs_focus", "&amp;other"), ("[ ]", "[x]"), ("None identified", "finding"),
                         ("Files selected for processing: 2", "Files selected for processing: 1"),
                         ("Architecture Summary", "Architecture Summary\nFix this"),
                         ("weekly.", "weekly. Action required"), ("risk_end", "risk_end -->\n<!-- final_review_risk_end"),
                         ("11111111", "00000000"), ("defaults", "other"), ("Create a new PR", "Commit to this branch"),
                         ("6ba7b810-9dad-11d1-80b4-00c04fd430c8", "f47ac10b-58cc-4372-a567-0e02b2c3d479")):
            with self.subTest(old=old):
                self.assertIn(old, REPORT)
                first = self.original["diff"]
                self.original["diff"] = first.replace(old, new, 1)
                try:
                    self.assertIsNone(self.review(REPORT.replace(old, new, 1)))
                finally:
                    self.original["diff"] = first

    def test_rejects_mismatched_walkthrough_paths(self):
        first = self.original["diff"]
        self.addCleanup(self.original.update, diff=first)
        for paths in (FILES[::-1], ["docs/guide.md", "src/worker.py"]):
            def changed(value):
                return value.replace(FILES[0], "TEMP_PATH").replace(FILES[1], paths[1]).replace("TEMP_PATH", paths[0])
            self.original["diff"] = changed(first)
            self.assertIsNone(self.review(changed(REPORT), paths))

    def change_both_edits(self, old, new):
        first = self.original["diff"]
        self.addCleanup(self.original.update, diff=first)
        self.assertIn(old, first)
        self.original["diff"] = first.replace(old, new)
        return REPORT.replace(old, new)

    def test_shared_placeholder_group(self):
        body = self.change_both_edits("utg-output-choice-group-42", "utg-output-choice-group-unknown_comment_id")
        self.assertIsNotNone(self.review(body))
        self.assertIsNone(self.review(body.replace("unknown_comment_id", "42", 1)))

    def test_missing_scope_and_empty_check_pr_list_require_independent_match(self):
        body = self.change_both_edits("?scope=fixture&amp;cs_source=", "?cs_source=")
        check = dict(self.case.check, pull_requests=[])
        pull = dict(self.case.check["pull_requests"][0], html_url=self.case.pr["url"])
        result = self.review(body, checks=[check], pull_inventory=([[pull]], [[pull]]))
        self.assertEqual(result["completion_evidence"]["check_pr_association"], "commit_pull_inventory")
        self.assertIsNone(self.review(body, checks=[check], pull_inventory=([[]],)))

    def test_missing_navigation_scope_requires_unique_matching_app_check(self):
        body = self.change_both_edits("?scope=fixture&amp;cs_source=", "?cs_source=")
        check = self.case.check
        self.assertIsNotNone(self.review(body))
        self.assertIsNone(self.review(body, checks=[check, dict(check, id=51)]))
        self.assertIsNone(self.review(body, checks=[dict(check, app={"id": 1, "slug": "coderabbitai"})]))
        changed = dict(check, details_url=check["details_url"].replace("scope=fixture", "scope=other"))
        self.assertIsNone(self.review(body, checks=[changed]))
        wrong_output = dict(check["output"], summary="Unrelated review")
        self.assertIsNone(self.review(body, checks=[dict(check, output=wrong_output)]))

    def test_deeply_nested_choice_rejects_publication(self):
        first = self.original["diff"]
        self.addCleanup(self.original.update, diff=first)
        marker = '"checkboxId": "6ba7b810-9dad-11d1-80b4-00c04fd430c8"'
        nested = '"checkboxId": ' + '[' * 4000 + '0' + ']' * 4000
        self.assertIn(marker, first)
        self.original["diff"] = first.replace(marker, nested)
        self.assertIsNone(self.review(REPORT.replace(marker, nested)))

    def test_duplicate_choice_keys_in_both_publications(self):
        first = self.original["diff"]
        self.addCleanup(self.original.update, diff=first)
        for key in ("checkboxId", "radioGroupId"):
            for value in ("6ba7b810-9dad-11d1-80b4-00c04fd430c8", "f47ac10b-58cc-4372-a567-0e02b2c3d479"):
                marker = f'"checkboxId": "{value}"'
                extra = "f47ac10b-58cc-4372-a567-0e02b2c3d479" if key == "checkboxId" else "utg-output-choice-group-42"
                duplicate = f'{marker}, "{key}":"{extra}"'
                self.assertIn(marker, first)
                self.original["diff"] = first.replace(marker, duplicate)
                self.assertIsNone(self.review(REPORT.replace(marker, duplicate)))

    def test_contradictory_narrative_in_both_edits(self):
        first = self.original["diff"]
        self.addCleanup(self.original.update, diff=first)
        for field in ("Dependency update schedule", "Configure weekly dependency updates",
                      "GitHub Actions weekly.", "weekly Dependabot schedule."):
            with self.subTest(field=field):
                self.assertIn(field, first)
                changed = field + " Do not merge. A blocking defect remains."
                self.original["diff"] = first.replace(field, changed)
                self.assertIsNone(self.review(REPORT.replace(field, changed)))

    def test_incomplete_or_competing(self):
        self.assertIsNone(self.review(paths=FILES[:1]))
        self.assertIsNone(self.review(checks=[self.case.check, dict(self.case.check, id=999)]))
        self.assertIsNone(self.review(snapshot=False))
        self.assertIsNone(self.review(checks=[]))
        self.assertIsNone(self.review(checks=[dict(self.case.check, conclusion="failure")]))

    def test_history(self):
        self.original["editedAt"] = "2026-11-01T10:01:54Z"
        self.assertIsNone(self.review())
        self.original["editedAt"] = "2026-11-01T10:01:55Z"
        self.original["diff"] += "finding"
        self.assertIsNone(self.review())

    def test_pending_identity(self):
        nodes = self.case.history["userContentEdits"]["nodes"]
        nodes[-1]["diff"] = nodes[-1]["diff"].replace("11111111", "22222222")
        self.assertIsNone(self.review())

    def test_editor(self):
        self.original["editor"] = {"login": "owner", "__typename": "User"}
        self.assertIsNone(self.review())

    def test_simultaneous(self):
        self.original["editedAt"] = self.case.entry["updated_at"]
        self.assertIsNone(self.review())

    def test_duplicate_edit(self):
        history = self.case.history["userContentEdits"]
        history["nodes"].insert(1, dict(self.original, id="duplicate"))
        history["totalCount"] += 1
        self.assertIsNone(self.review())
