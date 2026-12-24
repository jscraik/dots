# Validator Contracts

## Table of Contents

- [Purpose](#purpose)
- [Contract: codex preflight](#contract-codex-preflight)
- [Contract: codex config validation](#contract-codex-config-validation)
- [Contract: plan graph lint](#contract-plan-graph-lint)
- [Contract: verify-work](#contract-verify-work)
- [External Electron checks](#external-electron-checks)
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

## External Electron checks

If the runner cannot register Electron with macOS, keep that failure and
offer the [Terminal procedure](https://github.com/jscraik/dots/blob/main/docs/validation.md#external-electron-verification-on-macos)
for a trusted npm project with a reviewed `test:desktop` script. Give the
user the complete command with the actual Dots helper path, project root
and full reviewed commit. Ask for the final `ELECTRON_RESULT` line and any necessary redacted failure details.
Use a clean checkout with its locked dependencies. Never send a browser
endpoint for this check, and keep Electron's own sandbox enabled. Offer
`--trusted-terminal`, which removes the outer macOS file guard, only with the
user's explicit approval.

Check the reported commit against the current clean checkout. Record a
successful desktop test as user-reported local evidence only. A version
probe cannot establish workflow success. Keep failures, stale or missing
results and untested paths explicit. Do not override required gates.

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
