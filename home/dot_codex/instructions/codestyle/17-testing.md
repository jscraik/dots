# Testing Standards

## Table of Contents

- [Scope](#scope)
- [Required test layers](#required-test-layers)
- [TDD default workflow](#tdd-default-workflow)
- [Test quality standards](#test-quality-standards)
- [Coverage and gates](#coverage-and-gates)
- [Enforcement](#enforcement)

## Scope

- This module defines testing standards for implementation and release confidence.

## Required test layers

- Test strategy SHOULD include:
  - Unit tests for core logic.
  - Integration tests for boundary interactions.
  - End-to-end tests for critical user workflows when applicable.

## TDD default workflow

For a behavioural regression, reproduce the failure before the fix when feasible,
then keep that case as regression protection. TDD is a useful technique, not a
requirement to manufacture failing tests for prose, formatting or a refactor
already covered by meaningful tests. Choose proof proportional to the change.

## Test quality standards

- Choose the smallest real proof with the Testing skill when available, otherwise use the repository test procedure. Keep tests deterministic and isolated. Take expected results from the contract or independent examples.
- Use Arrange-Act-Assert structure when practical.
- Name tests by behavior and expected outcome. For UI, use user-facing queries and observable assertions. See [Testing Library](https://testing-library.com/docs/guiding-principles/) and [Playwright](https://playwright.dev/docs/best-practices).
- Fix implementation when behavior is wrong; only rewrite tests when assertions are invalid.
- Exercise the real entrypoint and observable behavior for regressions. Cover
  the reported failure and a valid neighboring case, isolate fixtures from
  developer state, and avoid source-string or implementation-as-expected-value
  assertions that can pass while the behavior remains broken.

## Coverage and gates

- Apply coverage thresholds only when the repository defines and measures them; prefer tests that prove the relevant failure boundary over an invented percentage.
- Use the active repository contract routed by [CODESTYLE.md](../CODESTYLE.md#enforcement-model); a passing aggregate covers its unchanged components.
- Evaluate agent workflows with representative successful tasks as well as
  intentional denials. Record false blocks, missed denials, completion quality
  and relevant cost or latency. Fixture/schema validation is not a behavioural
  eval. Use deterministic checks for objective criteria and calibrated human
  judgement for qualitative outcomes; no universal score threshold is implied.
- Compare instruction changes on identical held-out tasks and starting states.
  Vary incidental values across cases. Repeat trials on both versions with
  the same model and tools. Record tool arguments, side effects, unsupported
  claims and completion separately. Check grader decisions against human
  review. Report unrun trials explicitly. Use synthetic data and only
  authorised environments and inference budgets.

## Enforcement

- For an objective rule, run the existing linter, parser, schema checker or test first. Test a valid case, a rejected neighbour and relevant limits through the exact command. Record actual outcomes and whether the caller propagates failure.
- Blocked test steps MUST include concrete blocker reasons.
