# Sync workstation files on a Mac

Use a clean Dots checkout at the revision you selected. These steps install
regular files for Homebrew, mise, Ghostty, Zellij and the shared shell
environment. Start in the checkout root, using a native Terminal on the target.

## Preview

```sh
git rev-parse HEAD
git status --short
uname -m
git diff --exit-code HEAD -- home
dots_preview=$(mktemp -d /private/tmp/dots-workstation.XXXXXXXX)
python3 -B scripts/stage-home.py --target-home "$dots_preview"
```

Continue when those workstation inputs match the reviewed commit. Review the files below and any
target-local overrides in `~/.config/mise/conf.d/`. The manifest and lockfile
belong together with the referenced dependency files in
`home/private_dot_config/mise/dot_mise/locks/`.
Start with a fresh preview so it contains only the reviewed files.
Keep the checkout separate from the installed files.

## Copy and verify

Before copying mise files, run `"$(brew --prefix)/bin/mise" --version`
and `"$(brew --prefix)/bin/mise" install --help`. Use the tested 2026.12.6
release or a compatible v5 reader with `--locked`. If the current version
is older, upgrade mise with `brew upgrade mise` and check again first.

Run in the same shell. Set `component` to `brew`, `mise` or `terminal`.
Review the dry-run output before the apply block.
Existing destination parent directories should be physical directories
owned by your account. Resolve unexpected directory symlinks first.

```sh
cd "$dots_preview"
component=mise
case "$component" in
  brew) dots_files=(.Brewfile) ;;
  mise)
    dots_files=(.config/mise/config.toml .config/mise/mise.lock)
    dots_files+=(.config/mise/.mise/locks/*/*/*)
    ;;
  terminal)
    dots_files=(.config/ghostty/config .config/zellij/config.kdl .local/bin/env)
    if [ ! -e "$HOME/.zshenv" ] && [ ! -L "$HOME/.zshenv" ]; then
      dots_files+=(.zshenv)
    fi
    ;;
esac
/usr/bin/rsync -nRtci --no-implied-dirs "${dots_files[@]}" "$HOME/"
```

When the dry run has no differences, skip the copy and run the component check
below. Otherwise save existing files and links before installing. Keep the backup path for
recovery. The list in the backup identifies which paths existed before sync.

```sh
(
  set -e
  dots_backup=$(mktemp -d "$HOME/.dots-workstation-backup.XXXXXXXX")
  printf 'Backup: %s\n' "$dots_backup"
  : > "$dots_backup/absent"
  for item in "${dots_files[@]}"; do
    if [ -e "$HOME/$item" ] || [ -L "$HOME/$item" ]; then
      if [ "$item" = .zshenv ]; then
        printf 'Startup file appeared since preview. Repeat the dry run.\n' >&2
        exit 1
      fi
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

Repeat the dry run to check for outstanding copies. The backup variable
expires when the subshell exits. For recovery, paste the full path printed
after `Backup:` at the prompt and inspect the archive.

```sh
printf 'Backup directory: '
IFS= read -r dots_backup
tar -tvf "$dots_backup/before.tar"
```

Restore the affected entries from that archive after checking for newer edits.
For each path in `absent`, move the new file into the backup directory
only after comparing it with the staged source. Preserve any later edits or
unexpected links for manual review. Verify each original path is restored
and each previously absent path is absent again.

If ZDOTDIR points outside your home, review the active startup directory
before syncing the terminal component. Back up an existing startup file
and any link target before manually merging the staged source line.
Preserve existing customisations and protected tool paths.

The terminal step installs and verifies the staged `.zshenv` when no file or
link exists. It loads `~/.local/bin/env`, except in login shells, where macOS
would then put system tools before mise. On an existing account, review how
that file is sourced and preserve the order of any protected tool paths.

After copying, check that login shells load it from `.zprofile`:

```sh
env -i HOME="$HOME" ZDOTDIR="${ZDOTDIR:-$HOME}" PATH=/usr/bin:/bin \
  zsh -lfxc '. "$ZDOTDIR/.zprofile"' 2>&1 |
  grep -qF "+$HOME/.local/bin/env:" && echo "Login shells load it"
```

If this prints nothing, as on a new account, add this line to the end of
`${ZDOTDIR:-$HOME}/.zprofile` and check again:

```sh
. "$HOME/.local/bin/env"
```

Check `brew --prefix` and `command -v mise` in a new native shell.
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
If GitHub CLI asks you to sign in, use `gh auth login` on that Mac and rerun
the extension task. Never copy the sign-in state between machines.

chezmoi keeps Semgrep 1.161.0 and CairoSVG 2.9.1 on Macs that already have
them. It lists them in `~/.config/mise/conf.d/existing-tools.local.toml`, and
mise records them in that Mac's own `mise.local.lock`. An older
`existing-tools.toml` puts them in the shared lock instead. With mise
2026.12.13 or newer, run this before `install --locked`. It keeps the old file
as a backup that mise ignores, then creates the local lock. It does nothing on
a Mac with neither file:

```sh
dots_old="$HOME/.config/mise/conf.d/existing-tools.toml"
dots_tools="$HOME/.config/mise/conf.d/existing-tools.local.toml"
[ ! -f "$dots_old" ] || [ -f "$dots_tools" ] || cp "$dots_old" "$dots_tools"
[ ! -f "$dots_old" ] || mv "$dots_old" "$dots_old.backup"
[ ! -f "$dots_tools" ] || "$(brew --prefix)/bin/mise" -C "$HOME" lock --global \
  $(sed -n 's/^"*\([^" ]*\)"* = .*/\1/p' "$dots_tools")
```

```sh
dots_mise="$(brew --prefix)/bin/mise"
"$dots_mise" -C "$HOME" install --locked
"$dots_mise" -C "$HOME" ls --current --missing
"$dots_mise" -C "$HOME" current node
"$dots_mise" -C "$HOME" exec -- node --version
"$dots_mise" -C "$HOME" run dots-check-tools
"$dots_mise" -C "$HOME" run dots-gh-stack
cmp "$dots_preview/.config/mise/mise.lock" "$HOME/.config/mise/mise.lock"
```

The tool check runs ts-node outside a project, opens SQLite in memory,
installs Puppeteer's matching headless shell and renders a disposable
Mermaid graph to SVG. Only Agentation's locked `better-sqlite3` can
run its install script.

If Portless was running during an upgrade, finish active work, stop the old
proxy and start it again with the updated binary and the same intended
settings. Verify the running listener is local unless you explicitly selected
LAN access. Checking the new CLI version alone misses an older running proxy.

The task uses mise's GitHub CLI to install `github/gh-stack` at the reviewed
release if missing. It checks the source, version and `gh stack --help`.
If a different extension or version owns `stack`, review `gh extension list`
before replacing it. Keep its pin in the task because GitHub CLI manages
extensions separately from the mise tool lock.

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

**Updates.** Repeat this guide on each Mac after reviewing a new Dots
revision. The locked mise install and Homebrew's `--no-upgrade` do not
refresh the tracked files. Review changes to `config.toml`,
`mise.lock` and `dot_mise/locks/` in `home/private_dot_config/mise` together. Use mise
2026.12.6 or a compatible v5 reader. Installing Python dependency locks
requires uv 0.12.10 or newer. To regenerate ts-node's TypeScript 5.9.3 peer independently
of the TypeScript 7 CLI, run `mise lock --bump npm:ts-node --minimum-release-age 2025-12-20`
in the maintenance copy and rerun the tool check.

Local Semgrep and CairoSVG are temporarily omitted pending upstream
dependency fixes. Hosted scanning continues. Leave existing local
installations intact and avoid running a blanket prune during sync.
Review changes to package selection in `home/dot_Brewfile`
separately from upgrading installed packages. If a dependency fails a
publisher trust check, keep the last verified pins and investigate the
release before changing them.

**Terminals.** Open a new Ghostty window and run `zellij --version`, then
start Zellij and try the configured unlock binding (`Ctrl g`). Run
`node --version` from the account home and compare it with the mise check.
For rollback, retain the current reviewed revision and the last verified
predecessor. Keep the migration archive for any displaced files until the
new revision passes. Package and app updates have their own recovery steps.

For Codex, follow the [ChatGPT Desktop setup and hook check](../codex/SYNC.md).
