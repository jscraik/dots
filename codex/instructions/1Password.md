# 1Password CLI, Git signing, and credential access

Use 1Password Desktop for commit signing and approved credential access. Keep
secret values out of prompts, command output, tracked files and shell exports.

## Git signing

Use native Git with 1Password's **Configure Commit Signing** flow. In the
target checkout, check Git's effective settings:

```sh
git config --get gpg.format
git config --get gpg.ssh.program
git config --get commit.gpgsign
git config --get gpg.ssh.allowedSignersFile
```

Expect SSH signing, `/Applications/1Password.app/Contents/MacOS/op-ssh-sign`,
and signing enabled. Keep the allowed-signers file local with mode 0600. Its
entry uses the approved email principal, `namespaces="git"` and the public
signing key. Keep private key material in 1Password.

For an authorized commit, open and unlock 1Password and run the normal signed
Git commit through the bounded host-capable path so the signer can reach
Desktop. Preserve signing and hooks. If the signer fails, keep the index,
restore Desktop access and retry the same commit. After success, run
`git verify-commit HEAD` before any authorized push. A disposable signing
canary also needs local signature verification and stays local. See
[Git and release governance](agents/16-git-and-release.md) for delivery authority.

## CLI and PATH checks

Use `command -v op` and `op --version` to identify the CLI in the current shell.
On macOS, check `/opt/homebrew/bin/op` or `/usr/local/bin/op` directly when a
non-login shell omits the install directory. For Desktop CLI connection
errors, open and unlock 1Password and check **Settings > Developer > Integrate
with 1Password CLI**. Check `command -v gh` separately when a GitHub operation
fails to start. CLI availability and Desktop signing are separate checks.

## Codex credential wrapper

Use [run-auth-backed.sh](https://github.com/jscraik/dots/blob/main/codex/scripts/run-auth-backed.sh) from the policy source
selected for the session. The examples use `CODEX_POLICY_SOURCE` for that
Codex source directory. The wrapper accepts only the default FIFO path. Use the
exact configured command when relying on a fixed-output canary rule.

1Password Desktop owns the local `.env` FIFO. If it is missing, confirm the
configured destination and restart or unlock Desktop so it can remount the
pipe. A valid mount is a non-symlink FIFO owned by the current user with no
group or other access. Inspect metadata only. Never create a replacement
file, read, source or copy the FIFO, or share a descriptor.

```sh
bash "${CODEX_POLICY_SOURCE}/scripts/run-auth-backed.sh" \
  --env-file "$HOME/.codex/.env" --canary OLLAMA_API_KEY
```

For an approved credential-bearing child, replace `--canary …` with
`--require-env VARIABLE -- command arg`. Repeat `--require-env` for each
required name. The wrapper passes only those secret names and a small runtime
allowlist to the child. Run FIFO consumers sequentially and start a fresh
wrapper invocation for each child, including successive Skills SDK variants.
Keep the fixed-output canary rules narrow and obtain normal approval for the
exact credential-bearing child and requested names. Never use secret-printing
commands or shell tracing to test injection.

## Host Environment route

Use this route only for an approved host workflow that explicitly requires
Environment injection. The current wrapper selects protected `op-beta` for
`--require-environment` and rejects FIFO fallback. Check the binary and its
version at the protected Homebrew or system-local path and confirm its
1Password signature (`TeamIdentifier=2BUA8C4S2C`). Bind
`CODEX_AUTH_ENVIRONMENT_ID` from approved local metadata for that invocation
only. Run the wrapper with `--require-environment --canary OLLAMA_API_KEY`
for a value-blind check. Keep the Environment ID out of tracked files and
logs. A Desktop XPC connection failure is specific to this route when the
FIFO canary passes. Restore Desktop CLI integration and preserve sandbox
and command approval boundaries.

## 1Password MCP

For Environment metadata, discover the 1Password connector, follow its
authentication instructions and use a names-only lookup. Confirm the exact
target and request before any write. `codex mcp list` checks registration.
Authentication and a successful names-only lookup check connector access.
Use the wrapper's fixed-output canary to verify CLI injection.

## References

- [1Password CLI app integration](https://www.1password.dev/cli/app-integration)
- [Use a local .env file](https://www.1password.dev/environments/local-env-file)
- [1Password SSH agent](https://developer.1password.com/docs/ssh)
