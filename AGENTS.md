# Working in Dots

The four `SYNC.md` guides are the source of truth for Mac setup. Use the
[README](README.md#choose-a-guide) to find the relevant guide. Read it in
full before editing. Keep commands, versions and configuration in the guide
so readers can use it independently.

This file governs work in the repository. The [global working agreements](codex/SYNC.md#agentsmd)
in the Codex guide are for the user's Codex home. Keep repository-specific
instructions here.

## Editing the guides

- Treat fenced blocks as files or commands readers may use verbatim.
  Keep prerequisites, expected results and recovery steps consistent with
  any changes. Preserve the distinctions between Apple silicon and Intel.
- When changing the native zsh check, compare all four copies. When changing
  the Zellij pin, check both the mise and terminal guides.
- Keep credentials, machine-specific settings, backups and private test
  results out of Git.

## Verification

Check relative links and heading anchors in changed Markdown. For changed
snippets, check syntax where possible without executing the examples.
In the Codex guide, pass policy examples only to the checker or handler.
Never run the sample actions themselves.

Editing documentation does not authorise a live setup. Only change a Mac
with explicit permission for that target. Follow the guide's inspection,
backup and verification steps. Report which checks ran and which still
need a Mac or user interaction.
