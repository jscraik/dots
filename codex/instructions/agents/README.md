# Agent Governance Doc Set

Use this index when a task changes repo governance, approval flow, testing gates, release controls, or audit evidence.

## Table of Contents

- [Read order](#read-order)
- [Open this set when](#open-this-set-when)
- [Core governance docs](#core-governance-docs)
- [Specialized runbooks](#specialized-runbooks)
- [Direct-work and review governance](#direct-work-and-review-governance)
- [Resolved local defaults](#resolved-local-defaults)

## Read order

1. Repo root `AGENTS.md`
2. [../README.md](../README.md)
3. [01-instruction-map.md](./01-instruction-map.md) for scope split and discovery order
4. The specific governance doc for the task

## Open this set when

- the task changes repo governance, approval flow, testing gates, release controls, or audit evidence
- the task edits `AGENTS.md` or `instructions/agents/**`
- the task changes role boundaries, release checks, audit trail policy, or governance validation

## Core governance docs

- [05-contradictions-and-cleanup.md](./05-contradictions-and-cleanup.md)
- [06-security-and-governance.md](./06-security-and-governance.md)
- [07a-role-governance.md](./07a-role-governance.md)
- [07b-agent-governance.md](./07b-agent-governance.md)
- [08-release-and-change-control.md](./08-release-and-change-control.md)
- [09-audit-trail-policy.md](./09-audit-trail-policy.md)
- [10-agent-testing-gates.md](./10-agent-testing-gates.md)

## Specialized runbooks

- [15-parallel-sessions.md](./15-parallel-sessions.md)
- [16-git-and-release.md](./16-git-and-release.md)
- [16a-review-reply-parsing.md](./16a-review-reply-parsing.md) only for
  authenticated CodeRabbit chat-reply evaluation during PR readiness
- [17-external-integrations.md](./17-external-integrations.md)
- [18-codex-platform-readiness.md](./18-codex-platform-readiness.md)

## Direct-work and review governance

Use [work modes](../../AGENTS.md#work-modes) to decide whether delegation applies.
For independent review use [07a](07a-role-governance.md). For dispatch, handoff
and any explicitly required artifacts use [07b](07b-agent-governance.md).

## Resolved local defaults

Keep human-facing communication single-threaded. Use the active repository's
writer limit and [isolation rules](15-parallel-sessions.md) for concurrent work.
