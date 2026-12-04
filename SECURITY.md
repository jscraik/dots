# Security policy

## Report a vulnerability

Use [Report a vulnerability on GitHub](https://github.com/jscraik/dots/security/advisories/new)
for private reports about Dots. Include the affected Dots commit or installed
package revision, the platform, the affected command or component, the expected
boundary, and a minimal redacted description of the observed impact. Keep
credentials, private configuration, session records and exploit details out of
public issues and pull requests.

## Scope and trust boundaries

Report issues in the current Dots source or its documented installation paths.
This includes staging outside the declared target, unauthorised changes to
managed or caller-owned files, credential exposure, unsafe hook execution and
acceptance of forged or stale review evidence. For flaws confined to an upstream
application, dependency or hosted service, use that project’s reporting channel.
Report how Dots integrates it if the Dots integration contributes to the issue.

- **Source and installation.** Install from a reviewed revision with the
  protected toolchain and a plan bound to the target. A mismatch should stop the
  operation. [Installer](codex/scripts/install-codex.py)
- **Workstation state.** Machine bindings, 1Password secrets, sign-in stores,
  sessions and existing hook consent remain local. The disposable preview is
  for inspecting defaults. [Migration boundaries](MIGRATION.md#codex-runtime-boundary)
- **Review evidence.** Review and CI evidence must match the intended commit
  and pass the applicable gate before it can clear readiness. [Git and release governance](codex/instructions/agents/16-git-and-release.md)

Use a disposable local home and synthetic data when checking a suspected flaw.
See [Architecture](ARCHITECTURE.md) for the source, installer and runtime
boundaries.
