# Common Patterns Standards

## Table of Contents

- [Scope](#scope)
- [Core design principles](#core-design-principles)
- [Structural patterns](#structural-patterns)
- [Boundary and response patterns](#boundary-and-response-patterns)
- [Pattern-scope checks](#pattern-scope-checks)
- [Enforcement](#enforcement)

## Scope

- This module defines reusable implementation patterns that improve maintainability and consistency.

## Core design principles

- Prefer KISS, DRY, and YAGNI in that order.
- Favor immutable updates over in-place mutation in production paths.
- Keep functions focused and split deeply nested logic into named helpers.

## Structural patterns

- Organize by feature/domain boundaries instead of technology buckets when practical.
- Keep files cohesive; extract shared logic before copy-paste drift appears.
- Use repository/service abstractions when multiple storage backends or test doubles are required.

## Boundary and response patterns

- Validate all external input at boundaries before domain logic.
- Keep error structures and API envelopes consistent within a service surface.
- Name thresholds and units where they carry meaning. Prefer one domain owner for shared invariants.

## Pattern-scope checks

- A correction in one location MAY represent a reusable pattern defect. Before closeout, check for sibling abstractions, equivalent workflows, duplicated logic, unsafe defaults, stale variants, missing validators, and missing shared primitives.
- If a pattern defect is confirmed, prefer the smallest durable consistency mechanism: shared helper, schema check, validator, lint rule, CI gate, documented invariant, or tracked follow-up when immediate remediation would be too broad.
- If broader remediation is intentionally deferred, record the reason, expected owner or follow-up, and why the local fix remains safe.

## Enforcement

- Trace the caller's success, failure and retry paths. Use Improve Codebase Architecture or Simplify for consequential boundaries, and test behavior before and after an authorized refactor.
- Any deliberate deviation from these defaults MUST include rationale and a tracker reference.
