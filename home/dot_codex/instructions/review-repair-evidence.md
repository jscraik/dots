# Protected review repair evidence

The Dots producer runs in CircleCI's `repair-verification` workflow on
`codex/repair-verifier`. The `verify-review-repairs` job uses the
`dots-repair-verifier` context, restricted to the Dots project and a push that loads both configuration and
checkout from the same protected Dots revision.
GitHub requires signed commits and fresh independent approval for changes
to the branch. The workflow uses a read-only GitHub credential supplied as
`DOTS_REPAIR_GH_TOKEN` in the restricted context.

The job copies the checked-out verifier commit into a disposable directory.
It fetches candidate Git objects without checking out or executing candidate
code. Independent complete-tree endorsement and finding-specific proof are
required. A job can finish successfully and publish a blocked report for a PR.
Neither a test result nor a resolved thread supplies an endorsement.

Dots readiness reads CircleCI with the authenticated CLI. It matches the
current protected revision, job, archived configuration, executed commands,
and `repair-evidence/pr-N.json` to the current PR and review inventory. A
successful report supplies only review-repair evidence. Required checks,
review-thread state and merge admission still apply.

The historical Configs
endorsement contract (Configs dependency: `../docs/review-endorsement-contract.md`)
and readiness consumer (Configs dependency: `../docs/readiness-repair-consumer.md`)
describe the evidence format. See [migration scope](migration-scope.md) for
the boundaries of the port.
