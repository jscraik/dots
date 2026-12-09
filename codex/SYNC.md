# Codex sync specification

Use this guide to set up Codex on another Mac and match Studio's reviewed
Dots release. The shared source is an exact reviewed Git commit. Each Mac
selects its own native packages, private bindings and approved capabilities,
and keeps a receipt for its active installation. Use the
[installation guide](../docs/installation.md) for exact commands and recovery.

## Install and verify ChatGPT Desktop

1. Check the target's macOS version and hardware architecture. OpenAI's current
   [macOS requirements](https://help.openai.com/en/articles/9275200-downloading-the-chatgpt-macos-app)
   support macOS 14 or later on Apple silicon and Intel. Install or update
   ChatGPT Desktop from the [official download](https://chatgpt.com/download/)
   on the target. Use the build that includes Codex. Keep the installed bundle
   at `/Applications/ChatGPT.app` for the Dots macOS installer and test wrapper.
2. Verify the installed app's version, OpenAI signature and native binary
   architecture on the target. The app executable and its bundled Codex
   executable must support `arm64` on Apple silicon and `x86_64` on Intel.
   Check the bundled executable itself because its command-line launcher may
   be a shell script.

   ```sh
   sw_vers -productVersion
   uname -m
   plutil -extract CFBundleShortVersionString raw /Applications/ChatGPT.app/Contents/Info.plist
   /usr/bin/codesign --verify --strict \
     -R='anchor apple generic and certificate leaf[subject.OU] = "2DC432GLL2"' \
     /Applications/ChatGPT.app
   /usr/bin/lipo -archs /Applications/ChatGPT.app/Contents/MacOS/ChatGPT
   /usr/bin/lipo -archs /Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex
   /Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex --version
   ```

3. Open ChatGPT Desktop and verify Codex opens with the target's local
   sign-in. Record the app and bundled CLI versions separately from the Dots
   revision. The vendor installer owns the app bundle. Dots then installs the
   managed configuration and [native protected hook tools](../docs/installation.md#protected-hook-tools-prerequisite).

## Prepare workstation tools

Use the [Brewfile](../Brewfile), [mise configuration](../mise/config.toml) and
[mise lock](../mise/mise.lock) for the target's tool inventory. Follow the
[workstation toolchain guidance](instructions/codestyle/22-workstation-toolchains.md)
to verify the platform and installed tools. Prepare the protected toolchain
on the target architecture and record its reviewed inventory digest before
selection.

Verify 1Password CLI and the configured SSH signing on the target account.
Check `gh` availability in the shell or service that actually runs GitHub
operations, including a LaunchAgent if used. A GUI sign-in or 1Password unlock
does not establish that the service can find `gh`.

## Install the reviewed GitHub version

Use the [policy bundle](templates/policy-bundle.json) and
[projection map](templates/projection-map.json) from the selected Dots commit
on GitHub. The sealed installer publishes these managed paths under
`~/.codex` as regular files and physical directories:

| Destination | Installation source |
| --- | --- |
| `config.toml` | Render the shared template with the target Mac's private bindings. |
| `oss-local.config.toml`, `oss-cloud.config.toml`, `docs.config.toml`, `oss-local-code.config.toml`, `oss-local-fallback.config.toml`, `oss-security.config.toml`, `oss-inspect.config.toml` | Render all seven profiles from the same revision. The local OSS profile uses the filename `oss-local.config.toml`. |
| `AGENTS.md`, `instructions/`, `rules/`, `hooks/`, `hooks.json`, `scripts/`, `schemas/`, `model-catalogs/` | Install the shared files from that revision. Apply native hook consent on the target Mac. |

Apply explicitly selected shared definitions and provider packages through
their own installation paths:

| Destination | Installation and preservation |
| --- | --- |
| `~/.codex/agents/` | Install selected authored agent definitions. Preserve any existing machine-local agents. The sealed Dots installer retains the live directory. |
| `~/.codex/automations/` | Register selected authored definitions through the app on their intended run hosts. Keep existing registrations, schedules and runtime state local. The sealed Dots installer retains the live directory. |
| `~/.codex/plugins/` | Install reviewed plugin versions through Codex or their providers. Keep the target's plugin cache, sign-ins and consent local. |
| `~/.agents/skills/`, `~/.codex/skills/` | Install reviewed shared skills into a physical `~/.agents/skills/` directory or use the destination prescribed by the provider. Preserve bundled and machine-only skills. |

Report the managed files and the selected definitions or packages that
were actually installed. Keep trusted project paths, device and presentation
settings, credentials, bindings, sessions, memories, usage data and receipts
on their owning Mac. See the [runtime state boundaries](../MIGRATION.md#codex-runtime-boundary).

### Prefer plugin-provided skills

Keep the selected plugin version when it provides the same skill as a
standalone copy, including when the standalone copy is an older or different
revision. Check the skill identity and purpose on the target Mac. Archive the
standalone copy outside the active skill paths so local additions remain
recoverable. Leave machine-only skills and unrelated same-name skills in place.
Verify plugin discovery after the move and avoid restaging the archived copy
when refreshing shared skills.

## Check and prepare

1. Identify the target OS account and architecture. On a managed home, read
   `~/.codex/.dots-package.json` and follow its `state_dir` to the private
   `origin.json`, `plan.json` and `result.json`. Check the installed revision
   and the recorded result. A missing or unreadable reference leaves
   ownership unverified. Inspect managed paths and the hook manifest for
   missing files, managed symlinks or drift. For a legacy setup, confirm
   ownership of link targets before preparing adoption. Keep the source
   checkout and any unrelated entries in place.
2. Use the exact reviewed commit selected for the rollout in a clean checkout
   from the canonical Dots origin. If a commit has yet to be selected, stop
   at read-only status. Confirm the target's native protected toolchain and
   check target-local bindings with
   `python3 -B scripts/generate-codex-policy.py --bindings BINDINGS_JSON`
   from the checkout. Use the physical bindings path because the generator
   requires regular files and directories along that path. Resolve missing
   or conflicting fields on the target.
   A successful render confirms TOML generation. Installation preparation
   still needs to validate the predecessor, resources and toolchain.
   Compare MCP and plugin selections, project trust and tool settings against
   Studio. Omit Studio-only paths and devices. Apply only the grants approved
   for the target.
3. Select the supported route in the [installation guide](../docs/installation.md).
   Use the [first installation or adoption route](../docs/installation.md#adopt-an-unmanaged-first-installation)
   for a legacy home and the [instruction-only route](../docs/installation.md#instruction-only-updates)
   only for an eligible sealed predecessor and instruction-only revision range.
   Use a reviewed full update for mixed changes. Inspect current drift before
   preparing a successor. If the active generation or current consent does
   not fit a documented transition, stop before application and report the
   unsupported condition. For a refused review, retain the failed check and
   identify the affected field, resource or consent source when the local
   diagnostic supplies it.
   When the selected route requires marketplace review, verify the signed
   app catalog and its native copy on this Mac. Verify the primary runtime
   catalog against its vendor artifact. Retain any earlier catalog needed for
   rollback.

## Apply, verify and recover

1. Apply only an authorised, reviewed plan using its exact digest. Use the
   same digest for installer readback and recovery. Keep the previous
   generation and its recorded rollback inputs.
2. Preserve an unchanged hook's consent through the matching supported
   installation route. Changed hook definitions require fresh native approval
   on the target Mac. Follow the [Desktop review procedure](../docs/installation.md#desktop-restart-compatibility-candidate)
   for supported local consent and registration changes.
3. Run installer `check` on each target with the prepared state directory
   and plan digest. Include the accepted Desktop review digest when the
   installed state requires one. Confirm the shared revision and
   managed copies, including the absence of symlinks in the managed paths in
   scope. Check the files and then verify the live Codex process separately.
   Use the target's app server to verify hooks in the current thread when it
   is already open. Verify that Codex loaded the intended instructions, the
   required providers are available, and the local automation registrations
   agree with the target's pre-update inventory.
   From the reviewed checkout, run
   `python3 -B scripts/check-public-guidance.py --runtime-home "$HOME/.codex"`
   to compare installed instruction files and prompt settings with source.
   Verify a provider's local MCP initialization and any required authentication
   separately from config discovery.
4. Report per Mac the source revision, installer result, matching managed
   files, any remaining symlinks, pending native approvals and recovery
   reference. A failed verification leaves that Mac pending. Continue
   independent checks on the other targets and retain private evidence locally.

## Verify ongoing updates

Use the [instruction-only update procedure](../docs/installation.md#instruction-only-updates)
for an eligible sealed installation. Send mixed releases through a reviewed
full update. A target-local updater uses the active sealed package, exact
reviewed bindings and a clean deployment checkout at the accepted revision.
Retain the repository, exact-head review, required-check and drift safeguards.

After setup or a manual cutover, run the existing scheduled updater once on
each Mac where it is provisioned. Verify its exit status and read back the
installed revision and hosted `main`. Record an actual successful application
separately from a current-status result. The Studio LaunchAgent and its
private state belong to Studio. Use manual managed updates on a new Mac until
the target's updater is provisioned and verified.

## Optional Aikido integration

If the target uses Aikido's 1Password environment file, install the
[1Password CLI](https://www.1password.dev/cli/get-started) on that Mac with
`brew install 1password-cli`. Verify `op --version` on the target. The launcher
expects `op` by default. The mise inventory installs `op-beta` under a separate
name.

Use a reviewed, self-contained provider for the target architecture. Review
its dependency audit before selecting the protected package. If an existing
registration points to the retired Configs launcher, follow the
[managed Aikido migration](../docs/installation.md#migrate-the-legacy-aikido-launcher).
Record the old toolchain and package reference before changing the selector.
Verify MCP initialization and tool discovery, then authenticate separately
if the target's approved workflow needs access.

## Repository QA

The synced instructions include the [project baselines](instructions/project-baselines.md),
[CODESTYLE](instructions/CODESTYLE.md) and [validator contracts](instructions/validator-contracts.md).
The [Dots validation guide](../docs/validation.md) lists the local checks and
their prerequisites. Verify CI, secret scanning, CodeQL, coverage uploads and
dependency checks in each repository. Require a check only after it passes
on real PRs from the expected publisher. GitHub settings are repository-owned
and stay outside the Mac installation.
