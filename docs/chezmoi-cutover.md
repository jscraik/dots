# chezmoi cutover plan

Status: draft. Nothing here has been applied to a live Mac.

This plan replaces the Dots installer with chezmoi, one group of files at a
time. Each stage needs its own go-ahead. Do one Mac first, use it for a few
days, then do the next.

## Rules

- Each file has one owner. The installer and chezmoi never manage the same file.
- Run `chezmoi diff --recursive` before every `chezmoi apply`, and name the
  files. Without `--recursive`, changes inside a folder are not shown.
- Move the Codex files in one go. The installed hooks compare the Codex
  folders with the old package. If one folder changes, they refuse every command.
- Keep the old package and backups until every Mac has finished.
- Keep one short record per stage: Mac, stage, revision, backup, clean diff and
  a working check.
- Paste each block whole. A block stops at its first error. A switch block also
  stops if its backup already exists, so it cannot overwrite a good one.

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

- [x] Refuse to apply when a managed path is a symlink. chezmoi replaces links
      without asking.
- [x] Add `chezmoi` to the Brewfile.
- [x] Keep `~/.config` private. The `private_` prefix on its source folder stops
      chezmoi from opening it to other accounts.
- [x] Keep one copy of the stage 1 and 2 files, in `home/`.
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
chezmoi diff --recursive ~/.Brewfile ~/.config/ghostty ~/.config/zellij ~/.local/bin/env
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

Check: the same preview command prints nothing, and a new terminal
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

Login shells need `~/.profile` to load `~/.local/bin/env`, and `~/.zprofile` to
load `~/.profile`. chezmoi does not manage those two files, so the block below
checks them in a login shell and stops before changing anything if they do not
load it. This stage also updates `~/.local/bin/env`, for Macs that finished stage
1 with an older copy.

Preview, then apply:

```bash
chezmoi diff --recursive ~/.zshenv ~/.local/bin/env ~/.config/mise
```

<!-- stage2-switch -->
```bash
(
set -e
# Only ~/.local/bin/env sets COREPACK_HOME, so this shows that it loaded.
env -i HOME="$HOME" PATH=/usr/bin:/bin zsh -lfc '. ~/.zprofile; [[ -n $COREPACK_HOME ]]' || {
  echo "Load ~/.local/bin/env from ~/.profile, and ~/.profile from ~/.zprofile" >&2
  exit 1
}
python_paths() {
  zsh -lc 'command -v python3'
  env -i HOME="$HOME" PATH=/usr/bin:/bin:/usr/sbin:/sbin zsh -lc 'command -v python3'
}
mkdir -p -m 700 ~/dots-cutover-backup
mkdir -m 700 ~/dots-cutover-backup/stage2
cp -p ~/.zshenv ~/.local/bin/env ~/dots-cutover-backup/stage2/
cp -Rp ~/.config/mise ~/dots-cutover-backup/stage2/
python_paths > ~/dots-cutover-backup/stage2/python-paths
chezmoi apply ~/.zshenv ~/.local/bin/env ~/.config/mise
)
```

Then run `mise install` in a new terminal. It downloads the newer tool versions.
Do not run `mise prune` until this stage has settled, because undo needs the
old versions.

Check: `mise ls --missing` prints nothing, `git --version` and `gh auth status`
work, and Codex can still run a command. This prints nothing if login shells
still find the same Python as before:

<!-- stage2-check -->
```bash
(
python_paths() {
  zsh -lc 'command -v python3'
  env -i HOME="$HOME" PATH=/usr/bin:/bin:/usr/sbin:/sbin zsh -lc 'command -v python3'
}
python_paths | diff ~/dots-cutover-backup/stage2/python-paths -
)
```

Undo, then open a new terminal:

<!-- stage2-undo -->
```bash
(
set -e
mv ~/.config/mise ~/dots-cutover-backup/stage2/mise-after
cp -Rp ~/dots-cutover-backup/stage2/mise ~/.config/mise
cp -p ~/dots-cutover-backup/stage2/.zshenv ~/.zshenv
cp -p ~/dots-cutover-backup/stage2/env ~/.local/bin/env
)
```

## Stage 3: Codex

The layout does not include Codex yet, so stages 1 and 2 cannot change it. A
[draft of the files and steps](https://github.com/jscraik/dots/blob/c95fb58cc194529e6a3870f73207b792d09f7e89/docs/chezmoi-cutover.md#stage-3-codex)
is saved for this stage. Settle "Decide first" before adding it, then:

- Add the seven Codex profiles, and compare them with the output of the
  existing policy generator.
- Replace or remove the Aikido command and the policy source setting in
  `config.toml`. Both point to the old package.
- Cover the commands that only the hooks catch. The rules miss
  `git branch --delete main`, `git push -f origin topic`,
  `gh api ENDPOINT -X DELETE` and `git push --force-with-lease` with an
  arbitrary commit.
- Update the shared instructions that rely on the installer, hooks or scripts.

## Stage 4: the other Macs

Repeat stages 1 to 3 on each Mac, one at a time. Before starting on a Mac:

- Look for Dots commits that exist only there, and back them up.
- Read the whole `chezmoi diff --recursive`. Its files may have drifted differently.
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
