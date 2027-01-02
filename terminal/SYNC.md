# Ghostty, Zellij and zsh on macOS

Inspect first. Change only an authorised Mac. Use native zsh and keep a
working Terminal window open. Stop on errors, Rosetta or a prefix mismatch.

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

Check [Homebrew](https://brew.sh/) with `"$prefix/bin/brew" --prefix`.
If needed, run `eval "$("$prefix/bin/brew" shellenv)"`.
Install only missing tools with `brew install --cask ghostty` and
`brew install mise`. Respect existing locks. If Zellij has no global pin,
back up the mise config and locks before running
`"$prefix/bin/mise" -C "$HOME" use --global zellij@0.45.1`.

Inspect the [seven files](#files). Stop on symlinks, ownership conflicts or
another manager. Back up affected files privately with permissions and note
absent paths. Create missing directories. Merge in order, keeping local
settings and skipping matches. On failure use the open Terminal to undo
only this run's changes. Preserve newer edits.

## Verify

Run from the account home.

```zsh
(
  set -e
  export MISE_AUTO_INSTALL=0
  /Applications/Ghostty.app/Contents/MacOS/ghostty +validate-config
  for mode in -c -lc -ic -lic; do
    /bin/zsh "$mode" 'command -v brew mise zellij && brew --prefix && zellij --version'
  done
  /bin/zsh -lc 'zellij setup --check'
)
```

- In all four shells verify the native prefix, Zellij 0.45.1 and the active
  virtual environment's Python (`command -v python`) when applicable.
  Confirm Zellij reports the intended file as well defined.
  Compare Node and gh with mise if installed. Where Bun is pinned, check
  `command -v bun` and `bun --version` in each mode from home and after
  changing projects. Either the active mise binary or its shim is valid.
  Repeat with an active virtual environment to verify Python precedence.
- In Ghostty check the two-line prompt, font, Ctrl + grave quick terminal
  and split shortcuts. Leave macOS permission prompts to the user.
- Start Zellij manually. Check the compact Dracula layout. Press Ctrl + G
  twice to lock and unlock, then Alt + N to open a pane.

## Files

Use `ZDOTDIR` (default `$HOME`) for zsh files. Preserve a working
`.zprofile` → `.profile` → `~/.local/bin/env` chain without sourcing twice.
Keep Docker and Codex paths, certificates, integrations and gh workarounds local.

### ~/.local/bin/env

```sh
case "$(/usr/bin/uname -sm)" in
  'Darwin arm64') brew_bin=/opt/homebrew/bin ;;
  'Darwin x86_64') brew_bin=/usr/local/bin ;;
  *) return 1 ;;
esac
if [ -x "$brew_bin/brew" ] && [ "$(command -v brew)" != "$brew_bin/brew" ]; then
  PATH="$brew_bin${PATH:+:$PATH}"
fi
for d in "$HOME/.local/bin" "$HOME/.local/share/mise/shims"; do
  case ":${PATH:-}:" in
    *":$d:"*) ;;
    *) PATH="$d${PATH:+:$PATH}" ;;
  esac
done
unset d brew_bin
if [ -n "${VIRTUAL_ENV:-}" ]; then
  case "$PATH" in
    "$VIRTUAL_ENV/bin:"*) ;;
    *) PATH="$VIRTUAL_ENV/bin:$PATH" ;;
  esac
fi
export PATH
```

### ~/.profile

Keep this file POSIX-compatible. Use Corepack’s native cache location.
Before retiring a legacy `COREPACK_HOME` export, verify the required package
manager versions work offline without it. Preserve the old cache.

```sh
if [ -r "$HOME/.local/bin/env" ]; then
  . "$HOME/.local/bin/env"
fi
```

### ~/.zprofile

```zsh
[[ ! -r "$HOME/.profile" ]] || . "$HOME/.profile"
```

### ~/.zshenv

```zsh
# Reinsert shims after macOS has ordered the login PATH.
typeset -gU path
[[ ! -r "$HOME/.local/bin/env" ]] || path=("${(@)path:#$HOME/.local/share/mise/shims}")
if [[ ! -o login && -r "$HOME/.local/bin/env" ]]; then
  . "$HOME/.local/bin/env"
fi
```

### ~/.zshrc

```zsh
# Login and non-login shells already loaded the shared environment.
if command -v mise >/dev/null; then
  eval "$(mise activate --quiet zsh)"
fi
if [[ -n ${VIRTUAL_ENV:-} && -d "$VIRTUAL_ENV/bin" ]]; then
  path=("$VIRTUAL_ENV/bin" "${path[@]}")
fi
PROMPT=$'%F{cyan}%~%f\n%F{green}>%f '
```

### ~/.config/ghostty/config

Tested with Ghostty 1.4.0. Preserve intentional Application Support overrides.
Check `/Applications/Ghostty.app/Contents/MacOS/ghostty +list-fonts`.
If SF Mono is missing, use Menlo and report it. Do not install fonts.

```ini
window-theme = dark
theme = "Catppuccin Mocha"
palette-generate = true
window-colorspace = display-p3
background-opacity = 0.82
background-opacity-cells = true
background-blur = macos-glass-regular
minimum-contrast = 1.25
font-family = "SF Mono"
font-size = 14
font-thicken = true
adjust-cell-height = 1
cursor-style = bar
cursor-style-blink = true
cursor-click-to-move = true
cursor-opacity = 0.9
mouse-hide-while-typing = true
mouse-scroll-multiplier = precision:0.8,discrete:2
copy-on-select = true
clipboard-trim-trailing-spaces = true
window-padding-x = 10
window-padding-y = 8
window-padding-balance = true
window-save-state = always
window-inherit-working-directory = true
window-new-tab-position = current
window-step-resize = true
unfocused-split-opacity = 0.85
focus-follows-mouse = true
scrollback-limit = 25000000
quick-terminal-position = top
quick-terminal-screen = mouse
quick-terminal-autohide = true
quick-terminal-animation-duration = 0.15
command = /bin/zsh
shell-integration = detect
shell-integration-features = cursor,sudo,title,ssh-env,ssh-terminfo,path
working-directory = home
clipboard-paste-protection = true
clipboard-paste-bracketed-safe = true
confirm-close-surface = always
macos-auto-secure-input = true
macos-titlebar-style = transparent
macos-titlebar-proxy-icon = hidden
macos-option-as-alt = left
keybind = global:ctrl+grave_accent=toggle_quick_terminal
keybind = cmd+shift+comma=reload_config
keybind = cmd+shift+e=equalize_splits
keybind = cmd+shift+f=toggle_split_zoom
keybind = cmd+shift+left=previous_tab
keybind = cmd+shift+right=next_tab
```

### ~/.config/zellij/config.kdl

Keep existing keybindings. Fresh installs use built-ins, so shortcuts can differ.

```kdl
simplified_ui true
theme "dracula"
default_mode "normal"
default_layout "compact"
mouse_mode false
pane_frames false
copy_on_select false
support_kitty_keyboard_protocol false
show_startup_tips false
show_release_notes false
```
