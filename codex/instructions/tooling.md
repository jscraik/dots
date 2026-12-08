---
title: Tooling Contract
scope: workstation routing, not an installed-package inventory
---

# Tooling Contract

> Public library port. Read [migration scope](migration-scope.md) before using
> retained Configs commands or installation recipes. Source-specific
> checks remain Configs requirements; this candidate grants no activation.


## Table of Contents

- [Source of truth](#source-of-truth)
- [Discovery and validation](#discovery-and-validation)
- [Browser evidence](#browser-evidence)
- [Authentication and integrations](#authentication-and-integrations)
- [Runtime failures](#runtime-failures)

## Source of truth

Resolve the toolchain from the owning repository's manifests, lockfiles and
documented scripts. Dots pins workstation tools in
[`mise/config.toml`](https://github.com/jscraik/dots/blob/main/mise/config.toml) and
[`mise/mise.lock`](https://github.com/jscraik/dots/blob/main/mise/mise.lock). Use the active project's package
manager and wrappers.

Use `command -v <tool>` to check what the current shell resolves. Check the
resolved executable's version and supported flags before relying on it. A
repository pin records the intended version. A local probe confirms what
the current environment can run.

## Discovery and validation

- Prefer `rg` for repository search, `fd` or `rg --files` for discovery, and
  `jq` for JSON.
- Use the tool's configured non-login shell and invoke shell scripts explicitly with
  `bash`.
- Start with the smallest check that proves the requested change. Use the
  active project's validation contract, such as the
  [Dots local checks](https://github.com/jscraik/dots/blob/main/docs/validation.md#local-checks).
- CircleCI CLI probes use the documented opt-out variable:
  `CIRCLECI_CLI_TELEMETRY_OPTOUT=1 circleci version`.

## Browser evidence

Use the active project's browser or Computer Use workflow. When the selected
harness uses `agent-browser`, `agentation`, or `agentation-mcp`, resolve the
tools from its declared pins. Dots records those pins in
[`mise/config.toml`](https://github.com/jscraik/dots/blob/main/mise/config.toml). When a harness requires rendered
evidence, preserve the output and its specified metadata.

## Authentication and integrations

The supported 1Password routes are deliberately separate:

- stable local environment injection through the owner-managed FIFO;
- beta environment injection through `op-beta --environment`;
- the 1Password MCP route; and
- native Git signing through `/Applications/1Password.app/Contents/MacOS/op-ssh-sign`.

Follow [1Password.md](./1Password.md) for value-blind probes and boundaries.
Never source, copy, print, or substitute an environment FIFO. Use `codex mcp
list` to inspect MCP registration; a listed server does not prove a successful
handshake or tool call. For Dots, edit shared server descriptors in the
[policy bundle](https://github.com/jscraik/dots/blob/main/codex/templates/policy-bundle.json) and use the documented
[managed configuration procedure](managed-configuration.md) for the runtime
copy. Keep credentials in their supported authentication channel and outside
tracked config.

The unused local GitHub and RepoPrompt MCP transports are retired. Prefer
the GitHub connector for reads it supports. For GitHub mutations, follow the
repository's [Git and release governance](agents/16-git-and-release.md).
Reintroducing the local GitHub server still
requires every existing per-tool approval guard; absence is not permission to
configure a malformed or less restrictive replacement.

## Runtime failures

When the desktop hook bridge omits a shell tool's requested working directory,
relative validation paths are resolved against the chat directory and can be
rejected. Use the documented absolute path for a repository-owned entrypoint
when the workflow supports that form. Confirm the effective working directory
and keep the existing hook checks. Hook callers can supply
`tool_input.workdir` or `tool_input.cwd`.

If a configured tool is unavailable, first identify whether the failure is a
repository dependency, shell PATH, authentication, sandbox, or runtime-startup
problem. Use the owning tool's supported diagnostics. A command can be
installed and absent from the current PATH. An authenticated CLI can still
fail at a separate signing, MCP, or hosted-service step. Record the failing
step and preserve any independent local validation.
