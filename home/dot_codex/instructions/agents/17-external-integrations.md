# External Integrations

## Table of Contents

- [Authentication](#authentication)
- [MCP and API failures](#mcp-and-api-failures)
- [Hosted CI](#hosted-ci)

## Authentication

Use the smallest value-blind probe that the relevant integration documents.
Do not dump environment variables, source a credential FIFO, or treat one
1Password route as proof of another. Stable FIFO injection, beta environment
loading, 1Password MCP, and native Git signing are independent contracts; see
[1Password.md](../1Password.md) for their supported commands.

## MCP and API failures

For a Codex startup or MCP failure, inspect `codex mcp list` and use
`$mcp-startup-triage` if available. Otherwise follow the
[tool's supported diagnostics](../tooling.md#runtime-failures). Confirm the first failing layer before retrying. Do not
assume `op account list`, an environment dump, or an unrelated API probe proves
that an MCP server is authenticated.

For 1Password Environments use the [local MCP server](https://www.1password.dev/environments/mcp-server).
An enabled entry proves registration only. If tools are missing, check the
current session's startup result and the configured executable. For a timeout,
check that Desktop is unlocked and Settings → Developer → Integrate with MCP
clients is enabled. Retry in a fresh client session with the user present
for approval. Verify authentication and an authorised names-only lookup
before reporting recovery. A longer timeout cannot grant access.

For an already authorised command that needs injected variables, use the
[credential wrapper](../1Password.md#codex-credential-wrapper) with the
specific child and required names. Request its normal execution approval
when needed. Do not redirect the user to Terminal merely because MCP is
unavailable. Respect any denial, keep the FIFO protected and never grant
workspace socket access as a remedy for an MCP timeout.

## Hosted CI

Required checks are repository-specific. Derive them from the current PR,
branch-protection contract, and repository CI configuration. Preserve CI log
provenance and rerun only the affected job or workflow when the provider
supports that route.
