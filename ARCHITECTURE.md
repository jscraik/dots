# Architecture

Dots keeps reusable workstation defaults in Git and applies reviewed Codex
policy through a machine-local installation. Start with the [preview](README.md#quick-start-preview-the-defaults)
to inspect defaults without changing an active workstation.

## Where configuration lives

| Surface | Responsibility |
| --- | --- |
| [Workstation defaults](README.md#quick-start-preview-the-defaults) | Homebrew declarations, mise pins and terminal settings. The [staging script](scripts/stage-home.py) copies the preview selection into an existing temporary directory, checking for conflicts before writing. |
| [Codex source](codex/instructions/migration-scope.md) | Canonical instructions, policy templates, hooks, rules and validators. Git identifies the source revision used to build an installation. |
| [Codex installer](codex/scripts/install-codex.py) | Builds the package with reviewed machine bindings and a protected toolchain. Records the plan, managed-file backups and the package reference used to verify or roll back a deployment. |
| [Codex runtime](MIGRATION.md#codex-runtime-boundary) | Loads active policy under `~/.codex`. Sessions, sign-in state, local consent and application caches stay on the machine. |

## How a reviewed revision reaches Codex

1. **Prepare.** The installer reads an exact reviewed Git revision, checks the
   target and local bindings, then stages a package and records the digest of
   its plan. Studio uses the signed OpenAI bundled catalog verified at Codex’s
   native marketplace path. The catalog remains application-owned. See the
   [installer and recovery reference](docs/installation.md#first-machine-installation-candidate).
2. **Apply and check.** The installer uses the recorded digest to publish and
   read back the managed generation. Verify the canonical instructions and the
   MCP inventory loaded by a fresh Codex process on the target. See the
   [freshness checker](scripts/check-public-guidance.py).
3. **Recover.** Use the same plan digest to restore managed targets from the
   retained generation. An operator-staged change to the native marketplace
   catalog has its own backup and recovery. See the
   [migration boundaries](MIGRATION.md#codex-runtime-boundary).

The [instruction-only update route](docs/installation.md#instruction-only-updates)
starts from a sealed full installation and checks the entire change from the
installed source to the reviewed `origin/main` revision. If that range also changes other
files or policy, use a reviewed full update. Scheduling is configured on the
target machine. The [local and hosted checks](docs/validation.md#local-checks) validate
source and fixtures. Runtime acceptance uses evidence from the target machine.
