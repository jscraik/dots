# CODESTYLE.md

## Purpose

Follow the active repository's executable contract and read the
[relevant module](codestyle/README.md) for the work. This front door supplies
Dots standards and the shared default for Jamie's projects. Reviewed against
current upstream guidance on 8 December 2026.

## Baselines

- Give each function or method one responsibility. Use at most **15 physical
  lines** from its declaration through its final body line, excluding
  decorators. Keep control-flow nesting at most **three levels**. Prefer
  guard clauses, straightforward paths and meaningful seams. Avoid minifying
  statements, passing state through unnecessary helpers or splitting a function
  merely to move complexity elsewhere.
<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:6e2fedb7fc5f4b3c9b9f16d210633158c1362afb435e9d84d23273fd0f34a30d -->

- The shared default for handwritten implementation files is **150–500 physical
  lines**, inclusive. A deliberately short package marker or pure re-export may
  be smaller. Dots' [Python and TypeScript/JavaScript validation](https://github.com/jscraik/dots/blob/main/docs/validation.md#python-source-shape)
  has a 500-line ceiling and no minimum; review the cohesion of short files
  separately. Keep generated, vendored and synthetic fixture inputs under their
  owning validation. Do not pad files or merge unrelated concerns for the count.

<!-- /coderabbit-ai-generated:v1 -->
- Comments explain why the code exists, why an invariant matters, or why an
  apparent simplification would break a contract. Use clear names for what the
  code does. Public documentation describes the contract, including meaningful
  inputs, outputs, errors and side effects.
- Keep data and side effects at their owning boundaries. Reuse real domain
  types and callers. Validate external data at runtime and preserve errors,
  cancellation, recovery and legitimate use cases.

- Use one parser and validator at a structured boundary. Apply validation to
  the parsed object and pass the resulting typed value to callers. Prefer simple
  string operations for literals. Use a small, named regular expression for
  lexical matching only when it makes the rule clearer. Avoid nested unbounded
  repetitions, unnecessary captures and backreferences. Test tricky accepted
  and rejected inputs for the actual runtime.
- Extract a helper when it owns a concrete operation or shared invariant.
  Keep private helpers near their consumers. Put a domain type where the
  invariant is owned and use it when it prevents a real mix-up or invalid state.
  Check dependency direction with the project's import rules.

## Toolchain configuration

For a new project, select the [project baseline](project-baselines.md) for
its language and platform. Established projects keep their verified
tooling and adopt changes through the owning repository.

Use the owning project's manifest, lock and configured wrappers. Dots uses
[workstation pins](https://github.com/jscraik/dots/blob/main/home/private_dot_config/mise/config.toml), Python 3.12 or newer and its
[declared validation environment](https://github.com/jscraik/dots/blob/main/docs/validation.md#local-checks).
See [workstation toolchains](codestyle/22-workstation-toolchains.md) for mise and Homebrew ownership, updates and checks.

## Engineering judgement coverage

Use [security](codestyle/16-security.md) with Red Team for trust-boundary
changes, [testing](codestyle/17-testing.md) with Testing for actual failure
modes, and [patterns](codestyle/14-patterns.md) with Improve Codebase
Architecture and Simplify for ownership or refactoring. Use Improve Agent
Native when recurring agent friction suggests a better command, contract
or recovery path. Use No AI Slop for a focused prose pass and PR Shepherd
for the authorised [Git and release workflow](agents/16-git-and-release.md).
Apply the selected expert guidance without adding another approval or check.

## Command scope

Run from the owning checkout and follow its documented paths. Dots checks
belong in [validation.md](https://github.com/jscraik/dots/blob/main/docs/validation.md#local-checks). Use
disposable fixtures for tests that exercise installation, hooks or private
state. Keep inherited Configs commands scoped to their original consumer.

## Codestyle modules

The [module index](codestyle/README.md) routes language, format and workflow
details. Read the relevant modules for the change.

## Enforcement model

| Requirement | Evidence |
| --- | --- |
| Formatting, imports and static lint rules | Configured formatter or linter in check mode |
| Root and subfolder documents | [Project documentation check](https://github.com/jscraik/dots/blob/main/docs/validation.md) |
| Types and data contracts | Compiler or type checker, runtime schema/parser, generated-output check |
| Code size and control-flow nesting | Repository's parser-based check. Use the Python or TypeScript and JavaScript command in the [Dots validation guide](https://github.com/jscraik/dots/blob/main/docs/validation.md) where applicable. |
| Observable behavior, failure and retry | Real entrypoint tests with valid and rejected inputs |
| Security, release and runtime claims | Targeted boundary evidence and separately verified required gates |
| One responsibility, appropriate complexity and useful comments | Review of the code and its actual callers |

Reuse an existing check first. Add a small validator for a recurring objective
rule when current tools cannot express it accurately. Test a passing input and
a representative violation through the same entrypoint. Verify path selection
and status propagation before calling a hook or CI step enforced. An available
command is narrower evidence than a required gate. Use the same command in
local and hosted automation when the project adopts it.

## How to use this pack

Start with the narrowest check that proves the behavior, then run the affected
repository gates. Record exact commands, outcomes and relevant limits.
Preserve required independent review, hosted and installed-runtime evidence.
Update the owning rule when it disagrees with the executable contract.
