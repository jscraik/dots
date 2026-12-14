# Canonical Command Rules

## Table of Contents

- [Loaded layers](#loaded-layers)
- [Validation](#validation)
- [Changes and authority](#changes-and-authority)

## Loaded layers

Dots renders the source templates in `codex/templates/rules/` into the
managed `~/.codex/rules/` directory. Codex loads those files together with
rules from its other active configuration layers:

- `foundation.rules`: reviewed introspection and GitHub read allowances.
- `default.rules`: two exact, fixed-output authentication canaries.
- `automation.rules`: rules written for automation workflows.
- `guard.rules`, `pr.rules`, `project.rules`: validation and workflow
  allowances, prompts and prohibitions.

Filenames describe purpose. In the user layer, both `automation.rules` and
`project.rules` apply across projects and sessions. Use a trusted project
`.codex/rules/` layer for genuinely project-scoped policy. The most
restrictive matching decision wins. Unmatched commands use the selected
sandbox and approval policy.

## Validation

Use the [Dots policy validation procedure](https://github.com/jscraik/dots/blob/main/docs/policy-reference.md#public-instructions-rules-and-managed-constraints).
Its disposable fixture checks the complete rule set and the interaction of
allow, prompt and forbid rules without executing the sample commands. A spot
check covers only the selected rules and command arguments.

## Changes and authority

Change persistent permissions through the reviewed templates and installer.
Keep one-off approvals out of the sealed user rules. Before adding an exception,
verify the actual consumer needs escalation and test matching and rejected commands.
Preserve the two fixed-output authentication canaries.

Inspect package scripts before running them. A permitted command name says
nothing about its side effects. File readers and arbitrary arguments still need
filesystem protections. Command decisions cannot grant task authority or
replace runtime hooks and managed constraints.
