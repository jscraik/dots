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

An aggregate covers the component checks recorded as passed for the tested
revision and selected options. Check the summary for the components your
change requires. Keep skipped or blocked components visible with their
reasons.

## Failure policy

Stop checks that depend on a failed validator. Continue independent work.
Fix introduced failures and classify existing or environmental blockers.
Reuse recorded aggregate coverage for unchanged inputs and scope.

## Evidence output

Record the tested revision or input, environment and exit code.
Use exact commands and relevant output when safe for the audience. Never
persist credentials. If an argument, path or result is private, label a
sanitised reproduction, identify the omitted category and preserve the check,
result and limits without the value. This applies to logs, handoffs and
reports. In strict schemas use permitted fields or a safe evidence reference.

For each executed or blocked check, use this line format in commit and PR evidence:

```
Command: <exact command> -> pass|fail|blocked (<reason>)
```

Give the reason for each failure, block or skip. Record local and hosted
results against the environments where the checks ran. If no validation ran,
write `Validation: not run (<reason>)`.
