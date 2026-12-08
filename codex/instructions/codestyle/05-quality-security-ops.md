# Quality, Security, and Operations Standards

## Table of Contents

- [Scope](#scope)
- [Detailed modules](#detailed-modules)
- [15. Quality Gates: Coverage, Mutation, TDD](#15-quality-gates-coverage-mutation-tdd)
- [16. Tool discovery](#16-tool-discovery)
- [17. Security, Supply Chain & Compliance](#17-security-supply-chain--compliance)
- [18. Accessibility](#18-accessibility)
- [19. Observability, Logging & Streaming](#19-observability-logging--streaming)
- [20. Resource Management & Memory Discipline](#20-resource-management--memory-discipline)
- [21. Repository Scripts & Reports](#21-repository-scripts--reports)
- [22. MCP & External Tools](#22-mcp--external-tools)
- [23. Config References (Authoritative)](#23-config-references-authoritative)

## Scope

- This module is a cross-cutting quality/security/operations umbrella.
- Topic-specific policy details are defined in dedicated modules listed below.

## Detailed modules

- Git workflow: [13-git-workflow.md](./13-git-workflow.md)
- Patterns: [14-patterns.md](./14-patterns.md)
- Performance: [15-performance.md](./15-performance.md)
- Security: [16-security.md](./16-security.md)
- Testing: [17-testing.md](./17-testing.md)
- Code review: [18-code-review.md](./18-code-review.md)
- Development workflow: [19-development-workflow.md](./19-development-workflow.md)
- Go: [20-go.md](./20-go.md)
- Artifact formats: [21-artifact-formats.md](./21-artifact-formats.md)

## 15. Quality Gates: Coverage, Mutation, TDD

PR merge gates use the active repository's executable contract. Select commands
from the [CODESTYLE front door](../CODESTYLE.md#command-scope), not a package
manager assumed by this shared library. Passing local checks does not establish
hosted CI, independent review or merge readiness.

Coverage and mutation thresholds MAY be enforced only when wired to executable repository validators.

---

## 16. Tool discovery

- Prefer `rg` for project-wide search.
- Prefer `fd` for file finding.
- Use `jq` for JSON parsing/transformations.
- Prefer focused reads and the active project's toolchain. See [tooling](../tooling.md) for equivalent discovery commands.

---

## 17. Security, Supply Chain & Compliance

- No hard-coded secrets; use env injection/secret manager.
- Validate/sanitize all external inputs.
- Scanning per PR SHOULD include:

  - OSV / audits per ecosystem
  - Semgrep policy + OWASP
  - SBOM generation at release (CycloneDX)
  - provenance/signing (SLSA/in-toto + Sigstore) where applicable
- Containers (if used): minimal base, non-root, read-only FS, drop caps.

---

## 18. Accessibility

- Target [WCAG 2.2 AA](https://www.w3.org/TR/WCAG22/) for web interfaces. Combine automated checks with keyboard and assistive-technology testing.
- Full keyboard operation required.
- Screen reader compatibility required.
- Keep CLI output understandable without color. Provide a plain mode where terminal output requires it.

---

## 19. Observability, Logging & Streaming

- Use the project's configured observability stack. Instrument bounded operations with an owner and a consumer.
- Logs SHOULD be structured and include `service` at app boundaries.
- Document the event and completion contract for streaming consumers. Keep partial output distinguishable from a completed result.

---

## 20. Resource Management & Memory Discipline

- Respect the project's concurrency, cancellation and time limits.
- Measure before increasing parallelism; attach before/after results to PR when changing.

---

## 21. Repository Scripts & Reports

- Reports identify the project and evidence needed by their consumer. Add service
  identity only when it disambiguates multiple services. Keep private runtime
  data out of public reports.

---

## 22. MCP & External Tools

- Adapters/helpers MUST not hard-code user-specific paths.
- Health checks MUST be scriptable.
- Egress/network policies MUST be explicit where required.

---

## 23. Config References (Authoritative)

Resolve the tool versions and conventions from the active project's manifests,
lockfiles, hooks and CI. For Dots, see the [policy bundle](https://github.com/jscraik/dots/blob/main/codex/templates/policy-bundle.json),
[projection map](https://github.com/jscraik/dots/blob/main/codex/templates/projection-map.json) and [installation guide](https://github.com/jscraik/dots/blob/main/docs/installation.md).
A retired or fixture-only Configs file remains historical context.

### Private self-hosted CI

Private projects may use GitHub Actions or CircleCI on the designated private
runner host. Select one required CI workflow per project; do not require both
providers merely because both runners are installed. Keep the host name,
registration credentials and machine inventory in private operational records.

Separate runner service identities and job workspaces. Limit repository access,
tokens, concurrency and job timeouts. Keep deployment credentials out of ordinary
test jobs. Use disposable job environments where feasible; a separate Unix user
or working directory alone does not prove isolation from hostile code.

Run only authorised private workloads on persistent runners. Evaluate external
contributions separately before they can execute on the host or access secrets.
For GitHub Actions, select an explicit runner group/labels and least-privilege
job token permissions. For CircleCI, use the registered resource class and its
supported machine/container executor; a hosted `resource_class: small` job does
not automatically move to an SSH-accessible machine.

Use the same repository validation entrypoint locally and in CI. Pin workflow
dependencies through the provider's supported immutable dependency mechanism.
Keep Linux CLI proof separate from macOS Desktop proof. Before declaring a
runner ready, verify a disposable job, cleanup, permissions and required-check
reporting; an active service or an SSH connection proves only that observation.

Provider references: [GitHub secure use](https://docs.github.com/en/actions/reference/security/secure-use)
and [CircleCI self-hosted runners](https://circleci.com/docs/runner-overview/).

---
