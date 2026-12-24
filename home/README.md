# chezmoi layout

chezmoi copies these files into your home folder. It makes real copies, not
symlinks. Follow the [cutover plan](../docs/chezmoi-cutover.md) to move a Mac
to it.

It covers the Brewfile, mise, Ghostty, Zellij and the shell startup files. It
does not touch Codex, which the Dots installer still manages.

## Daily use

To copy a change from this Mac into Dots, run `chezmoi diff`, then
`chezmoi re-add FILE`.

To bring changes from Dots to this Mac, fetch them, preview, then apply:

```bash
chezmoi update --apply=false
chezmoi diff --recursive FILE
chezmoi apply FILE
```

Plain `chezmoi update` applies everything before you can preview it.

- New files need an entry in the root `.gitignore`.
- chezmoi stops if a managed path is a symlink. `.chezmoiignore` lists the paths
  it checks, so add new files there too.
- Semgrep and CairoSVG stay only on Macs that already have the listed versions.
