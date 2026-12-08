# Package Manager Standards (pnpm and npm)

## Table of Contents

- [Scope](#scope)
- [Primary contract](#primary-contract)
- [Lockfiles and installs](#lockfiles-and-installs)
- [Script conventions](#script-conventions)
- [CI and verification](#ci-and-verification)
- [Enforcement](#enforcement)

## Scope

- This module defines package-manager behavior for JavaScript/TypeScript workflows.

## Primary contract

- Use the manager declared by the project and keep it consistent within the workspace.
- Keep package-manager usage consistent within a given command sequence.

## Lockfiles and installs

- Treat lockfiles as authoritative dependency state.
- Use the owning project's frozen installation, such as [pnpm frozen lockfile](https://pnpm.io/cli/install) or [npm ci](https://docs.npmjs.com/cli/v11/commands/npm-ci), with the project's lifecycle-script policy.
- Do not mix ad hoc install strategies that rewrite dependency trees without intent.

## Script conventions

- Prefer repository-defined scripts over ad hoc command variants.
- Keep script names stable when they are part of documented validation contracts.
- Update docs when script contracts change.

## CI and verification

- Run the repo baseline gates (`lint`, `typecheck`, `test`) through the canonical package-manager interface.
- When requested, run deeper gates (for example deep/test variants) using the same manager contract.
- Record exact command outcomes and blockers.

## Enforcement

Run the active repository's documented lint, type, test and build commands
when selected by scope. Choose the declared manager and lockfile. Report an
unavailable required check as blocked and keep lockfile changes intentional.
