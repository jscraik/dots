# Canonical Command Rules

> Public library port. Read [migration scope](migration-scope.md) before using
> retained Configs commands or installation recipes. Source-specific
> checks remain Configs requirements; this candidate grants no activation.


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

Keep one-off approvals out of permanent rules. A recurring exception needs a
bounded consumer, justification, positive and negative examples, and regression
coverage. Dots seals its installed `default.rules`. Make persistent changes
through the reviewed templates and installer. In an unmanaged Codex home,
the TUI records saved command approvals in the user-layer `default.rules`.
Keep the authentication canaries limited to their fixed output.
Command rules do not replace task authorization, runtime hooks, or
`requirements.toml` configuration constraints.

Package script names select repository-controlled commands. A name alone
cannot establish that a script is safe to run outside the sandbox. Verify
the owning project's script and task authority. Both `pnpm check` and
`pnpm run check` currently select the same named validation allowance.
Unlisted `run` scripts use the sandbox and approval policy. Before keeping
or adding a lasting exception, identify a workflow that needs escalation
and verify it first in the sandbox.

Arbitrary Python, `find`, `fd`, `rg`, `cat`, `head`, `tail`, `jq`, `less`, `date` and Git
`diff`/`log`/`show` fall back to sandbox and approval policy: their prefixes
cannot prove safe arguments. Removing an allowance is not a blanket denial.
The retained positional `.env` prompt is defense in depth, not a secret-reading
firewall. Task authority and filesystem protections still apply to all readers.
Single-file `cat` exceptions are removed because they also accepted trailing
secret paths. Ordinary `rg --files` remains a useful discovery command within
the sandbox. The routing validator parses active
CommonMark links, including reference links, while ignoring code and comments.
