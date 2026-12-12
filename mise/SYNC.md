# Sync workstation files on a Mac

Use a clean Dots checkout at the revision you selected. These steps install
regular files for Homebrew, mise, Ghostty, Zellij and the shared shell
environment. Start in the checkout root, using a native Terminal on the target.

## Preview

```sh
git rev-parse HEAD
git status --short
uname -m
git diff --exit-code HEAD -- Brewfile mise/config.toml mise/mise.lock terminal
dots_preview=$(mktemp -d /private/tmp/dots-workstation.XXXXXXXX)
python3 -B scripts/stage-home.py --target-home "$dots_preview"
```

Continue when those workstation inputs match the reviewed commit. Review the files below and any
target-local overrides in `~/.config/mise/conf.d/`. The manifest and lockfile
belong together. Keep the checkout separate from the installed files.

## Copy and verify

Run in the same shell. Review the dry-run output before the apply block.
Existing destination parent directories should be physical directories
owned by your account. Resolve unexpected directory symlinks first.

```sh
cd "$dots_preview"
component=mise
case "$component" in
  brew) dots_files=(.Brewfile) ;;
  mise) dots_files=(.config/mise/config.toml .config/mise/mise.lock) ;;
  terminal) dots_files=(.config/ghostty/config .config/zellij/config.kdl .local/bin/env) ;;
esac
/usr/bin/rsync -nRtci --no-implied-dirs "${dots_files[@]}" "$HOME/"
```

When the dry run has no differences, skip the copy and run the component check
below. Otherwise save existing files and links before installing. Keep the backup path for
recovery. The list in the backup identifies which paths existed before sync.

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:cd5924a670eaaa3a70083406e05b63baa898aca8fca9e1bf8f92f19d3a94bcde -->

```sh
dots_backup=$(mktemp -d "$HOME/.dots-workstation-backup.XXXXXXXX")
(
  set -e
  : "${dots_backup:?Backup directory was not created}"
  printf 'Backup: %s\n' "$dots_backup"
  : > "$dots_backup/absent"
  for item in "${dots_files[@]}"; do
    if [ -e "$HOME/$item" ] || [ -L "$HOME/$item" ]; then
      printf '%s\n' "$item"
    else
      printf '%s\n' "$item" >> "$dots_backup/absent"
    fi
  done > "$dots_backup/existing"
  tar -cf "$dots_backup/before.tar" -C "$HOME" -T "$dots_backup/existing"
  /usr/bin/rsync -Rtci --no-implied-dirs "${dots_files[@]}" "$HOME/"
  for item in "${dots_files[@]}"; do
    test -f "$HOME/$item" && test ! -L "$HOME/$item" && cmp "$item" "$HOME/$item" || exit 1
  done
)
```

Repeat the dry run to check for outstanding copies. For recovery, inspect
`tar -tvf "$dots_backup/before.tar"` in the same shell. In a new shell, first
reassign `dots_backup` to the printed backup directory. Restore the affected
entries from that archive after checking for newer edits. For each path in
`absent`, move the new file into the backup directory only after comparing it
with the staged source. Preserve any later edits or unexpected links for manual
review. Verify each original path is restored and each previously absent path
is absent again.

After syncing the terminal component, install the staged `.zshenv` if no
startup file or link exists. These commands assume `ZDOTDIR` is unset or is
`$HOME`; otherwise review and use the active zsh startup directory instead.

```sh
if [ ! -e "$HOME/.zshenv" ] && [ ! -L "$HOME/.zshenv" ]; then
  cp -p "$dots_preview/.zshenv" "$HOME/.zshenv"
else
  printf '%s\n' 'Existing .zshenv: follow the backup and merge steps below.'
fi
```

If `.zshenv` already exists, back it up before editing it:

```sh
dots_zsh_backup=$(mktemp -d "$HOME/.dots-zshenv-backup.XXXXXXXX")
(
  set -e
  : "${dots_zsh_backup:?Backup directory was not created}"
  tar -cf "$dots_zsh_backup/before.tar" -C "$HOME" .zshenv
  tar -tvf "$dots_zsh_backup/before.tar"
)
```

Proceed only after the archive is created and lists `.zshenv`. For a link,
review and back up its target too before editing it. Keep existing startup
customisations and merge the source line from the staged `.zshenv` into the
active file if it is not already present:

```sh
[ -r "$HOME/.local/bin/env" ] && . "$HOME/.local/bin/env"
```

Review the source order and preserve protected tool paths.

Check `brew --prefix` and `command -v mise` in a new native shell.

<!-- /coderabbit-ai-generated:v1 -->
The native Homebrew prefix is `/usr/local` on Intel and `/opt/homebrew`
on Apple silicon. Use a native shell and verify `brew --prefix` first.

## Install and check the selected component

**Homebrew.** Run these with the installed file. Bundle installs missing
packages, including mise and Ghostty. Existing packages keep their installed
versions during this sync.

```sh
brew bundle install --file="$HOME/.Brewfile" --no-upgrade
brew bundle check --file="$HOME/.Brewfile" --no-upgrade
```

**mise.** Use the native Homebrew mise outside a project so an unrelated
project toolchain cannot select the versions. Review any trust prompt for the
installed manifest. The optional 1Password beta tool is selected on Apple
silicon. Each Mac keeps its own 1Password integration and credential pipe.

```sh
dots_mise="$(brew --prefix)/bin/mise"
"$dots_mise" -C "$HOME" install --locked
"$dots_mise" -C "$HOME" ls --current --missing
"$dots_mise" -C "$HOME" current node
"$dots_mise" -C "$HOME" exec -- node --version
cmp "$dots_preview/.config/mise/mise.lock" "$HOME/.config/mise/mise.lock"
```

Expect an empty missing-tool list and the same Node version as the reviewed
manifest. A missing platform artifact, a different effective version, or a
modified lockfile leaves this Mac pending. Check `mise config ls`, startup
files, and the executable selected by a fresh login shell before retrying.

When migrating an existing Mac, also check `mise ls --installed npm:@openai/codex`.
Removing the pin from the manifest can leave a standalone installation and an
inactive `codex` shim on PATH. For each obsolete version, save the directory
reported by `mise where npm:@openai/codex@VERSION` in the private rollback
backup, run `mise uninstall npm:@openai/codex@VERSION`, then `mise reshim`.
Check the installed list again. Launch Codex from ChatGPT Desktop.

**Terminals.** Open a new Ghostty window and run `zellij --version`, then
start Zellij and try the configured unlock binding (`Ctrl g`). Run
`node --version` from the account home and compare it with the mise check.
For rollback, retain the current reviewed revision and the last verified
predecessor. Keep the migration archive for any displaced files until the
new revision passes. Package and app updates have their own recovery steps.

For Codex, follow the [ChatGPT Desktop setup and hook check](../codex/SYNC.md).
