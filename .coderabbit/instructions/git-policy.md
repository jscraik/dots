---
id: dots-git-policy
name: Dots Git and review policy
---

Use the target branch's [Git and release governance](../../codex/instructions/agents/16-git-and-release.md)
and [local validation contract](../../docs/validation.md#local-checks) when
reviewing a Dots PR. Review a proposed policy change against the existing
requirements. Apply the separate provider-description instructions for
confirmed Dependabot and Codex Security PRs.

- Prioritise material correctness, security, data integrity and operational
  regressions. Trace the changed behaviour through its callers and existing
  safeguards. Report the affected location, triggering condition, consequence
  and smallest practical correction. Identify the missing evidence for any
  unresolved concern without presenting it as a confirmed defect.
- Flag changes that bypass signing or hooks, weaken receipt requirements,
  or let a hosted mutation proceed without the required authority and target
  checks. For guarded merges, check the expected head and the repository's
  current squash-message and attribution requirements.
- Flag readiness claims based on stale, partial or unauthenticated evidence.
  Check that required CI, eligible independent reviews and thread disposition
  apply to the current PR head. Keep source-review evidence separate from
  human approval and use the repository's risk-based review requirements.
- For a full review, inspect the complete PR diff against its base. Preserve
  unresolved findings across incremental reviews. Report incomplete coverage
  or a provider error explicitly. For questions about a previous review run,
  report only its recorded status and findings. Keep provider severity labels
  and finding references intact when reporting results.
