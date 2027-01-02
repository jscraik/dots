# Homebrew on macOS

Set up Homebrew first, then mise, terminal and Codex.
Inspect first. Change only an authorised Mac. Use one native zsh session.
Stop on errors, Rosetta or a prefix mismatch.

```zsh
dots_native() {
  case "$(/usr/bin/uname -sm)" in
    'Darwin arm64') prefix=/opt/homebrew; platform=macos-arm64 ;;
    'Darwin x86_64')
      local translated
      translated=$(/usr/sbin/sysctl -in sysctl.proc_translated) || return 1
      [[ -z $translated || $translated == 0 ]] || return 1
      prefix=/usr/local; platform=macos-x64 ;;
    *) return 1 ;;
  esac
  print -r -- "$platform $prefix"
}
dots_native
```

## Prepare Homebrew

Check `xcode-select -p`. If missing, run `xcode-select --install` and wait.
If brew is missing, check both prefixes before [installing Homebrew](https://brew.sh/).
On [Tier 3 Intel Macs](https://docs.brew.sh/Support-Tiers), confirm support first.
Use the [shell installer](https://docs.brew.sh/Installation) and expect
source builds. The package installer is ARM-only. Leave admin prompts to the user.

```zsh
[[ $("$prefix/bin/brew" --prefix) == "$prefix" ]] &&
  eval "$("$prefix/bin/brew" shellenv)" &&
  [[ $(brew --prefix) == "$prefix" ]] && brew list --formula --versions
```

Follow the installer's login PATH instructions once if needed.

## OpenAI CLI

Check `brew tap`. If `openai/tools` is missing and authorised, run `brew tap openai/tools`.
Verify the origin `https://github.com/openai/homebrew-tools` and review
`$(brew --repo openai/tools)/Casks/openai.rb`. If trust is required,
get local approval for `brew trust --cask openai/tools/openai` only.
If pending, omit the cask and report it. Otherwise check
`brew info --cask openai/tools/openai`. This CLI is separate from Desktop.

## Brewfile

Save the block as `Brewfile` in a new private temporary directory.
Keep the user's Brewfile and existing packages. Do not run chezmoi or copy credentials.

```ruby
brew "poppler"
brew "tesseract"
brew "tesseract-lang"
brew "ocrmypdf"
brew "unpaper"
brew "qpdf"
brew "ghostscript"
brew "imagemagick"
brew "pandoc"
brew "chezmoi"
brew "mise"
cask "ghostty"
brew "mole"
brew "doctl"
brew "infisical"
brew "mosh"
brew "circleci"
cask "openai/tools/openai"
brew "gitleaks"
brew "ghidra" if Hardware::CPU.arm?
cask "mitmproxy" if Hardware::CPU.arm?
```

With OpenAI, expect 21 entries on Apple silicon and 19 on Intel.
Intel skips the ARM-only [mitmproxy cask](https://formulae.brew.sh/cask/mitmproxy)
and [Ghidra](https://formulae.brew.sh/formula/ghidra), whose [Gradle](https://formulae.brew.sh/formula/gradle)
build needs [ARM-only OpenJDK](https://formulae.brew.sh/formula/openjdk).

Append only requested extras. Manage stable `op` separately from `op-beta`.

```ruby
brew "coreutils"
brew "git-lfs"
brew "github-mcp-server"
brew "gtksourceview3"
brew "mkcert"
cask "1password-cli"
cask "font-source-code-pro"
```

## Install and verify

Record versions of selected installed casks with `brew list --cask --versions NAME`.
An unrelated untrusted cask can break an unfiltered version check.
In the temporary directory run `brew bundle check --file=./Brewfile --no-upgrade --verbose`.
Skip installation on success. For missing packages only, review the list
and run `brew bundle install --file=./Brewfile --no-upgrade` once.

```zsh
(
  set -e
  brew bundle check --file=./Brewfile --no-upgrade
  brew --prefix
  brew list --formula --versions
  casks=($(brew bundle list --cask --file=./Brewfile))
  brew list --cask --versions "${casks[@]}"
  mise --version
)
```

Confirm the native prefix and compare versions. Dependencies can change.
If included, test `openai --version` even when Bundle passes.
Never undo a failure with cleanup or by removing existing packages.

## Stable 1Password CLI

If selected, check `"$prefix/bin/op" --version` and `type -a op`. On Intel,
Homebrew already uses `/usr/local/bin/op`. Never link that path to itself.
On a fresh Apple silicon Mac, use `/opt/homebrew/bin/op` directly.

For an authorised Apple silicon upgrade where callers need `/usr/local/bin/op`:

1. Check which package owns each path. If the old path already links to
   `/opt/homebrew/bin/op`, skip to verification. Stop for an unexpected link,
   a managed installation or a caller that requires the old version.
2. Verify both executables with `codesign --verify --strict` and check their
   versions. Privately archive the standalone file with its ownership and
   permissions. Restore it in isolation, compare it with `cmp` and verify its
   signature and version before replacing it.
3. With administrator approval, create a temporary link in `/usr/local/bin`
   targeting `/opt/homebrew/bin/op`. Recheck the original against the backup,
   then rename the link over the standalone file. Avoid versioned Caskroom
   targets so Homebrew can update the CLI.
4. Check `readlink /usr/local/bin/op` and compare `op --version` with
   `/opt/homebrew/bin/op --version` in fresh terminals and Codex sessions.
   Leave vault access, sign-in, SSH settings and `op-beta` alone.
5. If verification fails, confirm the link still matches this change.
   Restore the verified backup with its original owner and mode using an
   administrator-approved rename, then check the previous version.
