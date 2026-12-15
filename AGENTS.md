# Dots repository guidance

Dots owns its current workflow and standards. Configs provenance explains
origins; it does not require obsolete processes or source-only commands.
Use the dots CODESTYLE front door and executable validation contract.

This repository owns reusable, public-appropriate configuration. Installation
and activation require separate authority and verification on the target
machine. Use its local installation receipt for current state; this file does
not authorise a cutover.

## Start from a GitHub clone

1. From the checkout root, confirm the origin, revision and working tree with
   `git remote -v`, `git rev-parse HEAD` and `git status --short --branch`.
   Read any deeper `AGENTS.md` that applies to the files you will touch.
2. For Codex work, follow the [instruction front door](codex/instructions/README.md).
   Before running checks, verify Python 3.12 or newer and use the
   [checkout's validation prerequisites](docs/validation.md#local-checks).
3. To inspect projected defaults, use the [disposable preview](README.md#quick-start-preview-the-defaults).
   For a new machine or an existing installation update, follow the
   [Codex sync specification](codex/SYNC.md) and its target-machine procedure.

- Preserve other work. Keep changes inside the named candidate; use disposable
  homes under the system temporary directory for projection and hook tests.
- Keep credentials in 1Password. Sessions, auth state, local profiles, machine
  inventory, databases, caches and generated reports stay outside Git.
- Do not push, start hosted CI, install into the live home, change system policy,
  merge or deploy without the corresponding explicit authority.
- Read [the Codex baseline](codex/AGENTS.md) for Codex work and
  [CODESTYLE](CODESTYLE.md) before technical implementation.
  Use [migration scope](codex/instructions/migration-scope.md) for installation,
  recovery or inherited Configs guidance.
- Before validating changes, use the [Dots validation commands](docs/validation.md#local-checks). The Configs
  aggregate commands retained in the library remain Configs requirements;
  dots tests do not replace them. Missing dependencies block only that lane.
- For installation or recovery work, use the [installation reference](docs/installation.md).
- Follow [the PR workflow](CONTRIBUTING.md#prepare-the-pr-before-committing)
  and [provider rules](codex/instructions/agents/16-git-and-release.md#provider-generated-pr-descriptions).
- Before delegated writes or overlapping sessions, reserve each writer
  using [local ownership](docs/validation.md#local-writer-ownership).
- For `jscraik/dots` targeting `main`, use signed commits and squash only.
  Verify the live branch rules and required checks. Local review and signing
  requirements still apply when GitHub allows fewer approvals or unsigned commits.
  A draft, a watch request or an available merge button grants no merge authority.
- Use one writer per resource. Parallel writers require isolated worktrees,
  distinct branches and disjoint reservations. Serialise shared Git operations.
  Sensitive policy changes need a bounded
  independent review. Reviews and local tests do not grant publication or
  activation authority.

## Verify Desktop receipt changes

From the checkout root, use the locked test environment. The first command
exercises the real installer in disposable homes, including interrupted update,
receipt rejection and rollback. The second uses the installed ChatGPT Desktop
bundle on macOS with disposable settings.

```sh
uv run --frozen --isolated --with-requirements requirements/codex-validation-ci.lock --with-requirements requirements/codex-coverage-ci.lock python -B -m unittest discover -s tests -p test_installation_route.py -k DesktopProposalPublicationTests -k test_first_install_omits_selected_project_trust_and_unset_desktop_devices -k test_studio_combined_update_interruption_rerun_and_rollback -k test_managed_worktree_of_allowed_project_is_admitted -v
uv run --frozen --isolated --with-requirements requirements/codex-validation-ci.lock --with-requirements requirements/codex-coverage-ci.lock bash scripts/test-app-codex.sh -p test_hook_discovery.py -k test_account_settings_survive_restart_and_reject_stale_updates -v
```

Require all installer and Desktop tests to pass with no skips.
For an authorised live install, also follow [both new-chat checks](codex/SYNC.md#desktop-hook-verification).
Keep the original plan digest and compare approvals and helper roots locally.
