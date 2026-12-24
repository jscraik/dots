# Codex project baselines

Version: 1.0 — reviewed 8 December 2026

Owner: Jamie Scott Craik / brAInwav

## Purpose and scope

Use this document to give new projects a consistent development foundation. Select the shared base and the appropriate language/platform profile. Combine profiles only when a repository actually contains both technologies. Electron inherits the TypeScript profile; a native macOS app inherits the relevant Swift tooling.

This is a researched selection policy and implementation brief. The six stacks have not been installed or integration-tested as part of preparing this document. Codex must resolve compatible versions, create the actual configuration, and verify the selected project before reporting completion.

Required means part of the new-project baseline. Conditional means add only when a stated requirement justifies it. A tool can be installed as a development executable without becoming a runtime dependency of the application or published library.

For an existing repository, inspect its instructions, manifests, scripts and CI first. Preserve working tools, unrelated changes and existing safeguards. Record a justified exception instead of silently replacing a tool or weakening a gate to match this document.

## Quick selection table

| Profile | Required development foundation | Runtime dependencies |
| --- | --- | --- |
| Python | uv; Ruff; ty; pytest; pip-audit | None universally. Pydantic, FastAPI and others are conditional. |
| TypeScript | Supported Node LTS; pnpm; TypeScript; Biome; Vitest; pnpm audit | None universally. Frameworks and validation libraries are conditional. |
| Electron | TypeScript foundation; Electron; Electron Forge; Forge Vite plugin; configured package/launch checks | Only packages used by application code. Electron itself is normally a development dependency in the package manifest. |
| Rust | rustup; Cargo/rustc; rustfmt; Clippy; Cargo tests; cargo-audit | No compulsory third-party crates. |
| SwiftPM | Compatible pinned Swift toolchain; SwiftPM/compiler; bundled swift format; bundled Swift Testing | No compulsory third-party packages. |
| Native macOS | Compatible pinned Xcode; SwiftPM for package dependencies; Swift compiler; swift format; Swift Testing; XCUIAutomation with a supported test framework | Prefer Foundation, SwiftUI, AppKit and OSLog as needed. These are platform frameworks. |

Every profile also receives the shared base below.

Use the [shared CODESTYLE](CODESTYLE.md) for source shape, language rules
and deterministic enforcement. Follow the [minimum documentation set](codestyle/04-docs-config-and-release.md#minimum-repository-documentation)
for root and maintained subfolder documents. Use the
[validator evidence format](validator-contracts.md#evidence-output) for
recording verification results.

## 1. Shared base for every repository

### Tools

| Tool or capability | Required use |
| --- | --- |
| Git | Version control and a clear record of the revision tested. |
| prek | One hook runner for fast local checks. Use a standalone distribution or the existing toolchain; do not add Python or Node solely to run hooks. Preserve an existing compatible hook configuration. |
| Vale | Documentation prose and terminology checks. Start with a small British English house style and project vocabulary. Treat subjective writing advice as suggestions; make agreed objective violations blocking. |
| Gitleaks | Secret scanning of the relevant working files and Git changes/history. Redact findings in logs. A clean scan is limited to the rules and scope checked. |
| One CI pipeline | Run the repository's real verification commands on the platforms it supports. Reuse the selected CI provider; do not introduce a second provider just for this baseline. |
| Deployed projects | [Verify the deployed revision and rehearse recovery](codestyle/04-docs-config-and-release.md#verify-deployed-revisions-and-rehearse-recovery). |
| One dependency-update service | Use the existing service. Dependabot is the default recommendation where it supports the relevant manifests; retain a working Renovate setup. Review updates through normal validation. |

prek runs checks; it does not supply the language-specific checks itself. Vale checks prose policy, not factual correctness or whether documented commands work. [S1–S3]

### Repository files and command contracts

- Use `.editorconfig`, an appropriate `.gitignore`, and `.gitattributes` where line endings or binary handling need explicit control.
- Keep `AGENTS.md` short: project purpose, source-of-truth pointers, actual commands and important constraints.
- Provide a README with prerequisites, installation, the first useful result and verification instructions.
- Keep contributor guidance and existing commit/PR templates authoritative. Do not generate competing versions of the same rules.
- Provide one canonical verification wrapper. For a new macOS/Linux development workflow, use `bash scripts/verify-work.sh`. For Windows-native workflows, provide an equivalent native entrypoint or an explicitly supported shell; do not assume Bash exists.
- Prefer existing wrapper names in established repositories. The new wrapper must delegate to real stack commands and propagate failures.
- Expose clear operations for format, check, test, build, docs and audit. Unsupported operations must report why they do not apply; never create a passing no-op.
- Record the selected profile, exact development-tool versions, supported platforms and justified exceptions in a short development document.
- Add real configuration only for selected tools. Avoid empty configuration files and speculative infrastructure.

### Version and dependency policy

1. Resolve compatible stable versions when bootstrapping. Check official release notes and peer/toolchain requirements. Record exact versions in the repository's toolchain configuration and lockfiles.
2. CI must use those recorded versions. Do not install an unpinned `latest`, nightly, beta or release candidate during normal verification.
3. Distinguish the exact contributor/CI toolchain from the minimum supported version promised to library consumers.
4. Keep development tools separate from runtime dependencies. Published libraries should declare tested compatibility ranges rather than forcing the entire development lockfile on consumers.
5. Assign one formatting owner to each file type. Extra linters need a named uncovered requirement.
6. Honour dependency build-script restrictions. If an installation requires a script, review and allow the specific package rather than enabling every script globally.
7. Verification may write build/test artifacts, but must not rewrite source, update dependency resolutions, publish packages, change update feeds or invoke distribution signing/notarisation implicitly.
8. Network or platform failures are blocked checks, not successful audits/tests. Record actual commands and pass, fail or blocked results; distinguish not-run and not-applicable cases.

## 2. Python profile

### Required

| Component | Selection |
| --- | --- |
| Python and project management | uv; pin the selected Python version and declare the supported Python range in `pyproject.toml`. |
| Linting and formatting | Ruff, owning Python formatting and its selected lint rules. |
| Static types | ty for a new project. Retain existing mypy/Pyright gates until a migration preserves required diagnostic coverage. |
| Tests | pytest for meaningful unit/integration/CLI behaviour. |
| Dependency advisories | pip-audit against the selected dependency environment or a verified lockfile export. |
| Packaging | For a distributable pure-Python package, prefer `uv_build`; use an appropriate backend when native extensions or build requirements demand it. |

Commit `uv.lock`. Use `uv sync --locked` and `uv run --locked ...` in CI. ty became production-stable on 1 December 2026, but its migration guide identifies differences from mypy/Pyright. uv's audit command is still preview at the review date; it is not this baseline's replacement for pip-audit. [S4–S9]

### Add only when needed

- `pydantic`: runtime validation and serialisation at external-data boundaries. Choose coercion and strictness deliberately.
- `pydantic-settings`: validated application configuration.
- `fastapi` and the required ASGI serving components: an actual HTTP API. Keep library/CLI logic independent of the HTTP layer.
- `typer`: a CLI whose arguments/subcommands justify a framework.
- `hypothesis`: parsers, validators, path rules and other logic with a large input space.
- `pytest-cov`: coverage reports that identify unexercised behaviour; the percentage is not a correctness claim.

### Reference commands

These assume the repository has selected and configured the named tools:

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked ty check
uv run --locked pytest
uv run --locked pip-audit
```

The final command audits the installed project environment. For other target environments or extras, synchronise/audit the intended selection explicitly. Do not assume pip-audit directly reads `uv.lock`; its supported lockfile inputs must be checked before choosing that route. Build distributable packages with `uv build` when packaging is part of the project, and verify the built package rather than only the source checkout when distribution behaviour matters.

## 3. TypeScript profile

### Required

| Component | Selection |
| --- | --- |
| Development runtime | Supported Node.js LTS, pinned in local/CI configuration. Node 26 is an LTS line at the review date. |
| Package management | pnpm, pinned to an exact version in the supported project configuration; commit `pnpm-lock.yaml`. |
| Types | TypeScript with `strict` enabled. Consider `noUncheckedIndexedAccess` and `exactOptionalPropertyTypes` for the new codebase. |
| Linting and formatting | `@biomejs/biome` as a development dependency. |
| Tests | `vitest`, with tests that assert observable behaviour. |
| Dependency advisories | `pnpm audit`, with explicit handling of findings and audit-service failures. |

Keep a separate TypeScript check: Biome is not a complete TypeScript type checker. For current pnpm, project settings belong in `pnpm-workspace.yaml`; do not copy obsolete `.npmrc` settings. TypeScript 7 is stable, but tools that embed the compiler can require TypeScript 6; confirm compatibility rather than blindly upgrading an existing typed-ESLint project. [S10–S15]

### Add only when needed

- Vite: a browser application or a build that needs its bundling pipeline.
- React and React DOM: the chosen UI requires React. A general TypeScript package does not need a UI framework.
- Zod: runtime validation of external input or structured messages.
- Playwright: real browser user journeys, with relevant accessibility checks where the product requires them.
- `@types/node`: code that targets Node APIs. Browser-only code should not gain Node globals indiscriminately.
- Additional ESLint rules: only when required checks are not covered by Biome. Preserve existing safeguards during migration.

### Reference commands

```sh
pnpm install --frozen-lockfile
pnpm exec biome ci .
pnpm exec tsc --noEmit
pnpm exec vitest run
pnpm audit
```

Check the parser API separately when adopting the
[shared TypeScript source-shape check](codestyle/08-typescript.md).
It requires the JavaScript TypeScript compiler API. If the selected toolchain
does not expose that API, use a compatible project-local parser or another
deterministic check with the same coverage. Keep the project's type check.

The type-check command must cover the actual project graph. Use separate tsconfigs or the repository's project-reference wrapper where needed. Build scripts must select the real deliverable: compiler output for a library/CLI, or the configured application bundler. Do not fabricate a `build` script that checks nothing.

## 4. Electron profile

Inherit the TypeScript profile.

### Required

- Electron, pinned to a supported release compatible with the application.
- Electron Forge as the single development/packaging pipeline.
- Forge's Vite plugin and TypeScript template.
- Biome and TypeScript checks covering main, preload and renderer code.
- Vitest for testable logic and IPC validation helpers.
- A documented test that launches the actual local packaged application and exercises a useful flow.
- Explicit renderer isolation: `nodeIntegration: false`, `contextIsolation: true`, `sandbox: true`, web security enabled, an appropriate content security policy, and a small preload/contextBridge API.
- Validate privileged IPC inputs and sending frames; restrict navigation, new windows and external URL handling.

Forge 8 promoted its Vite plugin to stable. Its scaffold now uses `--template vite --typescript`; inspect the current pinned scaffold before invoking it. Generated Forge 8 projects include oxlint/oxfmt: deliberately replace overlapping template checks with the chosen Biome configuration after confirming coverage. Keep the scaffold's type-check and security coverage. [S16–S18]

For current pnpm, Forge requires this project-local configuration:

```yaml
# pnpm-workspace.yaml
nodeLinker: hoisted
```

For a multi-project workspace, also use `hoistingLimits: projects` as documented by pnpm. Do not change global pnpm settings to accommodate one app. [S17]

### Packaging and tests

- Keep Electron, Forge, bundler and test tooling in development dependencies; application-imported runtime packages belong in runtime dependencies as appropriate to the packaging pipeline.
- Add only makers for the platforms being distributed.
- Use the configured Forge package command for the local artifact. Inspect hooks/signing options first; packaging can invoke more than compilation.
- Playwright Electron automation is a useful smoke-test option, but remains experimental. Record the compatible Electron/Playwright versions and whether tests ran against the actual release settings.
- Keep distribution signing, notarisation, release publication and update configuration in an explicitly invoked release workflow. Do not weaken production fuses or disable sandboxing just to make automation pass.
- Run native package/launch checks on each supported OS. A renderer browser test is not a packaged-app launch test.

Suggested real script meanings: `check` = Biome plus all TypeScript targets; `test` = Vitest; `start` = Forge development; `package` = configured local package build; `test:electron` = actual launch/flow test; `make` = selected installer creation. Implement and inspect scripts before invoking them. Playwright's Electron API and its limits are documented separately. [S19]

Do not add electron-builder or electron-vite beside Forge without a concrete requirement. Preserve an existing coherent alternative pipeline when reviewing an established repository.

## 5. Rust profile

### Required

- rustup to manage the toolchain.
- Cargo and rustc for package management, builds and compilation.
- rustfmt for formatting.
- Clippy for selected static checks.
- Cargo's unit, integration and documentation tests.
- cargo-audit for known vulnerable dependency versions.
- A pinned stable version in `rust-toolchain.toml`, with rustfmt and Clippy components available.
- `Cargo.lock` committed for contributor/CI reproducibility, including a library repository unless a documented project requirement differs.

Declare an intentional minimum supported compiler in `package.rust-version` when promising one. That promise is separate from the exact development toolchain. A library's lockfile does not dictate downstream consumers' dependency versions. [S20–S23]

### Reference commands

```sh
cargo fmt --all -- --check
cargo clippy --workspace --all-targets --locked
cargo test --workspace --locked
cargo audit
```

Configure the repository's lint failure policy explicitly. On Cargo 1.97+, Clippy documents `CARGO_BUILD_WARNINGS=deny` for warnings-as-errors; older compatible toolchains can use `-- -D warnings`. Do not silently impose a new warning policy on an existing repository.

Keep the ordinary `cargo test` invocation so documentation tests remain covered. Do not replace it only with `--all-targets`, and do not assume every feature can be enabled simultaneously. Use `cargo doc --workspace --no-deps --locked` for maintained API documentation; add a release build when it verifies an actual required artifact.

### Add only when needed

- `serde` and the relevant format crate: structured data interchange.
- `thiserror`: derived implementations for typed error contracts.
- `anyhow`: contextual error reporting in an application or CLI.
- `clap`: substantial CLI argument handling.
- `tokio`: an async runtime required by the workload.
- `tracing`: structured events/spans when needed; the executable owns subscriber configuration.
- cargo-deny: use instead of overlapping cargo-audit checks when you also need an explicit licence, source or dependency-ban policy.

No third-party runtime crate is mandatory for every Rust project. [S23–S24]

## 6. SwiftPM profile

### Required

- A compatible pinned Swift toolchain and SwiftPM.
- `Package.swift`, with intentional tools version, products, targets and supported platforms.
- Bundled `swift format` as the formatting owner.
- Bundled Swift Testing for new direct unit/integration tests on supported Swift 6+ toolchains; preserve existing XCTest coverage.
- A committed `Package.resolved` when the project has resolved dependencies and uses it as its contributor/CI contract.

Do not add the swift-testing repository as a dependency just to access the bundled framework. `swift-tools-version` is not an exact compiler pin. A library's own dependency lock does not constrain consumers. [S25–S28]

### Reference command shapes

Replace angle-bracket placeholders with values discovered from the actual repository. These templates must not be run literally.

```sh
swift --version
swift package describe
swift format lint --strict --recursive <actual-first-party-swift-paths>
swift build --force-resolved-versions
swift test --force-resolved-versions
```

Use the lock-enforcement flags where committed dependency resolution applies; a dependency-free package does not need a fabricated lockfile. Exclude generated code and dependency/build directories from formatting. Run `swift run <actual-product>` only for a discovered executable product. A successful SwiftPM build does not automatically produce a distributable `.app` bundle.

### Add only when needed

- `swift-argument-parser`: a CLI with nontrivial arguments/subcommands.
- SwiftLint: specific additional rules that complement compiler and formatter checks.
- Other packages: only when Foundation or the standard library does not reasonably meet a documented need.

Use DocC when maintaining generated API documentation. Linux checks cover only the package paths actually supported there; Apple-framework behaviour requires an appropriate Apple platform. [S29]

## 7. Native macOS profile

### Required

- A compatible, pinned Xcode version on a Mac for native app verification.
- Swift and SwiftPM for code/package dependencies.
- The application's native UI framework: SwiftUI and/or AppKit, selected to match its requirements.
- Foundation and OSLog/Logger where applicable.
- Bundled `swift format`.
- Swift Testing for new direct unit/integration tests.
- XCUIAutomation for UI tests, using Swift Testing where the pinned Xcode toolchain supports it; preserve XCTest for existing suites, compatibility requirements and performance tests.
- Actual app build and launch checks using the authoritative project/workspace or the repository's SwiftPM app-bundling workflow.

Prefer platform capabilities before adding third-party packages. SwiftLint remains conditional. Do not add CocoaPods, Carthage, a second package manager, a project generator, a second formatter or an architecture framework without an identified requirement. Current Apple guidance includes Swift Testing with XCUIAutomation; check the selected Xcode version rather than assuming support from a minimum Swift language version alone. [S25–S26, S30]

### Build contract

1. Discover whether the entrypoint is an `.xcworkspace`, `.xcodeproj` or `Package.swift` plus a custom bundling workflow.
2. Discover actual schemes, products, destinations and development signing requirements. Do not invent them or silently change the minimum supported macOS version.
3. Record `xcodebuild -version` and `xcrun swift --version`. Use the chosen toolchain without changing the machine's global Xcode selection unnecessarily.
4. For Xcode projects, build and test the discovered scheme on a supported macOS destination. Commit the application's resolved package file and use `-disableAutomaticPackageResolution` where applicable.
5. For SwiftPM GUI apps, use the project's actual bundle/run script and verify the resulting application. `swift build` alone is insufficient evidence of app launch or UI behaviour.
6. Preserve development signing/entitlements needed by tests. Keep distribution archiving, export, signing and notarisation in the release workflow.
7. If the available environment is Linux, complete portable work and report native checks blocked with the exact Mac command still required.

Example command shape, using exactly one real container selector (`-workspace` or `-project`):

```sh
xcodebuild -workspace "<actual-workspace>" \
  -scheme "<actual-test-enabled-scheme>" \
  -destination "platform=macOS" \
  -disableAutomaticPackageResolution test
```

Use the actual supported destination and package-resolution policy. Do not insert placeholders into runnable scripts. Xcode CI and UI-testing requirements are documented by Apple. [S30–S31]

## 8. Completion contract for Codex

When implementing a selected baseline:

1. Read repository guidance, manifests, lockfiles, build scripts and CI before editing.
2. Identify the real product, languages and deployment platforms. Select only applicable profiles.
3. Keep the shared tools consistent while using native build/test tools for each language.
4. Configure selected tools with project-local versions and reproducible dependency resolution.
5. Connect fast checks to prek and required verification to CI. Keep slow platform tests in the appropriate job; avoid repeating identical work without a coverage reason.
6. Implement one canonical verification command using real commands. A missing tool, empty test suite or unavailable platform must not be reported as a passing gate.
7. Add tests for actual behaviour introduced by the scaffold or change. Avoid tests that only assert a config file contains the text just written.
8. Preserve existing checks until their replacements are shown to cover the relevant rules, paths and failure behaviour.
9. Update the README/AGENTS command pointers and record selected tools, versions, platforms and exceptions.
10. Report changes, exact commands actually run, observed results, evidence, untested paths and the smallest remaining blocker.

This baseline authorises no publishing, deployment, spending, sharing of private information, global machine changes or hosted settings changes by itself. Follow the user's actual task scope and reuse any applicable existing authorisation. Do not ask again for routine reversible work already authorised by that task.

## 9. Copyable task instruction

> Apply the attached Codex project baseline to this project. Inspect the repository first, select the matching profile or profiles, and preserve existing safeguards and unrelated changes. Use the shared base plus the required tools for those profiles. Add conditional dependencies only for a concrete requirement. Resolve compatible stable versions, record them, and commit the appropriate lockfiles. Configure real formatting, static checks, behavioural tests, documentation checks, secret scanning and the supported dependency audit. Reuse existing wrapper commands; for a new macOS/Linux workflow provide `bash scripts/verify-work.sh`. Connect the same checks to the chosen CI provider. Complete authorised local setup and verification, and report exact commands, results, evidence and platform limits. Do not claim that configuration is tested merely because it was generated.

## 10. Primary references

Checked 8 December 2026. These references establish tool capabilities and relevant limitations; the defaults above are recommendations for Jamie's projects.

- S1 — [prek](https://prek.j178.dev/) and [quickstart](https://prek.j178.dev/quickstart/).
- S2 — [Vale introduction](https://docs.vale.sh/).
- S3 — [Gitleaks](https://github.com/gitleaks/gitleaks).
- S4 — [uv project management](https://docs.astral.sh/uv/) and [locking/syncing](https://docs.astral.sh/uv/concepts/projects/sync/).
- S5 — [Ruff](https://docs.astral.sh/ruff/).
- S6 — [ty 1.0 release](https://astral.sh/blog/ty-1.0) and [migration limitations](https://docs.astral.sh/ty/coming-from-mypy-or-pyright/).
- S7 — [pytest](https://docs.pytest.org/en/stable/), [pytest-cov](https://pytest-cov.readthedocs.io/en/latest/) and [Hypothesis](https://hypothesis.readthedocs.io/en/latest/).
- S8 — [pip-audit](https://github.com/pypa/pip-audit) and [uv preview features](https://docs.astral.sh/uv/concepts/preview/).
- S9 — [uv build backend](https://docs.astral.sh/uv/concepts/build-backend/), [Pydantic](https://pydantic.dev/docs/validation/latest/), [Pydantic strict mode](https://pydantic.dev/docs/validation/latest/concepts/strict_mode/), [settings](https://docs.pydantic.dev/latest/concepts/pydantic_settings/), [FastAPI](https://fastapi.tiangolo.com/) and [Typer](https://typer.tiangolo.com/).
- S10 — [Node release support](https://nodejs.org/en/about/previous-releases).
- S11 — [pnpm settings](https://pnpm.io/settings), [installation/version support](https://pnpm.io/installation), and [audit](https://pnpm.io/cli/audit).
- S12 — [TypeScript 7 release](https://devblogs.microsoft.com/typescript/announcing-typescript-7-0/) and [typescript-eslint supported versions](https://typescript-eslint.io/users/dependency-versions/).
- S13 — [Biome](https://biomejs.dev/), [type-checking distinction](https://biomejs.dev/blog/vercel-partners-biome-type-inference/) and [noFloatingPromises status](https://biomejs.dev/linter/rules/no-floating-promises/javascript/).
- S14 — [Vitest](https://vitest.dev/guide/) and [Playwright](https://playwright.dev/docs/intro).
- S15 — [Vite releases](https://vite.dev/releases), [React](https://react.dev/), and [Zod](https://zod.dev/).
- S16 — [Electron Forge 8 release](https://github.com/electron/forge/releases/tag/v8.0.1).
- S17 — [pnpm with Electron](https://pnpm.io/electron).
- S18 — [Electron security](https://www.electronjs.org/docs/latest/tutorial/security).
- S19 — [Playwright Electron API](https://playwright.dev/docs/api/class-electron).
- S20 — [rustup toolchain overrides](https://rust-lang.github.io/rustup/overrides.html) and [profiles](https://rust-lang.github.io/rustup/concepts/profiles.html).
- S21 — [Clippy](https://doc.rust-lang.org/clippy/usage.html) and [rustfmt](https://github.com/rust-lang/rustfmt).
- S22 — [Cargo tests](https://doc.rust-lang.org/cargo/commands/cargo-test.html), [Cargo lockfile FAQ](https://doc.rust-lang.org/cargo/faq.html), and [rust-version](https://doc.rust-lang.org/cargo/reference/rust-version.html).
- S23 — [RustSec audit tools](https://rustsec.org/).
- S24 — [Serde](https://serde.rs/), [thiserror](https://docs.rs/thiserror/latest/thiserror/), [anyhow](https://docs.rs/anyhow/latest/anyhow/), [clap](https://docs.rs/clap/latest/clap/), [Tokio](https://tokio.rs/tokio/tutorial), and [tracing](https://docs.rs/tracing/latest/tracing/).
- S25 — [swift-format](https://github.com/swiftlang/swift-format).
- S26 — [Swift Testing distribution guidance](https://github.com/swiftlang/swift-testing/blob/main/Documentation/Distributions.md).
- S27 — [SwiftPM build command](https://github.com/swiftlang/swift-package-manager/blob/main/Sources/PackageManagerDocs/Documentation.docc/SwiftBuild.md) and [test command](https://docs.swift.org/main/documentation/packagemanagerdocs/swifttest/).
- S28 — [SwiftPM dependency resolution](https://github.com/swiftlang/swift-package-manager/blob/main/Sources/PackageManagerDocs/Documentation.docc/ResolvingPackageVersions.md).
- S29 — [Swift Argument Parser](https://github.com/apple/swift-argument-parser) and [SwiftLint](https://realm.github.io/SwiftLint/).
- S30 — [Apple: adding tests](https://developer.apple.com/documentation/xcode/adding-tests-to-your-xcode-project.md).
- S31 — [Apple: package/app CI](https://developer.apple.com/documentation/xcode/building-swift-packages-or-apps-that-use-them-in-continuous-integration-workflows.md) and [Xcode compatibility](https://developer.apple.com/xcode/system-requirements).
- S32 — [uv with Dependabot](https://docs.astral.sh/uv/guides/integration/dependabot/).
