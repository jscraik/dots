# Swift Standards

## Table of Contents

- [Scope](#scope)
- [Language and API design](#language-and-api-design)
- [Domain value types](#domain-value-types)
- [Concurrency](#concurrency)
- [Error handling and state](#error-handling-and-state)
- [Testing and formatting](#testing-and-formatting)
- [Enforcement](#enforcement)

## Scope

- This module defines Swift coding standards for Apple-platform projects and utilities.

## Language and API design

- Prefer value semantics and protocol-oriented composition for shared logic.
- Follow the [Swift API Design Guidelines](https://www.swift.org/documentation/api-design-guidelines/). Name APIs for clarity at the call site.
- Avoid hidden global state in core logic.

## Domain value types

- Apply the [shared input validation rules](01-foundations.md#input-validation).

## Concurrency

- Prefer structured concurrency (`async/await`, task groups) over unmanaged thread patterns.
- Define actor isolation and Sendable boundaries for shared state. Use the compiler's strict concurrency checks on the project's supported modes. Test cancellation and actor handoff.
- Keep UI-affecting updates on the appropriate main-thread or actor context.

## Error handling and state

- Propagate typed errors with actionable context.
- Avoid swallowing errors in async flows.
- Keep state transitions explicit and testable.

## Testing and formatting

- Keep unit tests deterministic and focused on behavior contracts.
- Separate heavier integration/UI tests from fast unit suites.
- Apply repo formatting/lint tooling consistently for Swift codepaths.

## Enforcement

- Swift projects SHOULD also run native gates where available:
  - `swift test`
  - `xcodebuild test` (or project-defined equivalent)
- Audit actor-isolation exceptions against the toolchain and caller invariants. Record narrow suppressions under the project's rules.
