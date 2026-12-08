# Docs, Config, and Release Standards

## Table of Contents

- [Minimum repository documentation](#minimum-repository-documentation)
- [10. Documentation & Prose (Vale)](#10-documentation--prose-vale)
- [11. Data & Config Formats (YAML / TOML / JSON)](#11-data--config-formats-yaml--toml--json)
- [11a. Artifact and non-code formats](#11a-artifact-and-non-code-formats)
- [12. Naming Conventions](#12-naming-conventions)
- [13. Commits, Releases, ADRs](#13-commits-releases-adrs)
- [14. Toolchain & Lockfiles](#14-toolchain--lockfiles)

## Minimum repository documentation

Keep these files at the root of each project:

| File | Authoring workflow |
| --- | --- |
| `AGENTS.md` | Agents-MD for scope, task routing and verified commands |
| `README.md` | Technical Writer for the project overview and first useful action |
| `ARCHITECTURE.md` | Technical Writer and State Map for responsibilities, connections and important state changes |
| `CONTRIBUTING.md` | Setup, affected checks, contribution scope and the project's delivery process |
| `SECURITY.md` | Red Team and Technical Writer for supported security boundaries and private reporting |
| `GLOSSARY.md` | Glossary for terms with project-specific meanings |

Put `README.md` and `AGENTS.md` in maintained project subfolders. Use the README
to explain the folder's purpose and the scoped AGENTS file for local commands,
constraints or links to the applicable parent instructions. Keep shared rules
in their owning document. Keep VCS internals, caches, vendor trees, generated
output and synthetic fixtures out of this documentation requirement.

Use the [project documentation check](../../../docs/validation.md#project-documentation)
with the repository's maintained directory scope. Presence is mechanical.
Verify that the documents describe the real project and route readers correctly.
If a named plugin is unavailable, apply the owning repository's guidance, check
links and commands, and report the unavailable workflow.

## 10. Documentation & Prose (Vale)

For maintained prose, use the project's configured Vale and Markdown checks
and their supported exceptions. Use No AI Slop when prose needs editing.
Check links, code examples and terminology with their owning tools where
possible. Keep generated reports under their format-specific validators.
Record why a narrow suppression is necessary and follow the project's
[exception policy](06-appendices-and-project-overrides.md#appendix-b--waivers-uniform-model).

## 11. Data & Config Formats (YAML / TOML / JSON)

### JSON

- JSON MUST be valid UTF-8.
- Prefer machine-generated JSON for large files; minimize hand-edited large JSON.
- Transform JSON with a parser, such as `jq` or the runtime's JSON library.
- In JS/TS, JSON inputs at boundaries MUST be schema-validated.

### YAML

- YAML MUST be linted (repo-selected linter) and schema-validated where applicable.
- Indentation MUST be 2 spaces; tabs forbidden.
- Avoid ambiguous scalars; prefer explicit `true`/`false`.
- CI workflow YAML MUST avoid large inline scripts when a repo script exists.
- YAML suppressions (if supported by the linter) MUST follow the same waiver model.

### TOML

- TOML files MUST be syntactically valid and formatted consistently.
- Tool pinning files (e.g., `mise/config.toml`) are authoritative and MUST be reviewed like code.
- Validation MUST occur via the consuming tool in CI (mise/ruff/etc.), plus a syntax check if available.

---

## 11a. Artifact and non-code formats

Detailed rules for Mermaid, HTML, plist/XML, KDL, `.env`, signatures, checksums, generated resources, and other non-code artifacts live in [21-artifact-formats.md](./21-artifact-formats.md).

---

## 12. Naming Conventions

- Follow filenames expected by the language, framework and package loader. Use `kebab-case` for new general-purpose documents where no local convention applies.

  - Exception: constitutional governance docs may use `UPPER_SNAKE_CASE` or `PascalCase`.
- JS/TS vars/functions: `camelCase`
- Python/Rust vars/functions: `snake_case`
- Types/components: `PascalCase`
- Constants: `UPPER_SNAKE_CASE`

---

## 13. Commits, Releases, ADRs

### Commit format (enforced)

- Commits MUST be concise and atomic.
- Prefer Conventional Commits: `feat|fix|refactor|docs|test|chore`.
- Subject MUST follow `<type>(optional-scope): <imperative summary>`.
- Subject MUST be specific and <= 72 characters.
- One logical change per commit; split unrelated edits.

### Commit body requirements

- Include `Why`, `What`, and `Impact/Risk` sections when helpful.
- `Validation` section MUST include only commands actually run.
- Validation lines MUST use this format:
  - `Command: <exact command> -> pass|fail|blocked (<reason>)`
- Never invent validation.
- If no validation was run, state:
  - `Validation: not run (<reason>)`

### Commit trailer requirement

- Preserve existing trailers.
- For every commit prepared with Codex, include this trailer exactly once as the final trailer line:
  - `Co-authored-by: Codex <noreply@openai.com>`

### Pull request template contract (enforced)

- Follow the repository PR template exactly.
- Do not add, remove, rename, or reorder template sections.
- Keep checklist item text exactly as written.
- Fill required fields with concrete, non-placeholder content.

### PR prep requirements

Use the repository's instructions and actual template, including required
section order and exact checklist items. Dots uses its own validation and
[Git governance](../agents/16-git-and-release.md), with PR Shepherd for
authorised writing, review and readiness work.

### PR testing and artifacts

- Populate required structured testing fields exactly as the template defines.
- Record exact commands and explicit outcomes using:
  - `Command: <exact command> -> pass|fail|blocked (<reason>)`
- If a planned step cannot run, mark it `blocked` with the concrete blocker.
- Never hardcode `npm test`; use the repository canonical command contract.
- Run aggregate/deep gates when defined and required by change scope.
- Keep `CodeRabbit` and `Codex` review artifact fields non-empty when present in template.
- Preserve project-required independent review. Use PR Shepherd and the active repository template for evidence and freshness.

### Release and architecture records

- Follow repository signing, release and [Git governance](../agents/16-git-and-release.md) for commits and tags.
- Releases SHOULD follow SemVer with generated changelogs.
- ADRs are REQUIRED for significant decisions; store under `docs/adr/` (MADR template).
- Public API changes SHOULD require an ADR where the repo enables the ADR gate.

---

## 14. Toolchain & Lockfiles

- Node and package-manager contract is defined in [11-package-managers-pnpm-npm.md](./11-package-managers-pnpm-npm.md).
- Python dependency locks should remain deterministic and validated in CI.
- Rust lockfiles should remain deterministic and validated in CI.
- Frozen or locked install/build modes SHOULD be used for CI reproducibility.
