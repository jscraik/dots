<!-- Keep answers on the same line. If allowed, explain why a field is n.a.
Keep provider text where required. Omit secrets, private code, local paths and raw receipts. -->

## Summary

- Problem and who it affects:
- Change and intended outcome:
- Issue or requirement and acceptance criteria:
- Out of scope:

## Impact and risk

<!-- Name affected callers. Explain how to recover, what can't be undone and what you haven't tested. -->
- Public API and schema:
- Provider:
- Runtime:
- Distribution:
- Compatibility:
- Risk and rollback:

## Evidence

<!-- Link proof for Before and After. Give full commit IDs. If you tested another commit, add Gap: and the reason after the environment. -->
- Repository and branch:
- Base SHA:
- Head SHA:
- Tested SHA and environment:
<!-- Choose independent, inseparable with reason, dependent_separable with parent PR,
unrelated or cross_repository with linked plan.
List all applicable evidence categories, separated by commas. Choose from trivial_docs,
backend, refactor, static_ui, responsive, interaction, animation, visual_reproduction,
interactive_feature, accessibility_interaction, performance, complex_architecture,
state_change, migration, stack_layer, stack_top, integrated_interaction. -->
- PR structure:
- Evidence categories:
<!-- Link current-head PR Artifacts, including parent-relative and cumulative reports where applicable.
For trivial docs give the exemption reason. Keep private receipts and raw footage local. -->
- PR artifacts:
- Steps to reproduce:
- Before:
- After:
<!-- Repeat for each check, including project validators. Give the command in backticks,
version, scope and result (pass, fail, blocked or not run). Explain blockers and skipped checks. -->
- Command:
- Regression tests and what they cover:
- Untested or blocked paths and why:
<!-- Use matched screenshots for static changes and Capture video for interaction or timing.
Describe the route, action, result, browser and viewport. Share only approved, sanitised media. -->
- Visual evidence:
<!-- Name the tool, its contribution and any human review. Otherwise say no AI was used. Omit prompts and logs. -->
- AI assistance:

## Reviewer focus

- Where to look and how to check:

## Readiness

<!-- Use the project's approved process. Refresh evidence after each push.
Link results for this commit. Keep local feedback and hosted reviews separate. -->
- Creation and update checks:
- PR description update method and result:
- Hosted checks and CircleCI:
- CodeRabbit:
- Codex:
- Independent review and approvals:
- Open threads, owners and next steps:
- Mergeability and remaining blockers:

<!-- Tick only what you've verified. This checklist doesn't authorise a merge. -->
- [ ] The branch is dedicated to this change and is not the default branch.
- [ ] Core, provider, runtime, and distribution claims are separated.
- [ ] Public contracts include schema and compatibility proof, or I explained why they are unaffected.
- [ ] Required validation passed without a waiver or suppression.
- [ ] Private package source, generated receipts, and credentials are absent.
- [ ] I followed the project's PR body update rules, including its receipt-bound helper where required.
- [ ] The branch will be removed after merge in line with project policy.
