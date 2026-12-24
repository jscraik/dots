# Workstation toolchains and package manifests

Use the [shared standards](../CODESTYLE.md) and the project's declared runtime.
For Dots, the [Brewfile](https://github.com/jscraik/dots/blob/main/home/dot_Brewfile) owns Homebrew workstation
dependencies. [mise/config.toml](https://github.com/jscraik/dots/blob/main/home/private_dot_config/mise/config.toml) and
[mise.lock](https://github.com/jscraik/dots/blob/main/home/private_dot_config/mise/mise.lock) own managed executable requests and their
resolved versions. A project's own mise files and language lockfiles stay in
that project.

## Choosing an owner

- Use mise for versioned tools that need a reproducible project or workstation
  pin. Use Homebrew for the bootstrap runtime manager and tools designated in
  the Brewfile, including macOS packages and casks.
- Give each executable one intended owner per environment. If both managers
  have a justified role, document the expected binary path and which callers
  use each one. Verify the resolved path and version in the same shell as the
  caller or hook.
- Choose the supported provider and platform deliberately. Keep workstation
  inventory, private package credentials and machine bindings outside public
  files. Treat downloaded code, mise tasks and Brewfiles as executable inputs.

## Reviewing a change

- For mise, edit the owning config and regenerate its lock with the pinned
  mise and supported [lock command](https://mise.jdx.dev/cli/lock.html).
  Review provider, URL, version, platform coverage and available checksums or
  provenance for affected entries. Preserve unrelated resolutions. Use locked
  installs in the authorised environment for install proof.
- For Homebrew, review the formula, tap, cask, version strategy, service action
  and existing callers. A Brewfile declares desired packages. Exact version
  or binary identity needs its own pin and proof. Put brief reasons next to
  surprising ownership or compatibility choices.
- Keep local verification and installation separate. A source edit or preview
  does not change the live machine. The [Codex installation procedure](https://github.com/jscraik/dots/blob/main/docs/installation.md) covers Codex only.
  Use a separately authorised procedure for applying Brewfile or mise changes.
  Verify the target platform, source and resolved binary after applying them.

## Deterministic checks

From Dots, run `python3 -B scripts/check-source.py` for source and mise lock
consistency. Run `ruby -c home/dot_Brewfile` for Ruby syntax without executing the
manifest. The [staging tests](https://github.com/jscraik/dots/blob/main/tests/test_stage_home.py) verify the
disposable projection. Use the exact resolved binary's `--version` or documented
equivalent for PATH and runtime proof.

[Homebrew Bundle](https://docs.brew.sh/Brew-Bundle-and-Brewfile) provides
`brew bundle check --file=home/dot_Brewfile` for the installed inventory on the target
host after reviewing the Brewfile. That checks local package satisfaction.
Use the owning tool's compile, runtime or compatibility check for claims beyond
inventory and syntax.
