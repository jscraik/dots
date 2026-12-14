# Independent Review Governance

## Table of Contents

- [When this applies](#when-this-applies)
- [Boundaries](#boundaries)
- [Review return](#review-return)

## When this applies

Apply [work modes](../../AGENTS.md#work-modes) and the repository's review triggers.

## Boundaries

Use the [dispatch contract](07b-agent-governance.md#dispatch-contract).
Give the reviewer a concrete question and base. The coordinator retains
implementation, validation and hosted-state authority.

## Review return

Return one compact candidate-bound result containing the reviewer identity,
candidate and base, verdict, severity-ranked findings, command evidence, and
claims boundary. If blocked, return the blocker class, exact failure, fallback
attempted, and next action. The coordinator verifies the return before relying
on it.
