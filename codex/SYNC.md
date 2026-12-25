# Use Codex in ChatGPT Desktop on a Mac

ChatGPT Desktop supplies the Codex runtime. Each Mac keeps its own sign-in,
project trust, plugins, automations and hook approvals. Never copy these, or an
installation receipt, from another Mac.

## Choose how to update this Mac

Merging to `main` changes no Mac. Use the same reviewed Dots commit on each one.

| Situation | Next step |
| --- | --- |
| New Mac, or one not yet using chezmoi | [Set up chezmoi](#set-up-another-mac-with-chezmoi), then [install Codex](#set-up-the-mac) if needed. |
| Only workstation files changed | Follow [daily use](../home/README.md#daily-use). Leave Codex in place. |
| Only Codex instructions changed since the installed revision | Follow [instruction-only updates](../docs/installation.md#instruction-only-updates). |
| Any other managed Codex file changed | Review a full update using [steps 3–6](#set-up-the-mac). |
| Both workstation and Codex files changed | Follow [daily use](../home/README.md#daily-use), then review a full update using [steps 3–6](#set-up-the-mac). |
| Installed files differ from the receipt | [Review the differences](#review-a-blocked-update) first. |

Do not manage `~/.codex` with chezmoi while the Dots installer owns it. The
installer checks its files together, so copying one folder can block Codex commands.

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

## Set up the Mac

> **Local approvals required.** Project trust and hook approval are separate
> decisions, made in ChatGPT Desktop on this Mac. Setup is not finished until
> both are recorded and [verification](#desktop-hook-verification) passes.

`~/.codex/.env` is a live 1Password pipe. Never open, copy, back up or replace it.
Check it only with `test -p "$HOME/.codex/.env"`, and keep the rules that deny
access to it.

1. If this Mac does not use chezmoi yet, first
   [set up the shared files](#set-up-another-mac-with-chezmoi). Install
   [ChatGPT Desktop](https://chatgpt.com/download/) in `/Applications` and open
   Codex in it once. Then check the app. Both `codesign` commands should exit `0`,
   and both `lipo` results should include the `uname -m` value.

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

2. Prepare the [protected hook tools](../docs/installation.md#protected-hook-tools-prerequisite)
   and this account's private bindings.

3. If `~/.local/share/dots/instruction-updater/pending.json` exists, follow
   [Finish an interrupted update](#finish-an-interrupted-update) until it tells you to
   continue. Then, in a clean Dots checkout at the reviewed commit, check the source
   and find the current installation, if there is one.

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

   List the hooks you will be asked to approve:

   ```sh
   jq -r '.hooks | to_entries[] | .key as $event | .value[].hooks[] | [$event, .command] | @tsv' codex/templates/hooks.json
   ```

   For an update, set `previous_revision` to the last verified full Dots revision
   on this Mac. Review every commit and changed handler since then.

   ```sh
   if git merge-base --is-ancestor "$previous_revision" HEAD; then
     git log --oneline --name-status --diff-merges=first-parent "$previous_revision..HEAD" --
     git diff --name-status "$previous_revision" HEAD -- codex/
   else
     printf '%s\n' 'Stop: Could not verify that the installed revision is an ancestor of HEAD. Review the revisions separately.' >&2
   fi
   ```

4. Prepare the installation. Set `bindings` to the absolute path of this Mac's
   private bindings file. A new setup or an unchanged managed installation needs
   no proof. Otherwise, set the proof's absolute path and uncomment its line:

   - Existing files that Dots did not install, or an earlier adoption that kept local
     rules: use an [adoption proof](../docs/installation.md#adopt-an-unmanaged-first-installation).
     For an update, include the previous plan and config evidence.
   - Local settings to keep on a managed Mac: use a
     [project trust proof](../docs/installation.md#instruction-only-updates).
   - An active hook-only release: [roll it back](../docs/installation.md#hook-only-updates)
     to the full installation first. If preparation then fails, reapply that release
     with the same receipts.

   Stop if an existing receipt is missing or unreadable.

   ```sh
   review_args=()
   # review_args=(--reviewed-project-trust "$review_file")
   # review_args=(--first-install-adoption "$adoption_file")
   "$python" -I -B scripts/install-codex.py prepare --mode machine \
     --home "$HOME" --source-revision "$revision" --bindings "$bindings" \
     --state-dir "$state_dir" "${review_args[@]}"
   ```

   Let it finish, which can take several minutes. If it fails, read the private diagnostic in the state directory and retry
   with a new one. Keep the old receipt and leave every check enabled.

5. Require `status: prepared`. Privately compare `prepared-desktop-config.toml`
   in the state directory with the live settings. Check project trust, helper
   roots, session storage, service registrations and hook consent. Stop at any
   mismatch, and start again if the live file changes. Set `plan_digest` to the
   returned digest and record it privately, then apply. Both installer commands
   should report `status: applied`.

   ```sh
   cmp codex/config.toml "$state_dir/payload/codex/templates/desktop-source.toml"
   "$python" -I -B scripts/install-codex.py apply --state-dir "$state_dir" --plan-digest "$plan_digest"
   "$python" -I -B scripts/install-codex.py check --state-dir "$state_dir" --plan-digest "$plan_digest"
   ```

   Keep the plan and the previous installation for rollback.

6. In Desktop, review trust for each private checkout and approve the hooks you
   want. After an update, compare session storage, service registrations and the
   settings you kept with `prepared-desktop-config.toml`, and check that removed
   hooks are gone. If Desktop changed a registration, use the
   [Desktop review procedure](../docs/installation.md#desktop-restart-compatibility-candidate).
   Then run the [verification](#desktop-hook-verification).

## What each Mac gets

The installer publishes `hooks`, `scripts`, `instructions`, `schemas`,
`model-catalogs` and `rules` under `~/.codex/`, with `AGENTS.md`, `config.toml`,
`hooks.json` and the profiles. The [projection map](templates/projection-map.json)
lists every target. The `agents`, `docs` and `templates` folders stay in the
Dots checkout. Desktop owns `~/.codex/agents`, `automations` and `usage-data`.

## Desktop hook verification

Run this after every install, update or Desktop upgrade. Open a **new Codex
thread in ChatGPT Desktop** in the trusted Dots checkout. Ask it to run these two
commands in separate shell calls:

| Command | Expected result |
| --- | --- |
| `git status --short` | Runs and exits `0`. |
| `cd .; git status --short` | `PreToolUse` denies it before it runs, so there is no exit code. |

If the second command runs, check local hook consent and `features.hooks`, then
[inspect the loaded hooks](../docs/installation.md#first-machine-installation-candidate).
Let a normal turn finish, and record any `Stop` hook warning.

### Verify a new projectless chat

These commands are for a full installation. If the `state_dir` in
`~/.codex/.dots-package.json` holds a `hook-plan.json`, a hook-only release is active.
Skip them and run [that release's check](../docs/installation.md#hook-only-updates)
before and after the chat instead, from its own signed checkout and with its recorded
digest. Both runs should report `applied`. It does not count temporary projects, so
compare approvals and helper roots privately.

In a new Terminal, find the active installation and the checkout it came from:

```sh
python=/opt/dots-hook-tools/current/bin/python3
state_dir=$(jq -er '.state_dir' "$HOME/.codex/.dots-package.json")
plan_digest=$(shasum -a 256 "$state_dir/plan.json" | cut -d ' ' -f 1)
printf '%s\n' "$state_dir" "$plan_digest"
jq -r '.root, .revision' "$state_dir/origin.json"
```

Stop if the digest differs from the one you recorded. Go to that exact checkout. It
must be clean and at that revision, because the check rejects any other.

Run this check and note `temporary_projects`:

```sh
"$python" -I -B scripts/install-codex.py check --state-dir "$state_dir" --plan-digest "$plan_digest"
```

Open a new projectless chat. Ask it to create and read back `studio-check.txt` in
its outputs folder. When the turn ends, record any `Stop` hook warning and run the
check again. Both runs should
report `applied`, `temporary_projects` should rise by one, and approvals and
helper roots should not change. If not, find the exact change. Never approve the
parent folder or give helpers access to a temporary one.

## Review a blocked update

Keep using the current installation while you investigate. Do not uninstall, reset
the live settings or edit receipts to clear the block.

1. Follow `state_dir` in `~/.codex/.dots-package.json` and read the revision in
   `origin.json`. Run the [installation check](#verify-a-new-projectless-chat).
2. Privately compare the live settings with `prepared-desktop-config.toml` there.
   Desktop owns `model_verbosity` and `model_reasoning_summary`. Review changes to
   the model, reasoning effort and project trust separately. If Desktop changed a
   registration, use the
   [Desktop review procedure](../docs/installation.md#desktop-restart-compatibility-candidate).
3. If this Mac has the five-minute updater, read
   `~/.local/share/dots/instruction-updater/status.json`. If `pending.json` is beside
   it, [finish that interrupted update](#finish-an-interrupted-update) first. Check that the
   updater's own checkout is at the installed revision and its `accepted-main` tree
   matches the installed tree. A manual install can leave them out of step. Keep the
   updater paused until they match and every commit in between is reviewed.

To see whether the updater is suspended, without starting it:

```sh
domain="gui/$(id -u)"
label=com.jscraik.dots-instruction-updater
launchctl print-disabled "$domain" | awk -v job="$label" '$1 == "\"" job "\"" && $2 == "=>" && ($3 == "disabled" || $3 == "true")'
launchctl print "$domain/$label"
```

A disabled entry and a missing service together confirm that it is. Leave it
suspended unless resuming it is separately authorised.

### Finish an interrupted update

The updater leaves `pending.json` when it stops partway. Running it once more
finishes the update, or rolls it back if a check fails. It deletes `pending.json`
itself after a successful update. Never delete or edit that file.

1. This run can change the installed files, so get approval first. In Terminal, run
   the command in `ProgramArguments` from
   `~/Library/LaunchAgents/com.jscraik.dots-instruction-updater.plist` once. This
   does not resume a suspended schedule.
2. If it reports `applied`, continue. If it reports `blocked`, keep `pending.json` and
   the `generations` folder, then run the
   [installation check](#verify-a-new-projectless-chat).
3. If that check fails, stop and review the reported reason. If it passes, the active
   installation is intact. Confirm that the updater is suspended, then continue with a
   full update. The installer does not read `pending.json`, so leave it in place.
   Keep the updater suspended afterwards until that record has been reviewed.

## Working-directory errors

`field=cwd` means a hook rejected the thread's folder before applying its policy.
Open a new thread in the intended checkout and review trust for that exact path.
A linked worktree needs its source checkout trusted and a folder name that matches
it. Never trust all of `~/.codex` to clear this error.
