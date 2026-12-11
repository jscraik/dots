# Sync one Mac from Dots

**Design draft.** The operator chooses a Mac, opens the reviewed Dots checkout at
`~/dev/dots`, and follows the SYNC guide for the component they want. Each Mac
gets its own installation and verification. The outcome is the same Desktop
setup and permissions, mise development environment, Brewfile and terminal
configuration on Intel and Apple silicon. Edit the shared Codex configuration
in `~/dev/dots/codex/config.toml` on Studio. Sync verifies an exact copy in
private staging, adds the reviewed account settings through Desktop, then
publishes the result atomically to `~/.codex/config.toml`.

## Functional requirements

| ID | Decision confirmed by the operator |
| --- | --- |
| FR-1 | Dots is the canonical source. The operator initiates each component sync on each Mac separately. Configs is retired. |
| FR-2 | All Macs use Codex in ChatGPT Desktop with the same managed settings, permission profiles and hook definitions from one reviewed Dots revision. Desktop supplies the runtime. The operator approves each private checkout and required hooks locally on each Mac. |
| FR-3 | Every Mac gets the same Brewfile, mise manifest and lockfile. Sync installs the declared tools and verifies the effective development environment, including each shared mise version. |
| FR-4 | Every Mac gets the same managed terminal and shell configuration as regular files and loads it in a fresh shell. Runtime writes stay within the target's installed copies. |
| FR-5 | After successful verification, retain the current Dots installation and one verified predecessor for rollback. On a first install there may be no predecessor. |
| FR-6 | Verify a verbatim staged copy of `codex/config.toml`. Apply reviewed account settings through Desktop in staging and verify the published file against the prepared plan. Use the same paths or native portable path syntax proven to work for the particular setting on both architectures. |

## Non-functional requirements

| ID | Proposed acceptance condition |
| --- | --- |
| NFR-1 | A repeat sync of an already satisfied revision verifies the existing state and creates zero new generations. |
| NFR-2 | Keep credentials, private project trust and native hook consent local. Compare shared permission profiles across Macs. Record each Mac's approvals separately. Treat changes to shared policy or required tool versions as parity failures. |
| NFR-3 | An interrupted install, invalid config or concurrent edit leaves a recoverable state. Only a verified installation can replace the last known good one in the retention history. |
| NFR-4 | A compatible ChatGPT Desktop update must continue to load the existing Dots policy, permissions and approved hooks. Verification must pass without reinstalling Dots or rotating its rollback history. |

## Agent workflow on Studio

The goal is to complete authorised work without reconfiguring the Mac for
each repository. The diagrams describe the target. Verify each change on
Studio before rolling it out elsewhere. Keep the current gates in place
until their replacements pass the same safety checks.

### Prepare the description before committing

Use one ignored, worktree-local `.tmp/pr-description.md` throughout the PR.
Follow the repository template. For Dots, write the summary, impact and risk,
evidence, reviewer focus and readiness. Include the changed behaviour, scope,
rollback, exact checks and results, and what remains unverified. Pending CI
is an honest status. An empty template, hidden instructions or placeholder
text does not count as a description. Keep private paths and credentials out.

```mermaid
flowchart TD
    A[Authorised change] --> B[Implement and test in the target checkout]
    B --> C[Stage intended files and review the whole PR diff]
    C --> D[Complete the local PR description]
    D --> E{Description covers the staged candidate?}
    E -->|No| D
    E -->|Yes| F[Sign the commit and verify it]
    F --> G{Final tree and description still agree?}
    G -->|No| C
    G -->|Yes| H[Push the reviewed branch when authorised]
    H --> I[Verify hosted head and base and check for an existing PR]
    I --> J[Use the required receipt to open or update the draft]
    J --> K[Read back the saved body and revision]
    K --> L{CI and independent review complete for this head?}
    L -->|Changes needed| B
    L -->|Pending| M[Report pending checks]
    M --> L
    L -->|Passed| N[Merge only with explicit authority]
```

Use the same local check before commit and push. The agent reviews meaning
against the full diff. Automation checks structure and freshness. A failed
check preserves the index and explains the next action. Correct the local
description before retrying. Never invent future CI results or a commit SHA.
After a push, subscribe to the existing PR or create one once. On an uncertain
write, inspect GitHub before retrying. Refresh the body when evidence changes.
A local description cannot stand in for a saved GitHub description.

### Keep each decision with its owner

```mermaid
flowchart LR
    A[Desktop event] --> B{What is requested?}
    B -->|Conversation| C[Validate event metadata only]
    B -->|Tool| D[Check workspace and action]
    D --> E{Sensitive or destructive?}
    E -->|Yes| F[Apply protections and required approvals]
    E -->|No| G[Run permitted work]
    B -->|Publish| H[Verify repository, operation, scope and revision]
    H --> I{Authorised and current?}
    I -->|Yes| J[Perform one action and read it back]
    I -->|No| K[Stop only this action and explain why]
```

- Desktop owns local project trust and native consent. Event metadata cannot
  authorise helper file access. Projectless Stop and linked checkout tests
  cover different cases. Preserve a successful tool result if advice fails.
- Dots owns shared settings and guards. Keep credential, destructive command
  and signing protections. Make editorial feedback advisory. A failed check
  must name the event, operation and failed condition without exposing secrets.
- Target for PR creation: verify the expressly trusted physical Git source,
  linked worktree metadata, origin, scoped paths, current refs and requested
  action. Reject ambiguous origins, explicit distrust and unrelated paths.
  Never grant general access to the home directory or infer permission to
  publish from project trust. Keep existing private grants and denials.
- GitHub and CI own hosted evidence. A draft can precede CI. Incomplete review
  data, skipped jobs or results for an older commit cannot clear a merge.
- A Desktop update runs compatibility checks first. Leave a compatible
  installation alone. For a Dots change, verify one reviewed revision,
  preserve local consent and keep a verified predecessor. No PR operation
  should trigger an installer run.

### Studio acceptance checks

Exercise missing, unfinished and complete descriptions, then change the
candidate before push. Verify the negative cases leave Git history and the
remote unchanged. Test two independently trusted projects and an excluded
sibling. Confirm projectless chat completion and both Git probes in a fresh
Desktop session. Compare private settings, hook consent and FIFO identity
without reading the FIFO. Repeat on Intel and Apple silicon before declaring
parity. Retire a superseded PR only after accounting for its unique fixes,
tests and any recovery steps still used on Studio.

## Input, process and output

**Input.** One target Mac, its native architecture, one selected component, an
exact reviewed revision and that Mac's observed files and tool inventory.
Codex additionally needs the installed Desktop build, the canonical TOML and
the hook definitions from the same commit. Check that each path in the TOML
resolves to the intended resource with the same permission scope on the target.
Expanding the destination `~/.codex/` identifies where to copy the file.
Inside the TOML, sync performs no substitution, formatting or merging.
If a field requires an absolute path and it cannot work as written on both
Macs, stop and identify the field. Resolve the portability issue in the
shared setup before copying. Check the target macOS version and use its native
ChatGPT Desktop installer. OpenAI lists both Intel and Apple silicon for the
current app. [Desktop system requirements](https://help.openai.com/en/articles/9275200-downloading-the-chatgpt-macos-app)

**Recommended handling of later Desktop writes.** Keep the last installed
revision and checksum. If the source is unchanged and the only differences
are recognised local Desktop preferences, operator-approved private project trust
or native hook consent, leave the file
in place and verify effective permissions and hooks. Report both the local
difference and the verification result. An unknown change or a changed
permission requires review. When installing a newer canonical file would
replace local edits, show the affected settings and save a private rollback
copy before the operator chooses to apply. Stage the new file verbatim and
use Desktop's native review for any approvals it requests. Local changes
never flow back into the Git source automatically.

| Selected component | Source and operation | Evidence on the target Mac |
| --- | --- | --- |
| Homebrew | Copy the shared [Brewfile](Brewfile), check native Homebrew, install missing declarations and recheck. | The installed file matches Dots and Bundle reports its inventory satisfied. Compare versions the development environment depends on. A required version mismatch leaves parity unverified even if Bundle passes. |
| mise | Copy the [manifest](mise/config.toml) and [lockfile](mise/mise.lock) together. Install the applicable locked tools. | The selected tools resolve at the expected versions. Report any local override that changes the effective version. |
| Terminals | Compare the [terminal files](terminal) with their destinations, preserve local startup settings and copy the selected files. | File contents match and a fresh shell or terminal loads the intended configuration. |
| Codex | Stage the canonical TOML verbatim, prepare reviewed account settings and install the full [Codex folder inventory](codex/SYNC.md#what-each-mac-gets) from the same revision. Obtain required native consent on the target. | Verify the staged TOML against Git, then compare the installed file and all six managed folder trees with the prepared plan. Read back effective permissions in Desktop and run both probes in a fresh thread. |

**Output.** Report the component, Mac architecture, revision, what changed,
the actual check results and the rollback reference, if one exists. A blocked
result names the missing input, conflicting setting or failed check. When
package installation partially succeeds, report the installed subset and
recheck inventory on retry.

## First run on a Mac

Each guide can run independently. For a new account, use this order so a
later step can rely on the tools installed by the earlier one.

1. **Native shell and Homebrew.** Record the macOS version and hardware
   architecture. On Apple silicon check that Terminal is running natively.
   Check for the Command Line Tools and native Homebrew. Show the missing
   prerequisite if bootstrap is needed. Verify the selected executable and
   `brew --prefix` even when another Homebrew installation exists.
2. **Brewfile.** From the reviewed checkout, install the declared packages
   with `brew bundle install --file=Brewfile`, then run
   `brew bundle check --file=Brewfile`. Verify that this supplies mise.
   If the legacy CircleCI preview cask conflicts, show the conflicting
   installation before changing it. A failed package leaves this component pending.
3. **mise.** Copy the manifest and lockfile together as regular files.
   Use `mise install --locked` for the target's supported selection from outside
   any project override. Compare the resolved Node, Python and other required versions
   with the lockfile in a new shell. Include the native artifact in that
   check: an Intel Mac needs the x86_64 build. Keep an arm64-only optional
   tool, such as the current `op-beta`, outside the required Intel install.
   If mise asks for trust, check the config path and contents against the
   reviewed Dots revision before accepting on this Mac. Use `mise ls --current`
   to see the selected versions and `mise ls --missing` to catch incomplete
   installs. Check the source checkout for lockfile changes after the run.
4. **Terminals.** Use the Brewfile to install the native Ghostty app
   and mise to install the pinned Zellij executable,
   load the shared environment from the account's shell startup file, then
   launch a new Ghostty window and Zellij session. Verify the configured
   shell and keybindings, `command -v brew`, `command -v mise` and the
   resolved tool versions. Preserve existing startup customisations and
   show conflicts before replacing any file or retired symlink.
5. **ChatGPT Desktop.** Install the signed native app and the native
   protected hook tools. Check the six managed folders and effective
   permissions. Open the chosen checkout in Desktop. Show the local
   approvals below and verify both shell outcomes in a fresh thread.
   Check the required plugin and MCP registrations in that same Desktop
   environment. A catalog at a different path previously loaded fewer
   registrations even though the package check passed.

## Local approvals on first install and Dots updates

Before applying, show the selected checkout, old and proposed Dots revisions,
the hooks added, changed or removed (including handler code), and which local
approvals an exact file replacement may clear. Store that comparison on this Mac.

| Situation | Operator action and result |
| --- | --- |
| First install | Display **Awaiting local approval** with the checkout path and names of required hooks. Open the checkout, decide project trust and review hooks in ChatGPT Desktop. Use Desktop's recorded decision. |
| New Dots revision, unchanged root TOML | Leave the live TOML in place when its differences are recognised local state. Install changed managed files and check each required hook's definition, handler and native status. Unrelated Dots edits should cause no new prompt. |
| Root TOML or hook implementation changed | Back up the current local file privately before an exact replacement. Install the reviewed policy and hooks together. Show changed code and any missing approvals. Desktop may request approval again for an unchanged hook or private checkout if the old TOML held its consent. |
| Approval declined, revoked or deferred | Keep the affected checkout or hook pending. Preserve the decision across retries. A removed hook must disappear from the loaded set. Confirm with the operator before using a rollback that would restore an earlier approval. |
| Verification | In a fresh Desktop thread, verify the selected checkout, required loaded hooks and absence of removed hooks. Observe the allowed command and explicit hook denial. Only then mark this revision verified and rotate the predecessor. |

The first copy contains zero private checkout approvals and zero trusted hook
hashes. A new Desktop build with the same Dots revision follows the update
flowchart below. Its version alone never requires an install or a consent reset.

Studio's private installation backups contained hook approvals while their
prepared root TOMLs omitted them. A raw copy of a prepared root can therefore
discard approvals even when `features.hooks` stays true. The current live
TOML records 14 trusted hashes with no explicit `enabled` field. Check
Desktop's loaded state and both shell probes before diagnosing missing
consent. The receipts do not identify the writer of the earlier loss.

On Studio, preserve the private session-storage grant and private MCP service
registration and domain grant. Verify them in the effective Desktop policy
before and after an update. The 1Password beta environment endpoint is a
FIFO. Verify its type with a metadata check and preserve its deny rules.
Only inventory managed regular files for backup. Reading, hashing, copying
or replacing that pipe would interfere with credential delivery.

Keep these exceptions in the user's account. During preparation, pin the
previously reviewed private session path, service registration and matching
domain in private installation state. Copy the exact canonical bytes into a
disposable Desktop home, including the credential deny. Compare the staged
bytes before the native settings write. Use Desktop's user-layer version for a single `config/batchWrite`
with `expectedVersion` and `reloadUserConfig`. The native version detects
changes to settings. A comment-only edit tested on Studio kept the same
native version. Check the saved file checksum independently when the exact
bytes matter for rollback. If another setting changes, stop and read again.
Verify that the parsed difference consists of exactly
the selected private entries, then reopen and compare effective permissions
and the service registration. The post-write checksum can differ from the
copy-time checksum. Record the finished file in the installation plan and
publish it through the existing atomic exchange, which retains the prior file
for rollback. Leave unselected service, device and trust changes for their
respective review.

## Sync algorithm

```text
Read the requested revision and the selected component's inputs.
Read current state on this Mac, including any verified predecessor.
If a required input is invalid or unavailable, report it and stop.
Check the canonical paths as written and the availability of native packages.
If a path or required tool is unsupported, name it and stop this component before writing.
Compare the requested revision, files, tools and effective settings to the current state.
On first install, inventory existing target files. Preserve any file or symlink to be replaced.
On repeat Codex sync, compare live TOML with the last installed source, then compare
    that source with the requested revision to identify local and upstream edits.
If an unknown change or conflicting setting appears, preserve it and report what needs review.
    Resume only after resolving it and reading the target again.
If this revision is already verified and its inputs still match:
    Run the target checks, including after a Desktop build change. Report the result and return.
If a previous attempt already copied this revision, verify what is installed.
    Resume at the first incomplete step. Promote it only after every target check passes.
Prepare only the selected component and preserve the prior state.
Before applying, check that the files and settings used in preparation still match.
If they changed, discard the stale plan, report the change and stop.
Apply through the component's owner. On first install or a changed canonical
    TOML, copy its exact bytes and compare SHA-256 before Desktop writes.
    If the canonical bytes are unchanged, preserve recognised local decisions.
Show outstanding local approvals. If any required decision is missing, report
    Awaiting local approval and resume verification after the operator acts.
Run the component's target checks.
If apply or verification fails, keep recovery inputs, report the failed step and stop.
On success, select the new installation and its last verified predecessor.
Retire older Dots generations only after verifying that neither retained
    installation depends on them and no interrupted recovery references them.
Return the verified result.
```

Retention covers Dots-owned generations. Homebrew and mise own their package
stores. Recovery of a config snapshot does not imply a package downgrade.
The current installer and guides remain the operational references until the
implementation supports this design.

## When ChatGPT Desktop updates

### Update flowchart

![Desktop update flowchart. Check the installed policy, run the allowed and denied probes in a fresh thread, and record success only if both checks pass.](docs/desktop-update-flow.svg)

### Installation state map

![Installation state map. A new installation or changed Desktop build needs verification. A failed check needs operator attention. A reviewed correction returns to verification.](docs/desktop-update-states.svg)

The state describes one Mac's current Desktop build and Dots revision.
A new build makes the old test result historical. The same Dots revision
can pass verification again. Both figures share an [editable Draw.io source](docs/desktop-update.drawio).

1. Resolve the currently installed Desktop app and its bundled runtime.
   Read the live TOML, loaded permissions, paths and hook manifest against
   the reviewed revision. Recognised local consent or device writes can
   coexist with a successful check. Keep Desktop registrations and paths
   tied to a particular app build out of the portable source where supported.
2. In a new Desktop thread, run the allowed command and the negative control
   in the worked case below. Both outcomes must be observed on this build.
3. On success, record the Mac, build and revision. On parse failure,
   changed permissions, missing hooks or an unexpected command result,
   report the first failing check. Preserve the live config and the verified
   predecessor. Review a correction and retry using the same two probes.
   Reverting a Dots revision alone cannot establish compatibility with a
   changed Desktop runtime.

## Worked cases

| Case | Input and predicted result | Rules |
| --- | --- | --- |
| Fresh Mac, then repeat | Start with no verified installation. Install the selected component, run its target checks and record the verified revision. Repeat with the same inputs. The checks run again and the single verified revision remains the only entry. | FR-1, FR-5, NFR-1 |
| First Intel install | Both Macs receive the same manifests. If a shared tool only has an arm64 artifact, report the Intel compatibility gap. Select a common supported version or an equivalent native artifact through a reviewed Dots change, then verify on both Macs. | FR-1, FR-3 |
| Wrong binary or missing terminal | A shell CLI reports a version while Desktop loads a different runtime, or Zellij is installed while Ghostty is absent. Read the signed app build and its bundled architecture. Launch the actual terminal applications and exercise the shared shell. Missing executables leave their component pending. | FR-2, FR-3, FR-4 |
| Different home paths | The source TOML contains an absolute Studio checkout path that does not exist on the Intel Mac. Preflight reports that path and stops before writing. After the shared path setup works on both Macs, both installed files must match the same source checksum and grant access to the intended checkout. | FR-2, FR-6 |
| Desktop saves consent | The installed checksum matched at copy time. Desktop then recorded an approval on this Mac. With the same Dots revision, compare the changed fields and verify the live hooks. With a new revision, show what the exact copy would replace and retain the prior local file for recovery. | FR-6, NFR-1, NFR-2 |
| Hidden mise override | The manifest and lockfile match Dots, but a target-local override selects a different Node version. Record the conflict and keep the Mac pending until a fresh shell resolves the shared pin. | FR-3, NFR-2 |
| Lockfile write-through | A runtime symlink points back into Dots and a routine tool command changes a tracked pin or removes platform metadata. Preserve the observed diff, replace the approved managed destination with a regular copy and test from outside the checkout. Sync requires the reviewed lock to cover each required native artifact. | FR-1, FR-3, NFR-3 |
| Existing terminal setup | A retired symlink is backed up and replaced with the Dots file. A differing local startup file is presented for review. Repeating a verified copy creates no new generation. | FR-4, NFR-1, NFR-2 |
| Desktop update | Desktop supplies a new build while the Dots revision stays fixed. In a new trusted Dots thread, `git status --short` exits zero and `cd .; git status --short` receives an explicit PreToolUse denial. If both run, report failed enforcement and preserve the existing consent state for diagnosis. | FR-2, NFR-1, NFR-2, NFR-4 |
| Local consent on an update | A private project is already trusted and a hook command still has the same name, but its handler changed. Show the implementation diff before apply. Read back native consent after the update. If consent was revoked, missing or declined, keep verification pending and preserve the predecessor. | FR-2, FR-5, FR-6, NFR-2 |
| False-positive hook check | A hook appears in discovery by working directory, or Git succeeds in an old thread. Inspect hooks by fresh thread ID and require both behaviour checks. An unrelated permission or sandbox error in the negative probe also leaves enforcement unverified. | FR-2, NFR-4 |
| Damaged config | A missing quote in the fallback filename list prevents TOML parsing. Preserve the observed file and report the parse location. Validate a separate complete candidate, including fallback order, permission profiles and enabled hooks, before atomically replacing the live file. Reopen Desktop and run both probes. Record an unknown writer as unknown. | FR-2, NFR-2, NFR-3 |
| Interrupted update or rollback | With B verified and A its predecessor, a partial copy of C leaves the live files uncertain. Read them again. Keep B and A while retrying C or restoring B's saved files. After a restore, run B's target checks before reporting recovery. Only if C passes do C and B become the retained pair. | FR-5, NFR-1, NFR-3 |
| Studio's existing hook-only release | The active pointer names a hook release with a different base policy revision. Report both identities and require a reviewed full revision containing the required hook behaviour before migrating. A passing shell probe alone cannot certify the base installation. | FR-1, FR-2, FR-5, NFR-3 |

## Implementation gaps and verification

Studio installed the workstation files from the signed local Dots revision
`661d1e7ee7b33b567704b592a7c0faee49a3ce60`. All six regular files matched
on a repeat run. Homebrew Bundle passed. Native mise selected all 68 locked
tools and ran Node 25.9.0. Ghostty 1.4.0 launched zsh and Zellij 0.45.1
accepted its configuration. The Intel installation and interactive terminal
keybindings still need a target check.

The Desktop test in [hook discovery](tests/test_hook_discovery.py) checks
that local grants survive a restart together with the existing workspace
root, denied domain and credential deny. It checks that a concurrent settings
change rejects the stale write and preserves the newer file. A separate test
checks native hook consent through approval, modification and revocation.
Studio's existing installation passed both shell probes on Desktop build
36969. This proves that build with its installed hooks.

The candidate [shared Desktop configuration](codex/config.toml) contains
portable settings and the deny for the account's 1Password FIFO. The
[private policy template](codex/templates/policy-bundle.json) supplies
account bindings and companion profiles. The installer records the exact
Git blob in the package, verifies the exact staged copy and prepares the
effective config through Desktop before publication. Verify the managed
installation and its rollback before promotion on Studio.

Two fields illustrate the portability work. The current installer rewrites
`experimental_compact_prompt_file` and the Aikido MCP launcher to the
absolute path of each new package generation. The shared file needs stable
resource paths with the same validation and access on both machines. The
filesystem deny for the authentication FIFO must still resolve on each Mac.
Test the installed copies under `~/.codex/instructions/` and
`~/.codex/scripts/` as stable candidates. For each TOML field, prove the
actual Desktop build resolves the path and validates the resource after
changing Dots generations. A shell expanding a tilde proves only shell behaviour.
Dropping private checkout approvals from the shared TOML resolves only the
project-trust part of this migration.

The [staging script](scripts/stage-home.py)
previews files. The [workstation guide](mise/SYNC.md) includes component
selection, package installation and target verification. A real Intel run
is still needed for cross-Mac parity. The [Codex guide](codex/SYNC.md)
also describes the existing hook-only release. Its recovery path matters for
Studio's transition. New installations should follow FR-2.

The Brewfile declares mise and Ghostty, and mise declares Zellij. The tool
manifest records the Intel-compatible `fd` pin and an arm64-only `op-beta`
download. Keep optional tools out of a blanket required install. Before
promoting a revision, compare the manifest, lock and fresh-shell results on
each architecture. A copied config on an already-provisioned Studio cannot
establish this first-run result.

Studio also has a scheduled instruction updater that expects a full installation
plan. Under FR-1, the component guide is the operator's update entry point.
Switch Studio to that manual workflow as part of its verified migration.

Use the [staging tests](tests/test_stage_home.py) for file conflicts and retry,
the [hook discovery test](tests/test_hook_discovery.py) for consent changes,
and the [active-turn test](tests/test_hook_active_turn.py) for the two shell
outcomes. Exercise normal install, repeat sync, failed verification and rollback
on disposable state before applying the new procedure to a real Mac. Record a
real Desktop session on each target. Manual sync, package installation and the
two-generation retention rule are design requirements pending end-to-end proof.
For NFR-4, record the build before and after an actual Desktop update on
Intel and Apple silicon. Require equivalent permissions, working hooks and
the same Dots revision on each target. A new thread on an unchanged build
proves only the fresh-thread case.
