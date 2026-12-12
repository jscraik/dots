<!-- Shared five-section PR structure for repositories that adopt it.
Keep repository-specific attestations and executable requirements in the
repository's own template and instructions. This file does not authorize a PR.
For Dependabot or Codex Security PRs, follow the provider workflow in
../codex/instructions/agents/16-git-and-release.md#provider-generated-pr-descriptions before drafting or
repairing the description. Preserve the provider's text and add the missing
evidence inline where the active repository permits it. -->

## Summary

<!-- State the problem, chosen approach and resulting behaviour. Include material
scope exclusions and essential context, even when linking a design document. -->

## Impact and risk

- **Boundaries:** <!-- Explain affected public API, schema, provider, runtime,
distribution and compatibility surfaces. Group unchanged surfaces concisely. -->
- **Merge risk and recovery:** <!-- Name affected consumers and blast radius.
State the supported recovery action and whether rollback was tested. -->

## Evidence

- **Behaviour:** <!-- Give before and after evidence from the actual entry point.
Label source analysis and supplied results; never invent a failing before run. -->
- **Validation:** <!-- Give exact commands, outcomes, tested revision and evidence
references. Distinguish local checks from hosted CI. State whether Behaviour
covers that revision and identify any different revision used there. -->
- **Limitations:** <!-- State skipped, blocked, untested and uncertain paths. -->

## Reviewer focus

<!-- Identify the decisions, assumptions, boundaries or files needing attention. -->

## Readiness

- **Receipts:** <!-- Report only applicable, current-head receipt states. -->
- **Guarded body refresh:** <!-- Report the actual helper outcome, or n.a. with reason. -->
- **Hosted checks and independent review:** <!-- Report actual states and revisions. -->
- **Unresolved findings:** <!-- Report findings, dispositions and blockers. -->
