# chezmoi cutover plan

Status: draft. Nothing here has been applied to a live Mac.

This plan replaces the Dots installer with chezmoi, one group of files at a
time. Each stage needs its own go-ahead. Do one Mac first, use it for a few
days, then do the next.

## Rules

- Each file has one owner. The installer and chezmoi never manage the same file.
- Run `chezmoi diff` before every `chezmoi apply`, and name the files.
- Move the Codex files in one go. The installed hooks compare the Codex
  folders with the old package. If one folder changes, they refuse every command.
- Keep the old package and backups until every Mac has finished.
- Keep one short record per stage: Mac, stage, revision, backup, clean diff and
  a working check.
- Paste each block whole. A block stops at its first error. A switch block also
  stops if its backup already exists, so it cannot overwrite a good one.
- If stage 3 stops partway, do not rerun it. Compare `~/.codex` with
  `~/dots-cutover-backup/stage3` and move back whatever is there.

## Who owns each file

| Files | Owner now | Owner after | Stage |
| --- | --- | --- | --- |
| `~/.Brewfile`, Ghostty, Zellij, `~/.local/bin/env` | Copied by hand | chezmoi | 1 |
| `~/.zshenv`, `~/.config/mise` | Copied by hand | chezmoi | 2 |
| `~/.codex/AGENTS.md`, `instructions`, `rules`, `model-catalogs` | Installer | chezmoi | 3 |
| `~/.codex/config.toml`, shared settings | Installer | chezmoi | 3 |
| `~/.codex/config.toml`, other settings | Codex and this Mac | No change | None |
| `~/.codex/docs.config.toml` and `oss-*.config.toml` | Installer | chezmoi, once added to the layout | 3 |
| `~/.codex/hooks.json` | Installer | Parked, so hooks stop running | 3 |
| `~/.codex/hooks`, `scripts`, `schemas` | Installer | Left in place. Most scripts refuse to run after stage 3 | 6 |
| `~/.codex/browser`, `~/.codex/pets` | Links into a Dots checkout | Real local folders | 3 |
| Instruction updater (runs every five minutes) | launchd | Stopped | 3 |
| Shared Claude files | This Mac | chezmoi, once chosen | 5 |
| Sign-ins, sessions, databases, skills, project trust | This Mac | No change | None |
| `/etc/codex/requirements.toml`, `/opt/dots-hook-tools`, `~/.gitconfig` | This Mac | No change | None |

## Decide first

Stages 1 and 2 do not depend on these. Stage 3 does.

1. **PR checks.** Other repositories call `~/.codex/scripts/pr-readiness.py`.
   It refuses to run after stage 3. Either retire it and update those
   repositories, or give it a home outside Dots first.
2. **Hooks.** Stage 3 turns off the command guard and the other Codex hooks.
   Codex's own sandbox, approval settings and rules still apply. Decide whether
   that is enough, or which hooks to rebuild without the old package.

3. **Sign-in helper.** `run-auth-backed.sh` also stops working after stage 3,
   because it runs the same package check. Two command rules and the shared
   instructions refer to it. Replace it or remove those references.

Instructions, rules and hooks cannot move at different times. The package check
covers all of them, so a partial move blocks Codex commands.

## Prepare

- [x] Add a switch to `home/.chezmoiignore` that skips `.codex` until a Mac
      opts in. A plain `chezmoi apply` cannot reach Codex before stage 3.
- [x] Remove `model_verbosity` and `model_reasoning_summary` from the shared
      settings. The Desktop app owns them.
- [x] Refuse to apply when a managed path is a symlink. chezmoi replaces links
      without asking.
- [ ] Add the seven Codex profiles, and compare them with the output of the
      existing policy generator.
- [x] Add `chezmoi` to the Brewfile.
- [x] Keep `~/.config` private. The `private_` prefix on its source folder stops
      chezmoi from opening it to other accounts.
- [ ] Before stage 3, replace or remove the Aikido command and the policy source
      setting in `config.toml`. Both point to the old package, and the Aikido
      script stops working after stage 3.
- [ ] Before stage 3 turns the hooks off, cover the commands that only the hooks
      catch. The rules miss `git branch --delete main` and
      `git push --force-with-lease` with an arbitrary commit. They only ask
      before `git branch -D main`, but forbid `git branch -d main`. Also check
      other argument orders, such as `git push -f origin topic` and
      `gh api ENDPOINT -X DELETE`.
- [ ] Before stage 3, update the shared instructions that rely on the installer,
      hooks or scripts: `rules/workflow-guardrails.md`, and `work-rules.md`,
      `managed-configuration.md`, `agents/08-release-and-change-control.md` and
      `agents/16-git-and-release.md` under `instructions`.
- [x] Keep one copy of the stage 1 and 2 files, in `home/`.
- [ ] Remove the original Codex files in stage 6. Until then, edit both copies.
      `scripts/check-source.py` fails if they differ in an unreviewed way.
- [ ] Run the full test suite, then merge the layout into `main`.
- [ ] Copy the backup of unpublished Dots commits to another drive.
- [ ] On each Mac, check that a recent system backup exists.

Merging the layout changes no Mac. The instruction updater only accepts
changes limited to Codex instructions, and it compares everything since its
last update. This layout is outside that limit, so the updater refuses it, and
will refuse later instruction changes too. Until stage 3, install those with
the existing [installation procedure](installation.md).

Install chezmoi and make its own clone of `main`. Neither command changes a
managed file. The clone keeps chezmoi away from working branches.

```bash
brew install chezmoi
chezmoi init https://github.com/jscraik/dots.git
```

## Stage 1: Homebrew and terminal

Preview, then apply:

```bash
chezmoi diff ~/.Brewfile ~/.config/ghostty ~/.config/zellij ~/.local/bin/env
```

<!-- stage1-switch -->
```bash
(
set -e
mkdir -p -m 700 ~/dots-cutover-backup
mkdir -m 700 ~/dots-cutover-backup/stage1
cp -p ~/.Brewfile ~/.config/ghostty/config ~/.config/zellij/config.kdl ~/.local/bin/env ~/dots-cutover-backup/stage1/
chezmoi apply ~/.Brewfile ~/.config/ghostty ~/.config/zellij ~/.local/bin/env
)
```

Check: `chezmoi diff` with the same files prints nothing, and a new terminal
window opens normally. This stage does not run Homebrew.

Undo:

<!-- stage1-undo -->
```bash
(
set -e
cp -p ~/dots-cutover-backup/stage1/.Brewfile ~/.Brewfile
cp -p ~/dots-cutover-backup/stage1/config ~/.config/ghostty/config
cp -p ~/dots-cutover-backup/stage1/config.kdl ~/.config/zellij/config.kdl
cp -p ~/dots-cutover-backup/stage1/env ~/.local/bin/env
)
```

## Stage 2: shell and mise

Preview with `chezmoi diff ~/.zshenv ~/.config/mise`, then apply:

<!-- stage2-switch -->
```bash
(
set -e
mkdir -p -m 700 ~/dots-cutover-backup
mkdir -m 700 ~/dots-cutover-backup/stage2
cp -p ~/.zshenv ~/dots-cutover-backup/stage2/
cp -Rp ~/.config/mise ~/dots-cutover-backup/stage2/
chezmoi apply ~/.zshenv ~/.config/mise
)
```

Then run `mise install` in a new terminal. It downloads the newer tool versions.
Do not run `mise prune` until this stage has settled, because undo needs the
old versions.

Check: `mise ls --missing` prints nothing, `git --version` and `gh auth status`
work, and Codex can still run a command.

Undo, then open a new terminal:

<!-- stage2-undo -->
```bash
(
set -e
mv ~/.config/mise ~/dots-cutover-backup/stage2/mise-after
cp -Rp ~/dots-cutover-backup/stage2/mise ~/.config/mise
cp -p ~/dots-cutover-backup/stage2/.zshenv ~/.zshenv
)
```

## Stage 3: Codex

Settle "Decide first" and finish "Prepare" before this stage. Quit the Codex
app and every Codex session. Run the commands in Terminal, not in Codex.

Stop the updater, so that it cannot write to Codex files. On a Mac where it is
already stopped, this only confirms it. Continue when it prints
`Updater stopped`:

```bash
(
set -e
job=gui/$(id -u)/com.jscraik.dots-instruction-updater
launchctl disable $job
if launchctl print $job >/dev/null 2>&1; then launchctl bootout $job; fi
if launchctl print $job >/dev/null 2>&1; then echo "Still running"; exit 1; fi
echo "Updater stopped"
)
```

Opt this Mac in to the Codex files. If the settings file already exists, this
stops: add `codex = true` under `[data]` by hand instead.

<!-- stage3-optin -->
```bash
(
set -eC
mkdir -p ~/.config/chezmoi
printf '[data]\ncodex = true\n' > ~/.config/chezmoi/chezmoi.toml
)
```

Then read `chezmoi diff ~/.codex` before you continue.

Park the old files and apply the new ones. The old folders are read-only, so
they need unlocking before they can move.

<!-- stage3-switch -->
```bash
(
set -e
b=~/dots-cutover-backup/stage3
mkdir -p -m 700 ~/dots-cutover-backup
mkdir -m 700 $b
cp -p ~/.codex/config.toml $b/
cp -p ~/.codex/*.config.toml $b/
cp -RpL ~/.codex/browser $b/browser-files
cp -RpL ~/.codex/pets $b/pets-files
chmod u+w ~/.codex/instructions ~/.codex/rules ~/.codex/model-catalogs
for f in hooks.json AGENTS.md instructions rules model-catalogs browser pets; do mv ~/.codex/$f $b/; done
cp -Rp $b/browser-files ~/.codex/browser
cp -Rp $b/pets-files ~/.codex/pets
chezmoi apply ~/.codex
)
```

Check:

- `chezmoi diff ~/.codex` prints nothing.
- `codex mcp list` loads, with the servers you expect turned on.
- In a new chat, Codex follows the shared instructions and runs a command.
- Your project trust and pets are still there.

Undo, with Codex closed:

<!-- stage3-undo -->
```bash
(
set -e
b=~/dots-cutover-backup/stage3
mkdir -m 700 $b/after
for f in AGENTS.md instructions rules model-catalogs browser pets config.toml; do mv ~/.codex/$f $b/after/; done
for f in hooks.json AGENTS.md instructions rules model-catalogs browser pets; do mv $b/$f ~/.codex/; done
cp -p $b/config.toml ~/.codex/config.toml
for f in $b/*.config.toml; do cp -pf $f ~/.codex/; done
chmod 500 ~/.codex/instructions ~/.codex/rules ~/.codex/model-catalogs
)
```

Then set `codex = false` in `~/.config/chezmoi/chezmoi.toml`, so that chezmoi
leaves the Codex files alone again.

Undo restores `config.toml` from before the switch. Settings that Codex saved
since then, such as new project trust, are in `$b/after/config.toml`.

Restart the updater only if you want it back:

```bash
launchctl enable gui/$(id -u)/com.jscraik.dots-instruction-updater
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jscraik.dots-instruction-updater.plist
```

## Stage 4: the other Macs

Repeat stages 1 to 3 on each Mac, one at a time. Before starting on a Mac:

- Look for Dots commits that exist only there, and back them up.
- Read the whole `chezmoi diff`. Its files may have drifted differently.
- Copy anything worth sharing into Dots before you apply.

## Stage 5: Claude

Choose the files to share, check them for private details, then add them with
the same preview, backup and apply steps.

## Stage 6: retire the installer

Start only when every Mac has used chezmoi without an undo for two weeks.

- Replace the sign-in helper that some MCP servers run from `~/.codex/scripts`.
- Remove the installer, its tests, its digest files and the updater.
- Review old packages and `config.toml` recovery folders before deleting them.
  They can contain private settings.

Undo: before this stage, use the undo steps above. After it, the installer
is available only from Git history and the old packages are gone.
