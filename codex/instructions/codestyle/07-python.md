# Python Standards

## Table of Contents

- [Scope](#scope)
- [Runtime and environment](#runtime-and-environment)
- [Typing and API boundaries](#typing-and-api-boundaries)
- [Domain types and validation](#domain-types-and-validation)
- [Linting and formatting](#linting-and-formatting)
- [Testing](#testing)
- [Error handling and observability](#error-handling-and-observability)
- [Enforcement](#enforcement)

## Scope

- This module defines Python coding standards for repo scripts, utilities, and automation helpers.
- Follow these rules for `.py` files under repository control.

## Runtime and environment

- Use the project's pinned Python. For uv projects use the owning wrapper or [locked sync](https://docs.astral.sh/uv/concepts/projects/sync/) when provisioning is in scope.
- Keep Python invocations deterministic and scriptable (`python3 ...` from repo root when possible).
- Avoid user-specific paths and implicit global state in scripts.

## Typing and API boundaries

- Public functions and module entrypoints MUST have explicit type hints.
- Prefer concrete types and `typing` primitives over untyped dictionaries at boundaries.
- Validate external input payloads before use and narrow types early.

## Domain types and validation

- Validate untrusted input before domain logic uses it. Preserve the owning
  schema, external identifier format and wire contract; derive types from an
  existing schema instead of manually duplicating its contract.
- Use branded identifiers or validating value types when they prevent a concrete
  mix-up or enforce a domain invariant. Ordinary primitives and typed records
  are appropriate when explicit constraints and units make their use clear.
- Validate ranges, finiteness and other required invariants at the boundary,
  regardless of the chosen representation. Static annotations and casts do not
  perform runtime validation. Do not add a dependency solely for a type-style rule.
- Use standard-library types, dataclasses or the project's existing validation
  library as appropriate. Pydantic is an option where adopted, not a universal
  dependency. TypedDict and dataclass annotations alone do not validate input.

## Linting and formatting

- Dots uses Ruff. Run the owning project's formatter, lint and type checks. Where adopted, a [complexity lint](https://docs.astral.sh/ruff/rules/complex-structure/) gives a reproducible signal alongside review.
- Keep style and import ordering consistent with repo lint configuration.
- Use the existing type checker with its configured project scope. Do not layer a duplicate checker onto a working contract.
- Keep suppressions narrow and follow the active project's exception record.

## Testing

- Use the repository's maintained test runner. Dots uses unittest.
- Keep tests deterministic and avoid network or clock coupling unless explicitly mocked.
- Co-locate tests near Python modules when practical.

## Error handling and observability

- Do not swallow exceptions.
- Add actionable context to raised errors and logs.
- When scripts produce machine-consumed output, keep message structure stable.

## Enforcement

Follow the [repository validation contract](../CODESTYLE.md#enforcement-model).
Dots exposes a [Python file and function check](https://github.com/jscraik/dots/blob/main/docs/validation.md#python-source-shape)
for explicit handwritten implementation paths. It counts physical file and
function lines and parsed control-flow nesting. Review still owns cohesion,
complexity that the configured lint does not measure, and the value of a comment.
