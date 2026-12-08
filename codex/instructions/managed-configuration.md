# Managed Codex configuration

Dots packages Codex policy and instructions for installation on each Mac. Use
the [installation guide](https://github.com/jscraik/dots/blob/main/docs/installation.md) for install, update,
verification and rollback. Check the local installation receipt before
diagnosing an existing home.

## Source and runtime ownership

- Edit policy in the [policy bundle](https://github.com/jscraik/dots/blob/main/codex/templates/policy-bundle.json). The
  generator applies target-local bindings, and the
  [projection map](https://github.com/jscraik/dots/blob/main/codex/templates/projection-map.json) identifies the installed
  surfaces. The [policy reference](https://github.com/jscraik/dots/blob/main/docs/policy-reference.md) describes
  those boundaries.
- The installer publishes files and physical directories from a sealed
  package. The installed home contains a `.dots-package.json` reference to
  that package. Check it against the installation receipt and verify the live
  files before reporting which policy is installed.
- A successful installation establishes what is on disk. Use the installation
  guide's Desktop restart and observation steps when a change depends on what
  a new Desktop session loads or runs.

## Projection write boundary

`$CODEX_HOME/config.toml` is a mutable regular file. Desktop can write to it.
Runtime reconciliation compares parsed policy with the canonical configuration
and preserves only these Desktop-owned settings:

- Computer Use plugin installation and consent tables.
- `model_verbosity` with `low`, `medium` or `high`.
- `model_reasoning_summary` with `auto`, `concise`, `detailed` or `none`.

An absent presentation preference selects the model default. Invalid
presentation values block repair. Keep runtime preferences and consent out
of canonical policy. Make intentional permission changes using
`default_permissions` and the named `permissions.<profile>` tables.

Session-start maintenance defaults to check-only. Repair requires an
authorized write. Before publishing a replacement, the repair helper validates
the captured canonical snapshot with `--config-stdin`, independently of the
drifting runtime file. Invalid policy and unavailable validation resources
produce distinct diagnostics and block before backup or publication.

Repair saves a private backup and aborts if it observes a concurrent change
before replacement. If verification fails after the atomic exchange, it reports
the displaced file's recovery path and leaves the runtime file in place.
Inspect both files before retrying so a newer Desktop write is preserved.
Use the documented installation recovery procedure for a missing or symlinked
installed target.

## Managed hook manifest

The installed hook manifest and scripts come from the sealed package. Make
hook changes in the tracked manifest and scripts and verify the published
copies through the installer. Keep consent on the Mac where it was granted.
Preserve applicable approval for matching definitions and obtain fresh
approval for changed definitions through Codex's hook review flow.

Check hook discovery, approval and observed execution separately. A
discovered definition confirms that the client can see it. Observe a new
session to prove that its approved hook actually ran.

## Verification and admin requirements

Follow the installation guide for the installed state and the policy reference
for source and projection checks. A runtime comparison establishes agreement
at the time of the check. Source validation establishes the schema and policy
contract.

The
[managed-constraint fixtures](https://github.com/jscraik/dots/blob/main/docs/policy-reference.md#public-instructions-rules-and-managed-constraints)
exercise `requirements.toml` in disposable targets. Enterprise managed
requirements are a separate deployment from the Codex home package.
