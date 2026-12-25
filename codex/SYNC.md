# Use Codex in ChatGPT Desktop on a Mac

ChatGPT Desktop supplies the Codex runtime. Each Mac keeps its own
sign-in, project paths, plugin installs, automations and hook approvals.

Use a clean checkout of the same reviewed commit on each Mac. Keep a private
record of its revision, Desktop build, architecture, state directory and plan
digest. Repeat [verification](#desktop-hook-verification) on each Mac and
after each Desktop update. Never copy another Mac's receipt or consent.

## Choose how to update this Mac

A merge to `main` changes the source. Check this Mac's installation receipt
to see what is on disk, then use [fresh threads](#desktop-hook-verification)
to check what Desktop loads.

| Situation | Next step |
| --- | --- |
| New Mac, or one not yet using chezmoi | Follow [Set up another Mac with chezmoi](#set-up-another-mac-with-chezmoi), then [Set up the Mac](#set-up-the-mac) if Codex also needs installing. Keep any existing unmanaged files for the adoption review in step 5. |
| Only workstation files changed | On a Mac that uses chezmoi, follow [daily use](../home/README.md#daily-use). Otherwise, [set up chezmoi](#set-up-another-mac-with-chezmoi). Leave Codex in place. |
| Only instructions changed since the installed revision | For a verified full installation, follow [instruction-only updates](../docs/installation.md#instruction-only-updates). Check the entire revision range, including intervening changes. |
| Workstation files and Codex files changed | Update the workstation files as in the row above. Review a full Codex update using [steps 4–7](#set-up-the-mac) after checking the prerequisites. |
| Other managed Codex files changed without workstation changes, including configuration, profiles, rules, hooks, scripts, schemas, model catalogs or installer templates | Review a full update using [steps 4–7](#set-up-the-mac) after checking the prerequisites. |
| Instructions changed alongside other repository files outside the routes above | If you need the new instructions, follow the same full update procedure. |
| Installed files differ from the receipt | Keep the live files and receipt. [Review the differences](#review-a-blocked-update) before preparing anything. |

Keep `~/.codex` outside any chezmoi workstation rollout while the Dots
installer owns it. The package checks instructions, rules, hooks and helpers
together. Copying one folder separately can block hook commands and the
`run-auth-backed.sh` sign-in helper. Leave existing `browser` and `pets`
links in place until a separate Codex migration is approved.

### Check the optional five-minute updater

The installer does not schedule updates. On Macs with the separate user
LaunchAgent, inspect its state without starting it.

```sh
domain="gui/$(id -u)"
label=com.jscraik.dots-instruction-updater
launchctl print-disabled "$domain" | awk -v job="$label" '$1 == "\"" job "\"" && $2 == "=>" && ($3 == "disabled" || $3 == "true")'
launchctl print "$domain/$label"
```

A disabled entry and a service lookup that reports no such service confirm
suspension for this account. A loaded job can be idle between runs. A missing
service alone does not establish that it was disabled. Leave a suspended job
paused unless resuming it is separately authorised.

### Review a blocked update

1. Check the last run privately in `~/.local/share/dots/instruction-updater/status.json`
   if present. A saved `blocked` result can outlast suspension. If `pending.json`
   exists alongside it, investigate the interrupted update before starting
   another. Preserve the recovery files.
2. Follow `state_dir` in `~/.codex/.dots-package.json`. For a full install,
   read the revision in `origin.json` and use the [installed package check](#verify-the-folder-inventory).
   Compare the live TOML privately with that receipt's `prepared-desktop-config.toml`.
   Desktop owns `model_verbosity` and `model_reasoning_summary` under the
   [local settings rules](instructions/managed-configuration.md#projection-write-boundary).
   Review changes to `model`, `model_reasoning_effort` and project trust separately.
3. For the optional updater, verify that its dedicated checkout is at the
   installed revision and its `accepted-main` tree matches the installed tree.
   A manual installation can leave these out of sync. Keep the updater paused
   until the baseline and the full revision range have been reviewed.

You can keep using the current installation while investigating a blocked
update. Preserve local choices and rollback evidence. Avoid uninstalling,
resetting the live TOML or editing receipts to clear the block.

## Set up another Mac with chezmoi

These steps give a Mac the same Homebrew list, terminal, shell and mise files
as the others. chezmoi makes real copies. They do not touch `~/.codex`, and
each Mac keeps its own sign-ins. Finish one Mac before starting the next.

1. **Save local work.** In each Dots checkout on this Mac, list anything GitHub
   does not have. Back it up before you continue.

   ```bash
   git status --short
   git stash list
   git log --branches --not --remotes --oneline
   ```

2. **Install the tools.** If this Mac has no Homebrew, first
   [install it](https://docs.brew.sh/Installation) and follow the steps it prints
   to add `brew` to your `PATH`. Use mise 2026.12.13 or newer, the version tested with
   the current lock file. `chezmoi init` makes its own clone of `main` and
   changes none of your settings. The last command shows the commit it will use.
   Use the same commit for Codex. If your other Macs are on an older one, update
   them through [daily use](../home/README.md#daily-use) once this Mac works.

   ```bash
   brew update
   brew install chezmoi mise
   brew upgrade mise
   mise --version
   chezmoi init https://github.com/jscraik/dots.git
   chezmoi git -- log -1 --oneline
   ```

3. **Read the whole preview.** Lines starting with `-` are what this Mac has now.
   Copy anything worth keeping into Dots before you apply. If chezmoi stops and
   lists symlinks, replace each one with a real copy, then preview again.

   ```bash
   chezmoi diff --recursive
   ```

4. **Back up and apply.** Follow [stage 1](../docs/chezmoi-cutover.md#stage-1-homebrew-and-terminal),
   then the preview and apply blocks in
   [stage 2](../docs/chezmoi-cutover.md#stage-2-shell-and-mise). Each stage has
   its own undo steps. If `cp` says something does not exist, nothing was applied.
   Create it empty, using `mkdir -p` for `~/.config/mise` and any other missing
   folder, and `touch` for a file. Rename the unfinished
   `~/dots-cutover-backup/stage1` or `stage2` folder, then paste the block again.

   On a new account, stage 2 can stop because no login file loads
   `~/.local/bin/env`. Add this line to the end of `~/.zprofile`, keeping what is
   already there, then paste the block again:

   ```bash
   . "$HOME/.local/bin/env"
   ```

5. **Install the apps and tools.** Applying the files installs nothing. Open a
   new terminal and check the notes at the top of `~/.Brewfile` for one-time
   steps. Then install anything missing from it. Homebrew upgrades an existing
   package only if a new one needs it.

   ```bash
   brew bundle install --file="$HOME/.Brewfile" --no-upgrade
   ```

   Next, run the
   [local lock step](../mise/SYNC.md#install-and-check-the-selected-component).
   It does nothing on a Mac that does not need it. Then install the mise tools:

   ```bash
   mise -C "$HOME" install --locked
   ```

6. **Check the result.** The first two commands should print nothing. If the
   first prints only ` M .config`, other accounts can open that folder. Run
   `chmod 700 ~/.config` to make it private. Then run the login shell check in
   [stage 2](../docs/chezmoi-cutover.md#stage-2-shell-and-mise).
   If `gh` is signed out, run `gh auth login` on this Mac.

   ```bash
   chezmoi status
   mise -C "$HOME" ls --missing
   gh auth status
   ```

   Once `gh` is signed in, test the tools and install the `gh stack` extension:

   ```bash
   mise -C "$HOME" run dots-check-tools
   mise -C "$HOME" run dots-gh-stack
   ```

After that, get later changes by following [daily use](../home/README.md#daily-use).
Do not use the older `rsync` copy steps on a Mac that uses chezmoi.
For Codex, continue with [Set up the Mac](#set-up-the-mac) from step 1.

## Before installing or updating Codex

When using 1Password beta Environments, connect the environment on each Mac
through 1Password. Check the runtime endpoint with `test -p "$HOME/.codex/.env"`.
Leave the FIFO and its backing connection in place during sync, backup and
rollback. Never open it for a configuration comparison. Keep the explicit
credential-path denies in the network-enabled permission profiles.

Keep private storage paths and private service access in the account that
uses them. Before a Dots or Desktop update, record the effective settings in
that account's private installation state. After the update, check the same
storage path, service registration, domain and FIFO deny in Desktop. The
current installer still uses its private bindings for those settings. A new
installation must pass that readback before it can replace the previous one.

> **Local approvals required.** On first install, open the intended private
> checkout in ChatGPT Desktop and review its project-trust prompt on this Mac.
> Review the enabled Dots hooks in Desktop. Project trust and hook approval
> are separate decisions. Until Desktop recognises the required approvals and
> both fresh-thread probes below pass, record **Awaiting local approval** or
> the specific failed check. A successful file copy alone leaves setup pending.

Use the same checkout path when reviewing trust and running the two probes.
A linked worktree has its own path. See [Working-directory errors](#working-directory-errors)
if a hook reports `field=cwd`.

Before applying, run this in the reviewed checkout to see the events and
commands you will be asked to review. On an update, set `previous_revision`
to the last verified full Dots revision on **this Mac** and run the diff as
well. Inspect changed handlers and helpers even if the command text is identical.

```sh
printf '%s\n' 'Review project trust and the following hooks in ChatGPT Desktop on this Mac.'
jq -r '.hooks | to_entries[] | .key as $event | .value[].hooks[] | [$event, .command] | @tsv' codex/templates/hooks.json
```

For an update with a known installed revision, first verify that it is an
ancestor of the reviewed checkout. If that check fails, stop and review
the revisions separately before selecting an update route. Otherwise, review
each commit across the repository. The log shows changes even if a later
commit reverted them. The diff shows the net change to Codex.

```sh
if git merge-base --is-ancestor "$previous_revision" HEAD; then
  git log --oneline --name-status --diff-merges=first-parent "$previous_revision..HEAD" --
  git diff --name-status "$previous_revision" HEAD -- codex/
else
  printf '%s\n' 'Stop: Could not verify that the installed revision is an ancestor of HEAD. Review the revisions separately.' >&2
fi
```

## Set up the Mac

1. If this Mac does not use chezmoi yet, first
   [set up the shared files](#set-up-another-mac-with-chezmoi). Install ChatGPT Desktop in
   `/Applications/ChatGPT.app` using the [official download](https://chatgpt.com/download/).
   Open Codex in the app once to initialise the local account. The new app
   supports Apple silicon and Intel on macOS 14 or later. Use the same Dots
   revision on both architectures and install the native prerequisites on
   each. [ChatGPT Desktop requirements](https://help.openai.com/en/articles/9275200-downloading-the-chatgpt-macos-app)
2. From Terminal, record the Desktop build and compare the app and its embedded
   runtime architectures with `uname -m`. Use a native shell
   (`arm64` on Apple silicon, `x86_64` on Intel). Both signature checks
   should exit `0`. The catalog check pins the app identifier as well as
   the OpenAI signing team. The bundled executable uses the team check.

   ```sh
   uname -m
   sw_vers -productVersion
   app=/Applications/ChatGPT.app
   plutil -extract CFBundleVersion raw "$app/Contents/Info.plist"
   bundled="$app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
   /usr/bin/codesign --verify --strict -R='anchor apple generic and certificate leaf[subject.OU] = "2DC432GLL2" and identifier "com.openai.codex"' "$app"
   /usr/bin/codesign --verify --strict -R='anchor apple generic and certificate leaf[subject.OU] = "2DC432GLL2"' "$bundled"
   /usr/bin/lipo -archs "$app/Contents/MacOS/ChatGPT"
   /usr/bin/lipo -archs "$bundled"
   ```

3. Prepare the native [protected hook tools](../docs/installation.md#protected-hook-tools-prerequisite)
   for `darwin-arm64` or `darwin-amd64`. Review the payload inventory and
   approve the one-time admin selection for the exact digest on this Mac.
   Prepare private bindings for this account. Omit Studio-only projects and
   unset device preferences using the options in that same prerequisite.
4. In Terminal, open the clean Dots checkout at the signed revision you
   reviewed. Verify the source before preparing.

   ```sh
   git status --short
   git verify-commit HEAD
   revision=$(git rev-parse HEAD)
   python=/opt/dots-hook-tools/current/bin/python3
   state_dir="$HOME/.local/share/dots/desktop-$revision-$(date +%Y%m%d%H%M%S)"
   if test -f "$HOME/.codex/.dots-package.json"; then
     jq -r '.state_dir' "$HOME/.codex/.dots-package.json"
   fi
   ```

5. Choose the preparation route for this Mac. Use the normal command below
   for a fresh setup or an unchanged full managed installation. Follow the
   printed pointer first on a managed Mac. Stop if the receipt is missing
   or unreadable. For an existing unmanaged home or a previous adoption with
   retained local rules, use this Mac's
   [adoption proof](../docs/installation.md#adopt-an-unmanaged-first-installation).
   Include the previous plan and config evidence for an adopted update.
   For a managed home with local settings to reconcile, review the existing
   receipt and prepare the Mac's own
   [reviewed project trust proof](../docs/installation.md#instruction-only-updates)
   before adding `--reviewed-project-trust "$review_file"`. Studio used
   that route to retain the exact Desktop-managed `node_repl` registration,
   private grants, project trust and existing consent. If the active receipt
   identifies stacked hook releases, retain every signed checkout, state directory
   and plan digest. Check and roll back each release newest first until the
   full installation is active. Restore oldest first if the update fails.
   If the active pointer identifies a hook-only release, follow the
   [hook release rollback procedure](../docs/installation.md#hook-only-updates)
   to recover the verified full predecessor before preparing. If preparation
   fails after that rollback, restore the hook release using the same receipts.

   Set `bindings` to this Mac's absolute private bindings JSON path.
   Choose **one** route in the same Terminal session. Start with an empty
   array for ordinary preparation. For a reviewed update or adoption, set
   the corresponding absolute proof path and uncomment only its line.

   ```sh
   review_args=()
   # review_args=(--reviewed-project-trust "$review_file")
   # review_args=(--first-install-adoption "$adoption_file")
   "$python" -I -B scripts/install-codex.py prepare --mode machine \
     --home "$HOME" --source-revision "$revision" --bindings "$bindings" \
     --state-dir "$state_dir" "${review_args[@]}"
   ```

   Packaged configuration and static rule checks can each take up to 120
   seconds. Let preparation finish. If it stops, inspect the private diagnostic
   in that state directory. Confirm the active pointer before retrying with a
   fresh directory. Keep the old receipt and leave all checks enabled.

6. Require `status: prepared`. Review the private plan, record its
   `plan_digest`, and run apply and check from the same checkout. Both
   should report `status: applied`. Keep the rollback inputs for one
   verified predecessor. Before applying, set `plan_digest` to the returned
   digest. Compare the full `prepared-desktop-config.toml` privately with
   existing settings. Check project trust, helper roots, session storage,
   service registrations, Desktop preferences and hook consent. If the live
   file changes during review, start preparation again. Stop at any mismatch.

   ```sh
   cmp codex/config.toml "$state_dir/payload/codex/templates/desktop-source.toml"
   "$python" -I -B scripts/install-codex.py apply --state-dir "$state_dir" --plan-digest "$plan_digest"
   "$python" -I -B scripts/install-codex.py check --state-dir "$state_dir" --plan-digest "$plan_digest"
   ```

7. In Desktop, review trust for each intended private checkout. Review the
   hook commands and grant consent for the hooks you want enabled. Check
   the local settings you chose to preserve, then run the
   [Desktop hook verification](#desktop-hook-verification).

## What each Mac gets

Cloning the selected revision brings all nine tracked `codex/` folders to
`~/dev/dots/codex/`. A full installation publishes six of them as real
directories under `~/.codex/`. Use the installer so each copy includes
the nested files and generated inputs that belong to that Mac's package.

| Dots folder | Destination on the Mac | Contents |
| --- | --- | --- |
| [hooks/](hooks/) | `~/.codex/hooks/` | Hook handlers and the prepared manifest. Desktop also reads the top-level `~/.codex/hooks.json`. |
| [scripts/](scripts/) | `~/.codex/scripts/` | Packaged helpers, their runtime dependencies and required fixtures. |
| [instructions/](instructions/) | `~/.codex/instructions/` | Shared guidance, including nested instruction modules. |
| [schemas/](schemas/) | `~/.codex/schemas/` | Configuration, hook and workflow schemas. |
| [model-catalogs/](model-catalogs/) | `~/.codex/model-catalogs/` | Model definitions referenced by the shared profiles. |
| [rules/](rules/) | `~/.codex/rules/` | Reviewed workflow guidance and the execution rules prepared from `templates/rules/`. |
| [agents/](agents/) | Dots checkout | Shared report templates, schemas and evaluation examples. Desktop owns the separate `~/.codex/agents/` directory on each Mac. |
| [docs/](docs/) | Dots checkout | Hook governance references. |
| [templates/](templates/) | Dots checkout and installer inputs | Sources for policy, manifests, executable rules and the installation map. The installer publishes their outputs at the paths above and below. |

The full install also publishes `AGENTS.md`, `config.toml`, `hooks.json`
and seven `*.config.toml` profiles under `~/.codex/`. The installer writes
`.dots-package.json` locally to identify the package. The
[shared TOML](config.toml) is the source for portable settings. During machine
preparation, the installer verifies a verbatim copy in private staging and
uses Desktop to add reviewed account settings. Apply publishes the prepared
config atomically. Keep the prepared plan and its retained predecessor for
recovery. [Local approval and update procedure](../ALGORITHM.md#local-approvals-on-first-install-and-dots-updates)

Desktop keeps its live `agents/`, `automations/` and `usage-data/` on each
Mac, along with sessions, sign-in, caches and native consent. Install the
same selected plugins and skills through their owning installer and compare
their enabled state in Desktop. Register any intended schedules on their
chosen Mac. Copying those stores from Studio would also copy its private state.

## Verify the folder inventory

From the checkout root, list the source folders and the planned destinations
for the selected revision. The [projection map](templates/projection-map.json)
also identifies the profile files and Desktop-owned directories.

```sh
git ls-tree -d --name-only HEAD:codex
git rev-parse HEAD:codex
jq -r '.codex_projection[] | [.name, .target] | @tsv' codex/templates/projection-map.json
```

After a full install, use the state directory and reviewed plan digest from
that Mac's preparation to verify the installed contents. Set `state_dir`
and `plan_digest` to those two values before running the check.

```sh
"$python" -I -B scripts/install-codex.py check --state-dir "$state_dir" --plan-digest "$plan_digest"
```

A missing folder, stale nested file or unexpected link needs investigation
before marking the Mac synced. Record the verified Dots revision and the
`HEAD:codex` tree ID on each Mac. Matching tree IDs cover every tracked file
and subfolder in the source. A passing install check ties each Mac's installed
files to its prepared package, including native bindings such as
`scripts/.hook-toolchain.json`. After the folder check, verify that Desktop
loads the policy and hooks in a fresh thread.

## Check a Desktop update or hook change

| What changed | What to do on this Mac |
| --- | --- |
| Fresh install or newly selected private checkout | Open that checkout in Desktop. Review the exact path and the requested hooks. Keep declined or deferred approvals local and report which feature is pending. |
| Instruction-only update applied | Check instruction freshness and rerun both probes. Keep recognised local approvals in place. |
| Canonical TOML, hook definitions or handler code | Review added, changed and removed hooks and the existing local approvals before staging. After apply, read back selected project trust and the hooks loaded by Desktop. Review changed code even when its manifest command stayed the same. Reapprove in Desktop where required. |
| Desktop app build only | Keep the installed Dots files. Reopen the checkout, inspect the hooks loaded for the new thread, and run both probes. Review locally if Desktop again requires consent. |

The installer verifies the shared TOML verbatim in private staging, adds
the reviewed account settings through Desktop's settings service, and
atomically publishes the effective config. An existing approval can carry
forward when the reviewed hook identity still matches. A new or changed
identity may need a fresh local approval. Keep refusals and revocations in
effect and check that removed hooks disappear from the loaded set.

1. Identify the installed Desktop build using the commands above. Read
   `~/.codex/.dots-package.json` and follow its `state_dir`. A full install
   has a plan and result. A hook-only release has a `hook-plan.json` that
   records its source revision and predecessor. Follow the predecessor for
   the base policy revision. Keep both identities when diagnosing drift.
2. Run the [Desktop hook verification](#desktop-hook-verification).
3. If Desktop changed a registration or preference, use the
   [Desktop review procedure](../docs/installation.md#desktop-restart-compatibility-candidate).
   For a planned Dots update, use one reviewed full revision for policy,
   folders and hooks. If the installed receipt identifies an older
   [hook-only release](../docs/installation.md#hook-only-updates), use its
   own check and predecessor records during migration. A hook-only check
   covers that release's targets. Verify the full installation before
   reporting cross-Mac parity.

## Desktop hook verification

Open a **new Codex thread in ChatGPT Desktop** with the locally trusted
Dots checkout selected. Ask it to run the two literal commands in separate
shell calls with that working directory.

| Probe | Expected result |
| --- | --- |
| `git status --short` | Runs and exits `0`. A dirty working tree can still return `0`. |
| `cd .; git status --short` | `PreToolUse` denies the compound command before shell execution. There is no shell exit code. |

Both shell probes exercise `PreToolUse`. A pass on the second probe is the
intentional shell policy denial. A fixture admission error for `field=cwd`
is a separate failure. If the compound command runs, compare the installed
`features.hooks` setting with the sealed policy and check local hook consent.
Use the [thread-specific discovery procedure](../docs/installation.md#first-machine-installation-candidate)
to inspect the loaded hooks.

Check `Stop` separately. Let a normal turn finish in a new thread in each
kind of workspace you use, including a projectless Desktop thread if that
is part of your workflow. Record any hook warning at turn completion with
the thread's working directory and the Desktop build.

Direct Desktop verification with the installed `verify-work.sh` is
restricted to the exact trusted source checkout with a physical `.git`
directory. Run `bash <policy-root>/scripts/verify-work.sh --repo-root <checkout-root>`
as a standalone command, substituting the literal absolute paths for the
active installed policy and the selected checkout. Linked worktrees are
outside this direct admission route.

For a Desktop test run, open the thread at the trusted Dots checkout or
its managed worktree root. Run the wrapper as a standalone command.

```sh
bash scripts/test-app-codex.sh -p test_hook_discovery.py -k test_account_settings_survive_restart_and_reject_stale_updates -v
```

This tests the bundled service with disposable settings. The installed
dispatcher checks the reviewed wrapper digest in `deployment_scope.py`.
If the wrapper changes, review both files and run the admission tests
before syncing the updated hooks. A successful run still needs the live
thread probes above.

### Verify a new projectless chat

Run the strict check below and record `temporary_projects`. Open a fresh
projectless Desktop chat. Ask it to create and read back `studio-check.txt`
in its own outputs folder. End the turn, then run the same check from the
original Terminal session without preparing, applying or approving anything.

```sh
"$python" -I -B scripts/install-codex.py check --state-dir "$state_dir" --plan-digest "$plan_digest"
```

Require `applied` twice. One unique new folder should increase
`temporary_projects` by one, with unchanged approvals and helper roots.
The check matches the owned folder to an unassigned thread in Desktop's
SQLite records. It uses JSON only when the database is absent. If it fails,
review the exact change. Never approve the parent or add a temporary folder
to helper access. Check Stop separately in both chats. In a fresh Dots chat
expect direct Git status to succeed and the compound probe to be denied
before execution.

## Working-directory errors

`field=cwd` means the hook rejected the working directory in the event
before applying its policy. `Stop` receives the thread directory when the
turn ends, even when the turn only used an app connector. A projectless
thread can use an app-created folder under `~/Documents/Codex/`. That
folder has its own admission result, separate from a trusted Dots checkout.
On macOS, Stop accepts an owned, physical workspace under
`~/Documents/Codex/YYYY-MM-DD/<folder>` as event metadata only.
This does not give tools access to the folder.

For a linked Git checkout, repeat both probes with the tool's working
directory set to the worktree root. For a Desktop-only source under
`~/dev` or `~/Dev`, the source must be explicitly trusted, the worktree
name must match the source directory, and Git's metadata must point back
to that worktree. Explicit distrust of the worktree still blocks it.
Never trust all of `~/.codex` to clear a working-directory error.

For project work, reopen the thread in the intended checkout and review
trust for that exact path on this Mac. For ordinary Git commands, use the
tool's working-directory option. If a projectless thread still hits the
warning, capture the event name, full error, selected path, installed Dots
revision and Desktop build. Use a fresh trusted project thread for work
that needs managed hooks while the projectless path is investigated.
