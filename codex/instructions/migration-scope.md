# Public policy migration scope

## Authority and ownership

Dots owns the maintained public policy. Follow the active repository's
instructions, toolchain and required checks. Configs recipes and aggregates
apply when working in Configs. Treat a missing source-specific dependency as
unavailable for the affected check and continue independent work.

Before changing a Codex installation, verify that Mac's active and rollback
state from its local installation receipt. Use the
[installation guide](https://github.com/jscraik/dots/blob/main/docs/installation.md) for authorized changes and
recovery. Run previews and fixture checks in a disposable home. A rehearsal
establishes only the behavior it exercises. Publication, installation on a
real home and managed-system changes each require their own authority.

## Checks and dependencies

Use [Dots validation](https://github.com/jscraik/dots/blob/main/docs/validation.md#local-checks) for this checkout.
Require actual CLI execution before reporting a native check as passed.
[Git and release governance](agents/16-git-and-release.md) owns hosted
review and release checks.

## Local and private information

- Keep credentials and signing secrets in 1Password. Keep auth material,
  private endpoint bindings and machine-specific inputs outside Git.
- Keep sessions, caches, databases, logs, consent, generated reports and
  backups on the machine. Preserve project-owned records in their own
  repositories. Dots uses Codex memory and task-local worklogs.
- Resolve checkout and Codex home placeholders from the authorized task
  context. Use synthetic inputs in public fixtures.

## Rules and managed requirements

Follow [command rules](work-rules.md) for rule matching and authorization.
Native rule checks prove matching for the tested invocation. Runtime
enforcement and administrative adoption require their own evidence.
[Managed requirements and fixture boundaries](https://github.com/jscraik/dots/blob/main/docs/policy-reference.md#public-instructions-rules-and-managed-constraints)
describes where requirements are rendered and what the fixtures prove.

## Helper boundary decisions

When maintaining the migrated helpers, preserve admission before imports and
the exact exception behavior covered by the tests. The `MIG-HELPER-1`
annotations apply to specific lines, including callback failures that become
blocking violations, fail-closed CLI reporting, and `ValueError` for invalid
review evidence. Preserve snapshot execution from the validated file
descriptor in the inert cache fixture. The
[helper provenance](https://github.com/jscraik/dots/blob/main/codex/templates/helper-provenance.json) records the imported
checks and fixture boundaries.

For the Configs baseline and later imports, see the
[policy reference](https://github.com/jscraik/dots/blob/main/docs/policy-reference.md),
[guidance provenance](https://github.com/jscraik/dots/blob/main/codex/templates/guidance-provenance.json), and
[reconciliation provenance](https://github.com/jscraik/dots/blob/main/codex/templates/reconciliation-provenance.json).
