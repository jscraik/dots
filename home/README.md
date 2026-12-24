# chezmoi layout

chezmoi copies these files into your home folder. It makes real copies, not
symlinks. Follow the [cutover plan](../docs/chezmoi-cutover.md) to move a Mac
to it. Leave Codex switched off until stage 3, because the Dots installer still
manages those files.

| Kind | Files | What happens |
| --- | --- | --- |
| Shared | Homebrew, mise, terminal, Codex instructions, rules and model catalogs | The whole file is copied |
| Mixed | `~/.codex/config.toml` | Only settings in `.chezmoitemplates/codex-config.toml` are updated |
| Local | Sign-ins, sessions, databases, project trust, hook approvals | Never touched |

Codex hooks and scripts are not included yet, because they depend on the
current installer.

## Daily use

To copy a change from this Mac into Dots, run `chezmoi diff`, then
`chezmoi re-add FILE`.

To bring changes from Dots to this Mac, fetch them, preview, then apply:

```bash
chezmoi update --apply=false
chezmoi diff FILE
chezmoi apply FILE
```

Plain `chezmoi update` applies everything before you can preview it.

- Change shared Codex settings in `.chezmoitemplates/codex-config.toml`.
- Until the installer is retired, make every Codex change in `codex/` too.
  `python3 -B scripts/check-source.py` names any file that does not match.
- Never run `chezmoi add ~/.codex/config.toml`. It would replace the merge rule
  with a full copy of the live file. Git ignores that copy because this
  repository is public.
- Removing a setting from Dots does not remove it from each Mac.
- New files need an entry in the root `.gitignore`.
- Codex files are skipped until a Mac has `codex = true` under `[data]` in
  `~/.config/chezmoi/chezmoi.toml`.
- chezmoi stops if a managed path is a symlink. `.chezmoiignore` lists the paths
  it checks, so add new files there too.
- Six MCP servers are off by default to avoid sign-in prompts at startup.
- Semgrep and CairoSVG stay only on Macs that already have the listed versions.
