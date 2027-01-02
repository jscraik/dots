# Dots

Dots is a set of four guides for setting up a Mac or checking an existing
development environment. The guides include the configuration to merge and
the checks to run. You can follow them without cloning this repository.

## Choose a guide

For a new Mac, work through the guides in order. For an existing Mac, open
the guide for the part you want to check and review its prerequisites.

1. [Homebrew](homebrew/SYNC.md) — Check the native Homebrew prefix and
   use a temporary Brewfile to identify missing packages.
2. [mise](mise/SYNC.md) — Merge tool versions, check the platform lock
   and verify the installed runtimes.
3. [Ghostty, Zellij and zsh](terminal/SYNC.md) — Configure the shell and
   terminal, then test the search path, shortcuts and pane layout.
4. [Codex in ChatGPT Desktop](codex/SYNC.md) — Check Mac compatibility
   and app signatures, then stage and verify the vanilla settings,
   working agreements and Git safety rules.

## Before changing a Mac

Use native zsh on a Mac you have permission to change. Start with the
architecture check at the top of the guide. For Homebrew, expect
`/opt/homebrew` on Apple silicon or `/usr/local` on Intel. Stop if the
shell runs under Rosetta, the prefix differs or a check fails.

Keep existing settings and back up affected files privately before editing.
When changing shell files, keep a working Terminal window open so you can
restore them if a new shell fails to start.
