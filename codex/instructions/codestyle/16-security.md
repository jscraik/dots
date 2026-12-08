# Security Standards

## Table of Contents

- [Scope](#scope)
- [Mandatory checks](#mandatory-checks)
- [Secret handling](#secret-handling)
- [Secure coding defaults](#secure-coding-defaults)
- [Incident response workflow](#incident-response-workflow)
- [Enforcement](#enforcement)

## Scope

- This module defines security expectations for code, configuration, and release surfaces.

## Mandatory checks

Use Red Team's defensive policy and review guidance for material security
changes. Identify trusted actors, supported inputs and trust boundaries. Use
the active project's secret scanner, dependency review, static analysis and
policy checks where configured. Verify the exact invocation and coverage.
Exercise changed authorization, parser and recovery boundaries with synthetic
inputs in a credential-free isolated environment. A passing scanner covers
its configured rules and paths. Verify that error responses omit sensitive and
customer data. Preserve required security review.

## Secret handling

- Secrets MUST come from environment injection or a secret manager.
- Exposed secrets MUST be rotated immediately and treated as incidents.
- Do not print raw secret values in logs, test fixtures, or screenshots.
- Record security tooling configuration (Semgrep rulesets, policy repo, SCA tool versions) in the security checklist or tooling manifest.

## Secure coding defaults

- Use parameterized queries for data access.
- Apply context-appropriate output encoding or sanitization before rendering. Keep untrusted values out of shell, query and configuration code.
- Apply least-privilege defaults for runtime permissions and network access.
- For untrusted paths, destructive operations, or consequential publication,
  validate path type and containment, reject traversal and symlink escapes,
  and bind concurrent replacement to the validated target. Routine
  trusted-source reads need only relevant path checks.

## Incident response workflow

1. Stop work on unrelated changes.
2. Classify severity and blast radius.
3. Fix CRITICAL vulnerabilities before proceeding with normal work.
4. Add regression checks that prevent reintroduction.

## Enforcement

- Security findings at CRITICAL severity are merge blockers.
- Use the owning security policy for exception authority. Bind the rationale and owner to the specific check and affected boundary.
