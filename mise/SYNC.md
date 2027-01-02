# mise on macOS

Inspect first. Change only an authorised Mac. Use a dedicated native zsh
session. Stop on errors, Rosetta or a prefix mismatch.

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

## Prepare

Check `xcode-select -p` for Cargo builds and `"$prefix/bin/brew" --prefix`
for [Homebrew](https://brew.sh/). If mise is missing, run
`"$prefix/bin/brew" install mise`. Use 2026.12.13 or a compatible v5 lock reader.

```zsh
export MISE_AUTO_INSTALL=0
m="$prefix/bin/mise"
"$m" --version
"$m" -C "$HOME" config ls
"$m" -C "$HOME" ls --current
"$m" -C "$HOME" ls --current --missing
```

Stop on symlinks, ownership conflicts or another manager. Privately back up
changed files in `~/.config/mise` with permissions, including `mise.lock`,
`mise.local.lock` and `locks/` or `.mise/locks/`. Note absent paths.

Merge the [tool pins](#tool-pins) into `~/.config/mise/config.toml`.
Check order even when versions match. Put GitBook and cf before Node to prevent
a global npm executable from shadowing the pin. Use Ruby’s bundled Bundler.
On upgrades, retire the old shared `gem:bundler` 2.4.19 pin only after
confirming its origin and testing the bundled version. Leave the installed
gem and project-specific requirements intact.

Use project dependencies for React Native tooling and DialKit. On upgrades,
check for scripts or workflows that rely on the old global pins
`npm:react-native-cli` 2.0.1 and `npm:dialkit` 2.0.2. If unused and inherited
from this setup, retire those pins and their matching shared lock entries.
Keep installed copies and dependency lock directories for recovery.

Skip the 1Password CLI beta on fresh Macs. Preserve stable `op` and existing
1Password settings. For an Apple silicon upgrade with the old shared
`http:op-beta` 2.38.1-beta.01 pin, proceed only if retirement is authorised.

1. Stop if a project needs the mise copy or other versions are installed.
   Check callers and verify the approved standalone copy with
   `/usr/local/bin/op-beta --version`. Stop if it is missing or incompatible.
2. Archive the mise `installs/http-op-beta` directory and `shims/op-beta` link
   with the configuration backup. Restore privately, compare hashes and links,
   and run the restored beta with `--version` before removing anything.
3. Remove only the old pin, its shared lock entry, the verified mise copy
   and its shim.
4. In a fresh shell, check that `command -v op-beta` returns
   `/usr/local/bin/op-beta`, its version matches step 1 and `op` is unchanged.
   Use version checks only. If routing fails, restore the archived entries
   and revert just these configuration changes.

Skip matches. Keep tasks, local overrides and project versions.
Never copy caches. Copy installs or shims only for private backup and
restoration on the same Mac.

## Lock dependencies

Keep a current lock. Check it with
`"$m" -C "$HOME" lock --global --platform "$platform" --check`.
Investigate unexpected changes and [local overrides](#optional-local-settings) separately.

Only for a missing lock or reviewed pin change, preview the platform and
versions, then repeat without `--dry-run` after review.

```zsh
"$m" -C "$HOME" lock --global --platform "$platform" --dry-run
```

On upgrades check `"$m" -C "$HOME" which eza`. A stale `asdf:eza` lock can
hide an installed `vfox:jdx/vfox-eza` executable. If they disagree, preview
a targeted refresh with `"$m" -C "$HOME" lock --global --platform "$platform" --dry-run eza`.
Preserve both architectures for a shared lock by using
`--platform macos-arm64,macos-x64`. Verify the backend and checksums in a
test copy before updating the live lock.

Check `npm-ts-node/10.9.2/aube-lock.yaml` in the referenced lock directory.
TypeScript 7 crashed ts-node. If its `typescript@5.9.3` peer is
missing, run once and recheck. Only ts-node's lock and parent entry should
change. Keep the standalone CLI at 7.0.2.

```zsh
"$m" -C "$HOME" lock --global --platform "$platform" --bump npm:ts-node --minimum-release-age 2025-12-20
```

## Install and verify

```zsh
(
  set -e
  "$m" -C "$HOME" lock --global --platform "$platform" --check
  "$m" -C "$HOME" install --locked
  "$m" -C "$HOME" reshim
  "$m" -C "$HOME" ls --current --missing
  "$m" -C "$HOME" exec -- node --version
  "$m" -C "$HOME" exec -- python --version
  "$m" -C "$HOME" exec -- gitbook --version
  "$m" -C "$HOME" exec -- bundle --version
  "$m" -C "$HOME" exec -- eza --version
  "$m" -C "$HOME" exec -- zellij --version
  "$m" -C "$HOME" exec -- tsc --version
  "$m" -C "$HOME" exec -- ts-node --skip-project --compiler-options '{"module":"CommonJS"}' -e 'const n: number = 42; console.log(n)'
)
```

Verify all pins with `"$m" -C "$HOME" ls --current`. Require no missing
tools, unchanged locks and `42` from ts-node. Verify GitBook 0.32.8,
Bundler 2.5.3 and eza 0.23.5 in a fresh terminal too. Expect no commands for the
libraries `agentation` and `beautiful-mermaid`.

If interrupted, check disk space and rerun this block. Never prune.
To roll back, restore only this run's changes, preserve newer edits and reshim.

## Cloudflare CLI and Beautiful Mermaid

Check both `cf --version` and `cloudflare --version` in a fresh shell at
home and in RockitHub. Both should return 1.2.0 from the same mise build.
Keep Wrangler and cloudflared separate. Beautiful Mermaid 1.1.3 is a library.
Preserve any existing custom launcher and its module override.

On upgrades, check for a Node-global cf package and its two executable
links, plain mise installs and callers that need exact version paths.
Before retiring authorised duplicates, archive those directories and links.
Restore privately, compare file hashes, modes and link targets, then run
both restored CLI names and render a sample with the restored library.

If a project pin or launcher needs the plain path, move the verified old
copy aside and use `"$m" link npm:cf@1.2.0 "$cf_build"` or
`"$m" link npm:beautiful-mermaid@1.1.3 "$mermaid_build"` as needed.
Set each variable to the absolute physical directory of that Mac’s matching
locked build. Verify the package version first. Never link to a floating
alias. Recheck links after lock updates.

With the Node-global duplicate and its links set aside, repeat the version
checks, RockitHub’s cloud and prototype dry runs and any custom launcher's
SVG and ASCII checks. Remove only verified duplicates after these pass.
On failure, undo only new links and restore the saved paths and configuration.

## Optional local settings

- Preserve existing Bun 1.4.3 and Semgrep 1.161.0 pins in `conf.d/*.local.toml`.
  Skip both on fresh Macs. Where Bun is pinned, compare `bun --version`
  and `"$m" -C "$HOME" exec -- bun --version` from the account home.
  Keep the native mise shim. Avoid a second `~/.local/bin/bun` link.
  Before retiring an existing link, check absolute callers and jobs with
  restricted PATHs and back up the link itself.
  If an existing Bun pin lacks its local lock entry, preview
  `"$m" -C "$HOME" lock --global --local --platform "$platform" --dry-run bun`.
  With approval repeat without `--dry-run` and verify Semgrep is unchanged.
- For a requested gh-stack, check `"$m" -C "$HOME" exec -- gh extension list`.
  Only if absent, sign in locally and run
  `"$m" -C "$HOME" exec -- gh extension install github/gh-stack --pin v0.3.0`.
  Verify `"$m" -C "$HOME" exec -- gh stack --help`. Leave other versions alone.

## Tool pins

Expect 63 shared tools on both architectures. Keep fd 10.3.0 for Intel.

```toml
[tools]
"npm:@gitbook/cli" = "0.32.8"
"npm:cf" = "1.2.0"
node = "25.9.0"
python = "3.14.4"
rust = "1.99.0"
ruby = "3.3.0"
pnpm = "10.33.2"
uv = "0.13.15"
go = "1.26.4"
biome = "2.5.15"
vale = "3.15.1"
betterleaks = "1.9.0"
ruff = "0.17.7"
golangci-lint = "2.12.2"
fzf = "0.74.4"
ripgrep = "15.1.0"
bat = "0.26.1"
eza = "0.23.5"
zoxide = "0.10.0"
fd = "10.3.0"
jq = "1.8.2"
gh = "2.102.0"
ffmpeg = "9.0.2"
yt-dlp = { version = "2026.08.19", rename_exe = "yt-dlp" }
yazi = "26.9.1"
tree-sitter = "0.26.9"
trivy = "0.70.0"
cosign = "3.0.6"
cloudflared = "2026.3.0"
sccache = "0.18.0"
starship = "1.26.0"
"npm:typescript" = "7.0.2"
"npm:ts-node" = "10.9.2"
"npm:vite" = "8.3.7"
"npm:vitest" = "4.1.5"
"npm:create-vite" = "9.2.1"
"npm:@tauri-apps/cli" = "2.12.1"
"npm:storybook" = "10.6.2"
"npm:@argos-ci/cli" = "4.2.0"
"npm:beautiful-mermaid" = "1.1.3"
"npm:semver" = "7.8.6"
"npm:wrangler" = "4.84.1"
"npm:markdownlint-cli2" = "0.22.1"
"npm:next" = "16.4.5"
"npm:eslint" = "10.2.1"
"npm:agent-react-devtools" = "0.5.0"
"npm:portless" = "0.15.4"
"npm:playwright" = "1.63.0"
"cargo:prek" = "0.3.10"
"cargo:lychee" = "0.24.2"
"npm:agent-browser" = "0.26.0"
"npm:agentation" = "3.0.2"
"npm:agentation-mcp" = { version = "1.2.0", allow_builds = ["better-sqlite3"] }
"npm:ctx7" = "0.4.2"
"npm:@mermaid-js/mermaid-cli" = "11.12.0"
"npm:@brainwav/wsearch-cli" = "0.1.9"
yq = "4.54.1"
"cargo:taplo-cli" = "0.10.0"
"npm:@brainwav/rsearch" = "0.1.6"
zellij = "0.45.1"
"npm:@brainwav/diagram" = "1.1.0"
xcodegen = "2.46.0"
xcbeautify = "3.2.1"

[settings.ruby]
compile = false
```
