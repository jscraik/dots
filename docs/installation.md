# Install and recover Codex

Use this reference for an authorised managed installation, upgrade or rollback. For a disposable preview, start with the [README](../README.md#quick-start-preview-the-defaults). Review the [migration boundaries](../MIGRATION.md) before preparing a live plan.

## First-machine installation candidate

For a Mac that needs SSH through 1Password, set `workspace_onepassword_ssh`
to `true` in its private installation bindings. Omit it to keep agent access
off. This permits the socket in `workspace-net`. It does not export
`SSH_AUTH_SOCK`. For agent operations set that variable for the individual
command to the reviewed absolute path, for example
`SSH_AUTH_SOCK="$HOME/Library/Group Containers/2BUA8C4S2C.com.1password/t/agent.sock" ssh-add -l`.
The agent can list public identities and accept signature requests subject
to its existing authorisation settings. Other profiles retain their existing permissions.
After restarting Desktop, verify GitHub authentication through the active
Codex network proxy. Keep host key verification enabled.

### Protected hook tools prerequisite

Prepare the complete Python, jq and GitHub CLI payload on its native platform
using the reviewed artifact lock. Use `darwin-arm64` on Apple Silicon Macs,
`darwin-amd64` on Intel Macs, and `linux-amd64` on x86-64 Linux. The
protected bootstrap requires `/usr/bin/python3` version 3.9 or newer
(Command Line Tools Python on macOS). Installation preparation checks this
route before publishing hooks. Preparation uses disposable storage and installs
the hash-locked Python validation dependencies inside the payload.

```sh
# On Intel macOS. Substitute the target above on other hosts.
python3 -I codex/scripts/prepare-hook-toolchain.py --platform darwin-amd64 --output /tmp/dots-hook-tools
python3 -I codex/scripts/install-hook-toolchain.py --payload /tmp/dots-hook-tools --inspect
```

For a second Mac following the Studio, prepare the payload natively on the
second Mac. Use the reviewed Dots revision selected on the Studio once that
revision includes support for both Macs. Supply private bindings for the target Mac.

In a target Mac's private bindings, set `omitted_trusted_project_bindings`
to the template slot names for Studio-only trusted projects. For example,
`["value_0046"]` omits that slot's entry from `[projects]`. Leave its
string binding out when the slot is used only for project trust. A slot
referenced elsewhere, such as by a Desktop preference, still needs a local
value. An absent or empty omission list preserves all template entries.
This setting only removes the selected template trust entries. Existing
predecessor and policy-transition checks still apply.

For a Mac with no saved avatar or microphone selection, set
`omitted_desktop_device_preferences` in its private bindings to
`["avatar", "microphone"]`, or list only the unset preference. Leave out both
string slots for each selected preference (`value_0130` and `value_0131` for
the avatar, `value_0132` and `value_0133` for the microphone). This leaves
those settings to the target app. Use the target's own preference values
when it has a selection to preserve.

Share reviewed instructions, rules, hook definitions, the common policy,
and the authored agent, plugin, skill and automation definitions. Install
native dependencies for each Mac and review its local bindings. Keep live
agent and automation directories, the scheduler registry, plugin caches,
Desktop consent, credentials, sessions and usage data local. Register
shared automation definitions through the app on each intended run host.

Review the payload and the printed inventory digest before the separate admin
step. Supply that exact digest as `REVIEWED_DIGEST`. Provisioning requires
system Python with isolated mode and publishes a root-owned version under
`/opt/dots-hook-tools`. `--select` explicitly selects that version for hooks.

```sh
sudo /usr/bin/python3 -I -S codex/scripts/install-hook-toolchain.py --payload /tmp/dots-hook-tools --reviewed-sha256 REVIEWED_DIGEST --select
```

Complete this prerequisite before preparing a new Codex installation. New
preparation captures the selected version and its complete inventory digest in
the sealed package and plan. Apply rechecks it before any runtime publication,
and check refuses a changed, missing or unbound selection. An administrator
changing the selection requires a fresh preparation. Historical unbound plans
remain readable for recovery through their exact previously prepared package
entrypoint, state directory and plan digest (see recovery below). The updated
checkout dispatcher does not authenticate legacy origin receipts and refuses
them; it must not execute historical payloads on an unverified caller manifest.
Legacy plans do not provide new apply/check readiness through this installer.

Installer children and packaged projection use the verified versioned Python
from this protected toolchain. They do not reuse a mutable caller venv launcher.
Machine wrappers ignore caller Python overrides and writable mise/venv fallback
roots. Disposable fixture resources have a separate system-Python admission
before their explicit test interpreter is used; that route grants no live-home
installation or activation authority.

Existing mise-only installations need this admin step before adopting these hook
launchers. Check the target machine after installation. The Linux CI job runs
repository validation and cannot confirm what macOS Codex loads.

LifeOS retrieval needs an optional Bun executable in the protected toolchain
and a separately admitted private retriever. Before calculating the payload's
reviewed inventory digest, stage an independently verified, platform-compatible
Bun artifact at `bin/bun` beside Python/jq/gh. This repository does not supply a
Bun download pin: artifact identity and provenance need separate review. The
normal admin installation inventories and checks this optional provider, and
the installed package binds its exact toolchain version. Changing Bun requires
a newly reviewed payload and installation; no live-home activation is implied.
The adapter selects only that bound `bin/bun`. `CODEX_LIFEOS_BUN`, Homebrew,
mise and inherited PATH no longer select providers. Remove the legacy override
from the launch environment. The private retriever and data paths retain their
existing resource admission. Without optional Bun, retrieval returns no context;
it does not clear a security decision. The retained LifeOS harness covers synthetic provider routing and
the minimal child environment.

Aikido MCP needs an independently reviewed `@aikidosec/mcp@1.0.36` launcher at
`bin/aikido-mcp` in the same payload. Stage its self-contained runtime and
dependencies inside that payload; the launcher must not resolve executable code
from the caller's home or inherited `PATH`. Add `providers/aikido-mcp.json` with
exactly `schema_version` 1, package `@aikidosec/mcp`, version `1.0.36`, and the
lowercase SHA-256 of `bin/aikido-mcp` as `executable_sha256` before inspecting
the payload. Installation validates this receipt, and machine launch recomputes
the complete content-addressed inventory and receipt hash after checking the
root-owned directory chain, modes and link counts. A missing or changed provider
fails before `op run`; changing Aikido requires a newly reviewed payload,
selection and installation preparation.

Build the package from the npm release archive as the root package in a
disposable directory. Verify the archive integrity
`sha512-LUwq2lBYuQKQf1eSEU3c5GjjNHf/iD1YXsh7DwpjQtEgO+76mBE5OSV11d7irr09Zm1Juv2u/3AZW51WnZmHhw==`.
Keep the vendor's overrides, set `private` to `true`, and add
`"express-rate-limit": {"ip-address": "10.7.4"}` under `overrides`. Copy the
[reviewed dependency lock](../codex/templates/aikido-mcp-shrinkwrap.json) to
`npm-shrinkwrap.json`. Use `npm ci --ignore-scripts --omit=dev` and
`npm audit --package-lock-only --ignore-scripts --omit=dev --audit-level=high`.
The rehearsed lock resolves `body-parser@2.4.0`, `cross-spawn@7.1.2` and
`ip-address@10.7.4`. Use the verified Node 24.23.0 build for the target
architecture and keep the launcher relative to the staged payload.

### Migrate the legacy Aikido launcher

For an installation-local predecessor that still uses the legacy Configs
launcher, use `prepare --reviewed-project-trust PROOF` from the reviewed Dots
revision. Use the same private proof pins as for the project trust procedure below.
Set `additional_projects` to `[]` and include `reviewed_source_tree`. Keep
the predecessor's current MCP and project tables in the reviewed bindings.
Add an `aikido_launcher` object to the proof with `legacy_command`,
`previous_toolchain_sha256` and `toolchain_sha256`. Use the exact installed
command and the two reviewed protected inventory digests. This route moves
only the Aikido command to the successor package's launcher. It preserves
the other registration fields, rendered policy and hook definitions.

1. Record the current selected toolchain and verify the active installation.
   Stage the reviewed provider under `lib/aikido-mcp`, with its launcher and
   receipt in the paths above. Install the new protected version without
   `--select` and retain the old version. Existing protected files must match
   the old inventory.
2. Record the old and new digest and prior package reference in the private
   rollout record before selecting the new toolchain. Pause managed updater
   runs during the cutover. Select the reviewed version with the admin
   installer, then prepare, apply and check the exact new Dots plan. Hooks
   pinned to the old selection stop running until the cutover completes.
3. Verify the active package, selected provider and MCP initialization on the
   target. Verify Aikido authentication separately when access is needed.
   Recheck the scheduler's trusted package and binding before resuming updates.

If preparation fails before application, select the old protected version and
check the old plan. If application fails after publication, roll back with the
new plan digest before selecting the old protected version. Verify the restored
reference and old plan. Inspect the journal and selector before resuming an
interrupted cutover. An unrecognized selector needs investigation.

Readiness helpers use a separate repository-scoped contract for verified managed
worktrees. It admits contained scope and waiver inputs without adding general
resource roots. Receipts use regular JSON leaves in an existing owned `.tmp`
directory; the default is `.tmp/pr-readiness.v1.json`, not shared Git metadata.
Symlinks, hardlinks, nonregular or unsafe output leaves, retained stores and
installation resources remain rejected. Publication rechecks the worktree and
parent identities and uses a no-follow temporary file and atomic replacement.
These checks detect observed replacement races; they do not claim immunity to
hostile concurrent filesystem changes. Admission does not waive any readiness
head, review, CI, scope or receipt-freshness gate, or grant remote authority.

The body-only PR helper uses this same selected-repository boundary for managed
worktree inputs. It snapshots the admitted body and template, then rechecks the
worktree identity before a hosted operation. Its current-head receipt or explicit
metadata-repair preflight, PR number and repository checks remain required.

A reviewed installation-local project proof may include a
`body_repair_project` grant for one checkout or a nonempty list of grants.
Each object pairs a distinct canonical absolute `path` to an existing,
trusted native-only Git checkout with its exact GitHub `repository`
(`owner/name`). The installer validates every entry and rejects duplicate
paths. A linked worktree selects only the grant matching its source checkout.
Use the normal digest-bound install check and rollback. The grant admits contained reads in
managed worktrees only for explicit `pr-body-refresh.py --repair`, with the
open PR's exact head and tracked template. General helper access, readiness
receipt writes and sibling projects retain their existing restrictions.

`scripts/install-codex.py` provides one local procedure: `prepare`, `apply`,
`check` and `rollback`. It reuses the existing projector, full policy validator,
Desktop-setting preservation and atomic config/hook publishers. It installs no
packages, starts no background service and does not contact a provider or CI.

The projector bootstrap uses the installer's selected Python through the existing
`CODEX_VALIDATION_PYTHON` contract, including quoted paths containing spaces.
<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:cb3654d2c3df54a2c07c62809a85870e0dbea6d5a0bee52afb9eb31f730e263b -->

Full-policy disposable fixtures also select `CODEX_VALIDATION_PYTHON` before
admission checks. Preview fixtures use `/usr/bin/python3`; the selected absolute
executable must provide Python 3.9 or later. Full-policy validation additionally
requires the [local validation environment](validation.md#local-checks). Projector children use a
fixed system PATH.

Standalone projection requires this sanitized launcher (append projection flags):

```sh
/bin/bash -p scripts/link-configs.sh --help
```

Privileged Bash startup ignores `BASH_ENV`, `ENV` and exported shell functions
before reading the script. The executable script uses the same protected
shebang. Plain `bash scripts/link-configs.sh` with an inherited environment is
unsupported. The in-script unset protects child processes. The packaged
installer supplies an allowlisted environment; installed audit and repair
wrappers use the protected launcher and pass their selected absolute Python.

<!-- /coderabbit-ai-generated:v1 -->

Preparation requires the exact full commit ID already checked out as `HEAD`,
refuses tracked or nonignored untracked changes, and creates the package from
that commit's immutable Git tree rather than worktree bytes. Its private
`origin.json` receipt records the commit, tree digest and complete blob inventory.
The package omits repository test suites and retains the fixtures used by
installed helpers. The sealed source inventory still covers the entire reviewed
tree.
The installer validates the read-only policy package before backing up the 20 managed
targets. Config, hook manifests, profiles and reusable code are independent
regular-file or directory copies. The additional private
`.dots-package.json` reference identifies the sealed installed package without
using a filesystem link. Copied helpers validate that package and the installed
code inventory before use. Development-checkout edits cannot change the running
installation. Existing
agents, automations, usage data, browser/pet state and all session/auth stores
remain local. Backups cover managed files and link metadata, not those stores.
The sealed package records the existing session-evidence storage root from its
private bindings. Governance still requires that exact root in the selected
permission profile; preparation does not create it, move sessions or add a
replacement permission. Rehearsal roots remain confined to their disposable home.
On macOS, machine scope also recognises the owned user temp directory returned
by the OS when the existing permission profile extends `:workspace`. An
arbitrary `TMPDIR` cannot select a new root. Retained-store and alias denials
still apply; rehearsal and read-only profiles gain no host temp access.
Bulk admission inspects every output leaf while resolving shared roots once
per event. It refuses changed root aliases before a handler can run.

Rehearse only in an owned disposable home under resolved `/tmp`, with an existing
synthetic Codex setup and private binding JSON. The test entrypoint builds that
setup and exercises the actual commands:

```sh
DOTS_CODEX_BIN=/absolute/path/to/codex python3 -B -m unittest discover -s tests -p test_installation_route.py -v
```

For native hook consent, `hooks/list` with `cwds` proves on-disk discovery only.
After an authorised change, use the owning app server's `config/batchWrite` with
`reloadUserConfig: true`, then verify `hooks/list` with the target `threadId`.
A successful `config/value/write` or fresh-server listing does not prove that an
already loaded thread uses the new hooks. The focused `test_hook_discovery.py`
regression checks this distinction in a disposable home without a model turn.

After granting native hook consent, preserve it through the existing
`prepare-desktop-review` proposal and explicitly accepted
`--desktop-review-sha256` check/rollback route. Inspect the proposal's exact
`hooks.state` identities and hashes against native discovery before accepting
its digest. Preparing or printing the proposal does not authorise consent.
Only new consent for this installation's `.codex/hooks.json` can use this route;
replacement of an existing trusted hash remains blocking. Ordinary projection
and startup repair stop before changing consent-bearing configuration. Generated
bindings still cannot install trusted hashes, and any later runtime change
invalidates the accepted snapshot.
This review also supports a first installation with no previous config. The
sealed plan must record that absence and no config backup may appear later.
An explicitly pinned preserving rollback retains a consent-only config in that
case, restores the other targets, and leaves the original installation receipts
and absent backup unchanged.

For an operator-prepared rehearsal, the command sequence is:

```sh
python3 -B scripts/install-codex.py prepare --mode rehearsal --home TEMP_HOME --state-dir TEMP_HOME/installation/one --bindings BINDINGS_JSON --source-revision REVIEWED_COMMIT
python3 -B scripts/install-codex.py apply --state-dir TEMP_HOME/installation/one --plan-digest PREPARED_DIGEST
python3 -B scripts/install-codex.py check --state-dir TEMP_HOME/installation/one --plan-digest PREPARED_DIGEST
python3 -B scripts/install-codex.py rollback --state-dir TEMP_HOME/installation/one --plan-digest PREPARED_DIGEST
```

Substitute explicit paths, the full reviewed commit currently checked out as
`HEAD`, and the digest returned by preparation. That digest identifies the
prepared change; it grants no execution or installation authority.
Do not edit the source or package between commands. Repeated application is a
check. Interrupted application can be rolled back without resuming activation.
Unexpected newer target content stops recovery and retains the backup for inspection.
Managed directory inventories include nested modes and file hashes. Displaced trees
are retained privately, not recursively deleted. On macOS, directory swaps briefly
need owner-write permission; an inode-bound journal is flushed before that change
and recovers the original modes after interruption. Recovery refuses replaced or
ambiguous inodes rather than changing an unrelated directory.

### Adopt an unmanaged first installation

Use ordinary machine preparation with `--first-install-adoption PROOF_JSON`
for initial adoption or a reviewed update of an adopted home. Review the exact source revision, current
`config_sha256`, current `hook_manifest_sha256` (null when absent), and the
full flat `rules` map from filenames to SHA-256 digests. Keep the proof and
bindings private. Set `retire_legacy_notifier` to true only for an explicitly
reviewed retirement of the local `SkyComputerUseClient` notifier.

The installer carries supported Desktop registrations into the prepared
config. Existing hook consent requires an identical reviewed hook manifest
and the exact local hook identities. Local rule files are staged under
`local-adopted-*` names beside the canonical rules. Before sealing the package,
Codex must parse the whole staged rule set using the signed Desktop CLI on
macOS. Set `DOTS_CODEX_BIN` to an absolute native CLI path for a rehearsal.
The deployed validator parses the combined rule set and tests shared policy
expectations against the canonical rules. A pinned local restriction can
make a runtime decision stricter than shared policy.
An ordinary update still refuses to replace adopted rules. For a managed
adoption proof, also include `previous_plan_sha256` and `previous_config`.
The latter is the exact installed config text whose digest matches the previous
sealed plan. The `rules` map names exactly the already-adopted
`local-adopted-*.rules` files in this case. The installer checks the previous
generation, its rollback backups and all managed runtime entries other than
the config, which has its own exact reviewed snapshot. Existing local project
trust additions must already be represented in the private bindings. The
reviewed transition accepts the standard signed Desktop node launcher and
the exact disabled ChatGPT `cua_repl` entry. Unrelated policy differences
still block preparation.

Prepare into a fresh private state directory and use its digest for apply,
check and rollback. The preceding state directory and its original backups
remain intact. Prepare and apply reject changed inputs.
Ordinary digest-bound rollback restores the backed-up config and original
rules directory. Shared definitions come from the Studio-led revision.
Other runtime directories remain local to each Mac.

### Adopt a completed helper overlay

Use the reviewed source entrypoint and the ordinary `prepare` arguments with
`--helper-adoption PRIVATE_PINS_JSON`. Select the exact SHA-256 of the active
`helper-plan.json`, `helper-result.json`, live `config.toml`, and private
bindings file as `plan_sha256`, `result_sha256`, `config_sha256`, and
`bindings_sha256`. Supply the reviewed filesystem mapping as
`"devices": {"recorded": OLD_DEVICE, "observed": CURRENT_DEVICE}`. Use the same
device on both sides when it has not changed. A device remap must preserve the
recorded inode, mode, timestamp, and content evidence for active and parked
helper resources. The old full installation is not assumed recoverable.

The pins file requires the boolean `retire_legacy_notifier`. Set it to
`false` when `notify` is absent. Use `true` only for a reviewed retirement of
the old `SkyComputerUseClient` notification command. The rollback backup retains
the original config. Other notifier changes block this route. Supply `reviewed_machine_policy` in the pinned private bindings, with exact
`mcp_servers` and `projects` tables approved for this machine. A missing live
projects table means an empty selection. Both tables must match the observed
state, and the installer renders from the reviewed bindings. Pinned Desktop
Computer Use tables retain their explicit `enabled` booleans and all settings,
including nested settings on disabled registrations. These tables and the bounded
Desktop registration slots remain outside canonical validation and are checked
through Desktop readback. Helper adoption stops if persisted hook consent is
present or the runtime `hooks.json` is a symlink. Preserving existing consent requires
a separate reviewed migration. An Aikido registration that still selects the
helper package launcher requires the same protected hook toolchain. Sessions,
auth, and other retained stores stay in place.

Review the sealed plan digest before `apply`, run `check` after apply, and use
that same digest for `rollback`. Rollback restores the pre-cutover files and
reference by content and mode. It does not repair historical helper inode
receipts. To prepare a retry after rollback, add a `rollback` object to the
private pins with the previous `state_dir`, `plan_sha256` and `result_sha256`.
The old plan must match the original helper inventory. The current files must
match the completed rollback records, with only explicitly pinned additions to
project trust allowed in the live config. Managed directory records attest
their file inventories and modes. Verify the loaded Codex configuration and
the configured MCP inventory separately on the target machine.

### Hook-only updates

On Studio, run `scripts/install-codex.py prepare-hooks --state-dir STATE_DIR
--source-revision SIGNED_COMMIT --previous-marker-sha256 REVIEWED_DIGEST`
with the protected Python from the clean reviewed checkout. Use the SHA-256
of the active predecessor's raw `payload/codex/.deployment.json` retained
from independent verification. A hash first calculated from the current
file during preparation cannot establish its history. If the digest or a
required original configuration backup is missing, recover the previous
installation using its reviewed rollback plan. A predecessor with a policy
transition requires a full managed update. Roll back any active hook
release first using its retained plan digest. For an older plan, use the
original checkout at its recorded path and signed revision for rollback.
A different checkout of the same commit will fail the source check.

Use `apply`, `check` or `rollback` from that same checkout
with `--state-dir STATE_DIR --plan-digest DIGEST` from preparation. The hook
release verifies the existing policy seal and publishes only the hook tree,
its helper tree and the package reference. The app, catalogs, native hook
registrations and live config stay under their existing owners.

Keep the checkout clean and restore the sealed toolchain selection before retrying.
For stacked releases, retain each signed checkout and its state directory,
plan digest and any device recovery receipt. Check the active layer and
roll back newest first, checking each predecessor before continuing to the
full installation. If preparation fails, reapply oldest first and check
each layer. Do not discard receipts while any layer depends on them.

Keep the predecessor and the hook release state. If publication is interrupted,
rerun `apply` or `rollback` with the same digest from the Terminal. A mixed
generation fails closed. Before a full managed update, run the reviewed hook
release's `rollback` through the same installer to restore the original full
installation reference.

If macOS assigns a new filesystem device number, run `check` with the
original plan digest and `--record-device-recovery`. Use
`--release-source CHECKOUT` if you verify the exact signed historical source
from another registered worktree. Recording also works after a partial
exchange. Each live and staged pair must match one reviewed orientation,
including contents, inodes and modes. The receipt records the common change
in device number in a separate file addressed by its SHA-256 digest.

Recording this receipt permits recovery of a legacy release for rollback.
It does not establish that the release can pass a check or be reapplied.
Use the original `--plan-digest` and the returned
`--device-recovery-sha256` for rollback. A legacy plan without a reviewed
predecessor marker can only roll back. Keep the verified predecessor active
and prepare a new reviewed update if necessary. For a current plan with
the reviewed marker and intact backups, use both digests for `check` once
fully active or `apply` to finish an interrupted update. Exchanges require the
verified target identities. The original receipt remains available for audit.

### Instruction-only updates

For reviewed instruction-only changes, run `prepare-instruction-update` with
the ordinary prepare arguments from a clean checkout at the exact
`origin/main` revision. Start with a sealed full installation and reuse its
reviewed private MCP and project trust bindings. The installer compares the
whole revision range, rendered policy and profiles, hook manifest, and protected
toolchain. Use a reviewed full update to install the first release containing
this command, and whenever later releases include mixed policy changes.

An unchanged result makes no writes. For a prepared plan, use the ordinary
digest-bound apply and check commands, then run the instruction freshness check.
A nonzero result means the update is blocked.

Run the instruction freshness check
from a checkout of the reviewed revision against the target runtime:

```sh
python3 -B scripts/check-public-guidance.py --runtime-home "$HOME/.codex"
```

This read-only check compares installed `AGENTS.md`, the instruction documents,
the compact prompt selected in the active package, and instruction-related settings
against the selected checkout's committed Git tree. For the three Studio
Desktop instruction settings selected by a sealed review, the checker verifies
the approved local value and its canonical baseline. Each comparison describes the input
when it was read. The installer lock serializes Dots deployments, but Desktop or
an editor can change a file between reads. Rerun the check after such edits finish.
The compact prompt path must
be absolute so it resolves to the active package from any working directory.
Investigate any mismatch
before considering the deployment current.
Use the reviewed installation sequence below and repeat the freshness check
after the installer's readback. For an already open Codex thread, also verify the loaded configuration through the
app server where applicable.

Updates use the same `prepare`, `apply`, `check` and `rollback` commands with a fresh
state directory and bindings rendered for that package. Preparation refuses managed
runtime drift; review intentional edits before updating rather than overwriting or
uploading them. Only selected reusable changes belong in the GitHub source. Private
bindings, Desktop consent, authentication, sessions, databases, plugins and generated
state stay local. No automatic bidirectional sync or background service is added.
Existing private data aliases are preserved; their relocation is a separate task.

For an already applied generation with an accepted exact Desktop review,
`prepare --previous-desktop-review-sha256 DIGEST` can preserve that reviewed
state through an update. The old reference, plan, review and every managed target
must still match. A sealed descriptor carries the approval identity into the new
package; canonical policy stays separate from the reviewed Desktop overlay.
Preparation and application revalidate it. Newer registrations, changed reviews,
new installation references and conflicts with new canonical policy remain
blocking. Ordinary preparation without the pin retains its existing rejection.
Rollback restores the exact pre-update configuration and prior package reference.
Repeated updates preserve the accepted effective values and absences of the
existing finite Desktop registration slots, even when a later review records
no new delta. The previous canonical snapshot is authenticated against its
package inventory before supplying conflict-check baselines. New canonical
conflicts and unreviewed runtime edits still block; themes and archive choices
retain their existing canonical transition rules.

An exact Desktop review can also retain the selected model, reasoning effort and the typed,
account-scoped `desktop.daybreak-enabled` preference. Account identifiers stay
in private runtime evidence, never in this repository. Review does not change
the provider, permissions, tools or service credentials. Existing hook identities
may change only their explicit `enabled` boolean: trust hashes and every other
field must remain unchanged, including in the rollback configuration. A missing
rollback identity is rejected rather than creating a new trusted hook. Native
hook discovery and loaded-session verification remain separate from config review.

When separately approved model, reasoning, project-trust or presentation choices
already differ from the installed policy, first express them in the public root
template and private project bindings. The source-only `prepare-policy-update`
operation prepares a new generation without clearing the old generation's drift.
It takes the ordinary `--home`, fresh `--state-dir`, `--bindings`
and `--mode` arguments, plus `--source-revision` naming the full reviewed commit
currently checked out in the clean source checkout, and all six exact SHA-256 pins:
`--bindings-sha256`, `--previous-plan-digest`, `--previous-package-digest`,
`--previous-marker-sha256`, `--previous-expected-config-sha256` and
`--previous-observed-config-sha256`. Obtain them from the reviewed private inputs,
old sealed generation and current runtime immediately before preparation.

This route preserves the currently selected model, reasoning effort and typed
Daybreak preference from the pinned runtime,
the four explicit private project bindings `value_0174`, `value_0175`, `value_0176` and `value_0177`, and the
two existing validated presentation preferences and the source-selected
`desktop.autoArchiveAfterDays` value, plus the source-selected absence of obsolete
`marketplaces.openai-primary-runtime.last_updated` metadata. Other marketplace
fields and every other setting remain under strict comparison; the Desktop
review remains explicit and the previous sealed generation remains unchanged.
The existing equivalent legacy sandbox spelling may be normalised to the same
named permission profile; a different permission or network capability is rejected. Existing project trust must be
preserved; package-local project references move with the normal generation.
The exact observed config must match that transformation of the verified old
baseline. Any other policy delta, changed managed target, old receipt or package
blocks preparation or application. The accepted Desktop executable registration
overlay is carried separately; the two presentation preferences now follow the
new canonical template rather than the older overlay.

If another workspace was registered after the previous installation, select its
absolute path explicitly in the private bindings' optional
`additional_trusted_projects` list. The binding pin and sealed canonical output
cover that selection; it is never imported automatically from runtime state.
Entries must be unique, must not replace an existing template binding, and add
only `trust_level = "trusted"`. The exact runtime comparison still rejects
unselected project registrations and any change to existing trust. With no list,
all generated policy remains byte-for-byte unchanged.

For an installation-local policy created by helper adoption, use source
`prepare --reviewed-project-trust PROOF` to reconcile only additive native
project trust. Supply the usual prepare inputs and a private JSON proof naming
`reference_sha256`, `plan_sha256`, `observed_config_sha256`,
`bindings_sha256`, `baseline_config`, `additional_projects` and `source_revision`.
Pin `source_revision` to the exact reviewed commit passed as `--source-revision`.
The trust-only route keeps the predecessor's sealed source inventory. For a
separately reviewed installation replacement that also changes source, include
its exact Git tree ID as `reviewed_source_tree`. This explicitly admits the
whole replacement tree alongside the native trust additions.
`baseline_config` is the exact previously applied config bound to the
predecessor plan. Review the new project paths explicitly and add precisely
those paths to the private `reviewed_machine_policy.projects` table. Existing
MCP, project and other settings must match the applied baseline. The new
trusted projects keep their native trust without widening helper I/O. When a
new native-only parent contains a previously helper-admitted project, only
that exact existing child keeps its helper access. Native-only exclusions
still apply through aliases. Preparation refuses a parent update that would
change helper access through an existing project alias.

For Desktop projects, use a managed linked worktree whose directory name
matches the source repository. Trust the exact source in Desktop. An
explicitly distrusted worktree stays blocked. The source and worktree must
agree on one GitHub origin for fetch and push. Keep scope, draft and receipt
files inside the worktree. Review the project and intended operation locally
before publication. A user request to publish, the applicable receipt or
body preflight, and verification of the hosted head are still required.
General helper reads, lifecycle close and reopen gain no new access.

For hosted readiness only, the Desktop fallback accepts two lowercase
source and worktree directory names when the GitHub origin matches exactly.

| Directory | GitHub origin |
| --- | --- |
| `rockithub` | `brAInwav-io/RockitHub` |
| `rsearch` | `jscraik/rSearch` |

The usual trust and origin checks still apply. Draft creation and body
repair keep their existing name checks.

Existing sealed operation grants remain valid. For a legacy installation
that requires an explicit create binding for a native-only Git checkout, set
`create_readiness_project` to one object or a nonempty list of objects in
the reviewed proof. Each object pairs the canonical absolute `path` of an
existing, trusted native-only Git checkout with its exact GitHub `repository`
(`OWNER/REPO`). Paths must be distinct. The installer rejects the entire
list if any entry fails validation. Each linked worktree selects only the
entry for its exact source checkout. Use an empty `additional_projects` list for a create-only
grant and preserve the existing reviewed project and MCP tables. The sealed
policy applies the grant only to create-phase receipt generation and
verification in managed worktrees linked to that checkout. Sibling checkouts,
general helper access, PR update, and lifecycle operations retain their
existing restrictions. Check the candidate's receipt and an excluded sibling
after applying the reviewed plan.

For an existing native-only Git checkout that needs hosted readiness, set
`hosted_readiness_project` to its canonical absolute checkout `path` and exact
GitHub `repository` in the same reviewed proof. Hosted readiness accepts
only a single object. Both installation and runtime lookup reject lists.
Use an empty
`additional_projects` list when no other trust changes are required. The
grant admits `review_inspection`, `review_reconciliation`, `update`, and
lifecycle `ready` in linked managed worktrees, using the pinned GitHub origin
and exact changed-file scope. Review requests consume an inspection receipt in
the same checkout. Lifecycle
`ready` also requires the current local branch and head to match the target
PR. Keep the lifecycle receipt in the ignored worktree-local
`.tmp/pr-lifecycle.v1.json` location. Existing update review checks and
lifecycle readback still apply. The grant does not admit lifecycle close or
reopen, siblings, general helper inputs, or event hooks.

If prompt hooks need to run in one existing native-only checkout, set
`hook_event_directory` in the reviewed proof to that checkout's canonical
absolute path. Keep `additional_projects` empty when the predecessor already
seals the checkout's exact trust entry. If the checkout was trusted in Desktop
after that installation, include its exact path in the reviewed additions.
Only the hook
event's top-level working directory can match this exact path. Tool working
directories, linked worktrees, other paths and PR readiness keep their existing
rules. After applying the plan, verify the loaded hooks and submit a harmless
prompt in the affected Codex chat.

Before writing a receipt, create a real, user-owned `.tmp` directory in
`WORKTREE` (for example, with `mkdir -m 700 -p "$worktree/.tmp"`).
Ensure Git ignores `.tmp/pr-readiness.v1.json`; if needed, add
`/.tmp/pr-readiness.v1.json` to the repository's local exclude file. From the
worktree, confirm with `git check-ignore .tmp/pr-readiness.v1.json`.

Run the installed checker from an already admitted working directory with
`--phase create --repo-root WORKTREE --scope-file SCOPE --write-receipt`.
Use absolute, worktree-contained scope and body paths. To open a draft, use
`--phase create --repo-root WORKTREE --check-receipt --apply-draft-create`
with `--expected-repo`, `--expected-base`, `--expected-head` (the branch),
`--draft-head-sha` (the full commit), `--draft-title`, and
`--draft-body-file`. GitHub's create request takes a branch name, so the
receipt's SHA is checked before creation and against the response and readback.
If the readback identifies the newly created draft on an unexpected head, the
checker attempts to close that draft and verifies closure. A verified rollback
still blocks creation. If the outcome is unverified, locate the PR by the
reported number or by the repository, head branch and base branch. Verify its
identity and current state in GitHub. If the unexpected draft is still open,
have an authorized operator close it and confirm closure. Check that the
intended branch points to the approved commit and write a fresh receipt before
retrying. Ordinary hook event access stays excluded.

Use the ordinary digest-bound apply, check and rollback sequence. Rollback
restores the observed config, including the approved native additions.

For Studio's combined update, the same proof may include a private `studio`
object. Set `additional_projects` to `[]` when existing trust is unchanged.
If the previous installation already retired Braid, this review also
carries explicitly changed enable flags for currently defined user hooks.
The pinned baseline and observed config must agree on every trusted hash,
retired identity and plugin consent record. List only the changed
`desktop_paths` in the order shown below.

1. `["model"]`
2. `["model_reasoning_effort"]`
3. `["mcp_servers", "node_repl"]`
4. `["plugins", "computer-history@openai-bundled"]`
5. `["desktop", "git-commit-instructions"]`
6. `["desktop", "git-pr-instructions"]`
7. `["desktop", "code-review-local-instructions"]`
8. `["desktop", "autoInstallUpdatesWhenIdle"]`
9. `["desktop", "toys-audio-visualizer-enabled"]`
10. `["desktop", "git-pull-request-merge-method"]`
11. `["desktop", "worktree-upstream-refresh-mode"]`
12. `["desktop", "conversationDetailMode"]` for steps with commands or prose
13. `["desktop", "daybreak-enabled"]` for the local account
14. The existing private No AI Slop plugin's enabled flag
15. Its local marketplace at `~/.local/share/no-ai-slop-private`

To replace an older local PR prompt with the signed Dots instructions,
set `use_shared_pr_instructions` to `true` in the Studio proof alongside
`reconcile_shared_defaults`. Review any pending local prompt change separately.
Omitting this selection keeps the existing local override and conflict check.

The last two entries preserve an existing local installation. Check the
source directory on Studio before review. No plugin files or private
account identifiers belong in the shared TOML.

The exact observed config digest binds their values. The existing Node REPL launcher and its other
environment variables must match the applied baseline. Desktop may add its
audio settings together once. Both `SKY_ENABLE_AUDIO` and
`NODE_REPL_ENABLE_AUDIO` must be `1` and `SKY_AUDIO_MODEL_ALLOWLIST` must
be `["gpt-6.3-astra"]`. Existing values stay pinned. This review preserves
the observed registration without enabling audio on a new installation.
The three Desktop instruction settings must be text. They stay in the private
reviewed overlay and retain their previous canonical values as conflict checks.
The idle-update and audio-visualizer preferences must be explicit booleans.
The merge-method preference accepts `merge` or `squash`. Dots
preserves these values in the same private overlay. The merge-method preference
does not grant permission to merge a pull request.

The `catalogs` object selects `openai-bundled` and `openai-primary-runtime`
with a `source` and `last_revision` SHA-256 tree pin for each. Select the same
pins in the private bindings. On Studio, the bundled source must be
`.codex/.tmp/bundled-marketplaces/openai-bundled` under the selected
`--home` directory. Codex uses that native location for bundled plugin
discovery. Materialize an exact copy of the signed
ChatGPT app catalog there and retain the previous catalog for rollback.
The installer rolls back managed files and the package reference. Restore the
prior Codex-owned catalog separately if the cutover is rolled back.
In machine mode, preparation verifies the app signature and requires both
copies to match the same SHA-256 tree pin. Verify the current primary-runtime
source against the vendor archive before recording its separate pin. Preparation refuses drift
outside the selected settings and both catalogs' revision and timestamp metadata.

The required boolean `retire_legacy_notifier` is `false` when no notifier is
being retired. Select `true` only after reviewing the exact observed
`SkyComputerUseClient` turn-ended command. The new config omits that retired
command. Rollback restores every original config byte, including the notifier.
The ordinary combined route requires `hooks.state` to be absent. For a reviewed
Braid retirement, include `studio.braid_retirement` with `hooks_state` and
`notify` copied from the exact pinned local configuration, and supply the
reviewed replacement tree. Set `retire_legacy_notifier` to false. The installer
verifies that only the historical Braid commands disappear, all existing user
hook identities are disabled, and the retained definitions keep their indices.
The existing Skill Factory consent record and notifier are carried unchanged.
The successor also admits the canonical flag removals from #62. Keep this proof
private and rehearse before applying the digest-bound plan.
Later updates retain this consent unless an accepted Desktop review records
complete revocation. The successor preserves an omitted or empty state table
from that review.

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:ace8d96a672cc207d19a867e439c04f7cd4abd5c316da51599d1997225313da1 -->

The supported native-consent route starts from generated policy without
`hooks.state`, followed by a separately accepted installation-bound consent
proposal. Revocations from that pinned native-consent installation are
preserved through preparation, application and repair readback.

Older packages whose generated canonical policy already contains `hooks.state`
are not supported by this update route. The update refuses that baseline rather
than treating generated hashes as proof of operator consent or silently
discarding later consent. Adopting the new format requires separately reviewed
reprovisioning; this PR provides no automatic conversion of the older format.
An initial installation with unbound state likewise stops without changing it.

For a supported consent-free installation, prepare and apply it, grant fresh
native consent for the installed hooks, and run `prepare-desktop-review`.
That command requires an applied installation; it cannot repair an unsupported
older baseline or resolve unbound consent before installation.

<!-- /coderabbit-ai-generated:v1 -->
Existing `enabled = false` flags do not authorise changed trust
hashes or new identities. If every recorded hook was disabled, replacement
identities also remain disabled. A transition never grants hook consent.

A standalone live `repair-usage-directory` forward swap is refused before any
change: replacing a retained link would invalidate the active deployment's
ownership record. Rehearsal and explicit recovery remain available. A previously
applied repair can be included in `prepare-policy-update` through its exact
`--usage-directory-repair` proof; preparation verifies the retained directory,
original link backup and previous package. Rollback restores the original link
and retains new usage logs in repair storage. Do not cancel a prepared migration
as routine cleanup: its rollback includes that retained-resource inverse.

Preparation seals a private transition proof and leaves the runtime untouched.
Normal `apply`, `check` and `rollback` retain their gates and exact plan pin.
Rollback restores the selected pre-update bytes and prior package reference;
the old check will still report their intentional policy drift. It does not
retroactively accept those preferences under the old template. This operation
does not grant installation authority or import arbitrary runtime-only policy.

If the development checkout is unavailable after preparation, use the exact
prepared package entrypoint for `apply`, `check` and `rollback`, with the state
directory and plan digest.

```sh
python3 -B STATE_DIR/payload/scripts/install-codex.py rollback --state-dir STATE_DIR --plan-digest PREPARED_DIGEST
```

This pinned local recovery route needs the same authority as rollback and must be
available outside an affected assistant chat. The original checkout entrypoint still
refuses source mismatches. Disposable recovery proof is not live Studio acceptance.

The candidate also distinguishes the current OS account home from disposable
homes. That admission is not live qualification. A quiet maintenance window,
private binding and external-dependency checks, current consent, independent
review and a separate activation decision are required for each machine. The
local installation receipt records whether that machine is active or rolled
back; the repository does not change `/etc/codex` policy. Without a packaged
context, all imported tools retain their original strict fixture guard.

## Desktop restart compatibility candidate

An installed config may gain Desktop-owned executable registrations after a
restart. The ordinary check and rollback continue to reject those newer bytes.
The isolated compatibility candidate adds `prepare-desktop-review` to the
installer. It writes a private, create-once proposal in installation state and
returns its SHA-256; it does not approve the proposal or change runtime files.
Later proposals use digest-named files, preserving earlier proposals and pins.
The explicit digest selects the reviewed snapshot; a changed runtime still
invalidates an older snapshot. Oversized proposals are rejected before writing.
Only the named Desktop slots and newly granted native user-hook consent for
this installation may differ. An ordinary review can also record a reset of
an installed local review instruction, idle app update preference or audio
visualizer preference. Use the combined Studio review for new values in those
three slots. The remaining parsed policy and all other managed targets must
match the installed baseline.

After independent review and explicit operator acceptance, `check` or `rollback`
can receive `--desktop-review-sha256` with that exact digest. Checks never learn
new settings automatically. Changed executable arguments, environment values,
plugin settings, unknown fields or safety policy still block. Canonical schema,
hook and rule validation remain intact. The review-aware drift checker is
read-only; it refuses `--repair` rather than deleting retained registrations.
Ordinary packaged repair, initial preparation and the historical notifier
scrubber also stop before writing when that Desktop registration is present.

Reviewed rollback derives its target from the original backup and the exact
Desktop delta. It preserves original plan, receipt and backup files, and keeps
a separate digest-bound recovery receipt for interrupted retries. Newer or
concurrent edits stop restoration without granting overwrite authority. The
review proposal contains private configuration and must remain outside Git.

The source supports newly built packages; a disposable rehearsal does not
prove acceptance on a particular machine or authorise live recovery. An existing
sealed package must not be edited or have its recorded hashes rewritten to make
this route available.

The pure `desktop_compatibility.repair_candidate(installed, observed)` API can
prepare configuration text for the bounded Desktop repair. It preserves the
named Desktop preferences and app-tools enabled flag and removes only the
reviewed legacy sandbox aliases. A sealed predecessor that declared `multi_agent`
can still restore its pinned V1 value. Current policy uses `multi_agent_v2`.
The API does not write files, approve a proposal or clear the observed
drift. Ordinary check/review continues to reject the unrepaired configuration.
After separately authorised publication, a fresh content-bound Desktop review
is still required. Custom Chrome theme additions and code theme IDs other than
the verified `codex` ID remain blocked pending their schema port. Automatic
archive days remain local lifecycle settings and must be nonnegative integers.

For a historical package that included Braid, the paired recovery generator
can restore its sealed command quoting and the original
matching consent hashes together. It accepts only equal literal arguments and
unchanged handler metadata; it creates no new trust hashes or trust exceptions.
Either mixed file pair remains blocked by the existing review checks. Micro
layout preservation supports only the verified bundled TOML bindings plus the
separate-microphone-keys boolean. Other bindings remain blocked. These are text
candidates; publication and exact-content acceptance retain separate authority.
