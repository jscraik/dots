# Parallel Codex Sessions

## Table of Contents

- [Use conditions](#use-conditions)
- [Isolation](#isolation)
- [Integration](#integration)

## Use conditions

Use [work modes](../../AGENTS.md#work-modes) for admission and
[dispatch](07b-agent-governance.md#dispatch-contract) for ownership.

## Isolation

- Give concurrent implementation lanes isolated writes, using separate
  worktrees when checkout or generated-state collisions are possible. Read-only
  reviewers can inspect the same candidate without creating another worktree.
- Inspect worktree status before edits and preserve any dirty or owner-unknown
  checkout.
- Do not share generated state, runtime configuration, or branch-rewrite work
  between sessions.

## Integration

Reconcile against current main with a normal non-force integration. Resolve
conflicts in the owning branch, validate the merged candidate using its
repository command contract, and keep hosted readiness evidence separate from
local validation.
