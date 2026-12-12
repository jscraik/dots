# dots

Dots provides reusable Homebrew, mise, terminal and Codex defaults. Preview
eight files in a disposable home before deciding what to use. A live Codex
installation requires separate review, verification and rollback evidence.

## Quick start: preview the defaults

On macOS or Linux, use Git and Python 3.12 or newer. The staging command uses the
Python standard library; the [validation dependencies](docs/validation.md#local-checks) are needed
only for the broader checks.

```sh
git clone https://github.com/jscraik/dots.git && cd dots
dots_preview_dir="$(python3 -c 'import tempfile; from pathlib import Path; print(tempfile.mkdtemp(prefix="dots-preview-", dir=Path("/tmp").resolve()))')"
python3 -B scripts/stage-home.py --target-home "$dots_preview_dir"
```

Expected result:

```text
Staged 68 defaults; no packages installed and no secrets loaded.
```

Run `printf '%s\n' "$dots_preview_dir"` to find the preview directory, then
inspect its files, including `.Brewfile`, `.config/mise/config.toml`, terminal
defaults and `.codex/AGENTS.md`. The temporary path resolves correctly on both
macOS and Linux. Keep it as a review fixture; do not use it as your live home.

The target must already exist under resolved `/tmp` (`/private/tmp` on macOS).
Staging refuses symlinks, the source checkout, the live home and managed files whose
contents differ from the defaults. If a managed file conflicts, inspect it or
create a fresh preview directory. Repeating the command with identical files is
safe. The preview only writes files in the temporary target.

## Contents

- [Architecture](ARCHITECTURE.md) explains how workstation defaults, reviewed policy and local state fit together.
- [Migration](MIGRATION.md) describes which data stays local.
- [Glossary](GLOSSARY.md) defines project terms.
- [Security policy](SECURITY.md) explains how to report a vulnerability privately.

## Verify locally

### Local checks

Use the [validation guide](docs/validation.md#local-checks) for prerequisites, local commands and hosted checks.

### Desktop restart compatibility candidate

See [Desktop restart compatibility](docs/installation.md#desktop-restart-compatibility-candidate) if Codex adds registrations after a restart.

## First-machine installation candidate

Use the [workstation sync guide](mise/SYNC.md) for mise, Homebrew and terminals.
Use the [Desktop sync guide](codex/SYNC.md) for Codex and native hook checks.

Use [installation and recovery](docs/installation.md#first-machine-installation-candidate) for protected tooling, apply, check and rollback.

### Instruction-only updates

Use the [instruction update procedure](docs/installation.md#instruction-only-updates) for changes on reviewed `main`.

## Contributing

Read the [Codex policy reference](docs/policy-reference.md) before changing
generation or projection. Follow the [pull request guidance](docs/validation.md#pull-request-guidance)
when publishing a change.

## Secrets and retained data

1Password owns credentials and signing secrets. Authentication state and Codex
sessions stay on each machine.
Keep tokens, `.env` values, sessions, caches, logs and generated reports outside
Git. Keep machine inventory and operational evidence in private storage. The
repository allowlist and secret scans help catch accidental publication.
