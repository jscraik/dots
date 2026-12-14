<!--
PR Shepherd • Skills SDK layout. Preserve the headings, fields and checklist.
Use n.a. with a concrete reason only when the project allows it.
Keep secrets, private source, raw receipts, transcripts and local paths out.
Preserve provider-generated descriptions when the repository requires it.
-->

## Summary

- Problem:
- Change:
- Intended outcome:
- Out of scope:
- Requirement and acceptance criteria:

## Impact and risk

- Public API impact:
- Schema impact:
- Provider impact:
- Runtime impact:
- Distribution impact:
- Compatibility impact:
<!-- Identify affected callers, recovery steps, irreversible effects and untested recovery. -->
- Risk and rollback:

## Evidence

<!-- Bind each claim to its source. After the tested SHA and environment, add
"Gap:" and a reason on the same line if the tested SHA differs from the head. -->
- Repository and branch:
- Base SHA:
- Head SHA:
- Tested SHA and environment:
- Before:
- After:
- Operator path:
- Evidence:
- Untested paths and limitations:
- Regression coverage:
<!-- Repeat for each actual command. Include tool version, scope and pass, fail,
blocked or not run with a reason. Separate structural checks from observed behaviour. -->
- Command:
- Project validators and formal checks:
- Untested or blocked paths:
<!-- For UI changes, include route, steps, expected state, browser, viewport and
reviewer-accessible captures from this head. Recheck after visual fixes. -->
- Visual evidence:
<!-- Name the tool and its contribution, or state that no AI was used.
Distinguish human review from automated checks. Omit prompts and session logs. -->
- AI assistance:

## Reviewer focus

<!-- Identify the decision or boundary to examine and how to reproduce it. -->
- Reviewer focus:

## Readiness

<!-- Use the project's create/update gates and approved body-edit route.
Refresh every affected result when the head changes. Keep pending, failed,
skipped, stale and unknown results explicit. Link evidence for this head. -->
- Create readiness:
- Update readiness:
- Guarded body refresh:
- Hosted checks and CircleCI:
- CodeRabbit:
- Codex:
<!-- Separate hosted reviews from CLI or local feedback and human approval. -->
- Independent review and approvals:
<!-- Link each open thread, owner and evidence needed to close it. Keep
unverified findings open. Record thread coverage even when none were found. -->
- Unresolved findings:
- Mergeability and remaining blockers:

<!-- Check only verified statements. This checklist does not authorise a merge. -->
- [ ] The branch is dedicated to this change and is not the default branch.
- [ ] Core, provider, runtime, and distribution claims are separated.
- [ ] Public contracts include schema and compatibility proof, or I explained why they are unaffected.
- [ ] Required validation passed without a waiver or suppression.
- [ ] Private package source, generated receipts, and credentials are absent.
- [ ] I followed the project's PR body update rules, including its receipt-bound helper where required.
- [ ] The branch will be removed after merge in line with project policy.
