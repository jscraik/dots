# Validator Contracts

## Table of Contents

- [Purpose](#purpose)
- [Contract: codex preflight](#contract-codex-preflight)
- [Contract: codex config validation](#contract-codex-config-validation)
- [Contract: plan graph lint](#contract-plan-graph-lint)
- [Contract: verify-work](#contract-verify-work)
- [Failure policy](#failure-policy)
- [Evidence output](#evidence-output)

## Purpose

Use the active repository's documented commands. This guide explains what
the result of each kind of check can establish.

## Contract: codex preflight

A pass confirms the prerequisites checked for the selected workflow, such
as checkout identity, expected paths and required tools. Configuration
validity and service connectivity need their own checks.

## Contract: codex config validation

A pass confirms the supplied configuration parses and meets the selected
policy checks. A source-to-runtime comparison establishes agreement for
the fields it examines. Check a running Codex process to establish what
it loaded and whether providers work.

## Contract: plan graph lint

A pass confirms the supplied task graph parses, task IDs are nonempty and
unique, dependencies resolve within the plan, and the graph is acyclic.
Review the plan to judge whether its tasks cover the requested outcome.

## Contract: verify-work

When a repository requires the configured maintainer wrapper, start in the
checkout being verified. Read `CODEX_POLICY_SOURCE` and run
`git rev-parse --show-toplevel` separately. Confirm the policy directory
matches the trusted installation and the Git root matches the intended
checkout. Stop if either is missing or unexpected. Direct Desktop admission
requires the exact trusted source checkout with a physical `.git` directory.
Linked worktrees are outside this route.

Substitute both absolute paths **before submitting** this standalone command.
The paths below are examples. Keep machine-specific paths out of shared files.

```sh
bash /absolute/policy/scripts/verify-work.sh --repo-root /absolute/checkout
```

The execution hook inspects the submitted command before shell expansion.
It can reject even quoted script paths. Use the literal form above only
when both paths contain solely ASCII letters, digits, slash, dot, underscore
or hyphen. For other paths, report the unsupported invocation as blocked.
Never strip quoting from arbitrary input or evaluate generated shell text.
Avoid command substitution, command chains and inline environment assignments.
Retain required options and use `--fast` only when the task permits it.
If admission fails or the reported root differs, record the check as blocked.
Keep the hook and trust settings intact.

An aggregate covers the component checks recorded as passed for the tested
revision and selected options. Check the summary for the components your
change requires. Keep skipped or blocked components visible with their
reasons.

## Failure policy

Stop checks that depend on a failed validator. Continue independent work.
Fix introduced failures and classify existing or environmental blockers.
Reuse recorded aggregate coverage for unchanged inputs and scope.

## Evidence output

Record the tested revision or input, environment and exit code. For each
executed or blocked check, use this line format in commit and PR evidence:

```
Command: <exact command> -> pass|fail|blocked (<reason>)
```

Give the reason for each failure, block or skip. Record local and hosted
results against the environments where the checks ran. If no validation ran,
write `Validation: not run (<reason>)`.
