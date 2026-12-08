# Rust and Tauri Standards

## Table of Contents

- [9. Rust & Tauri Standards](#9-rust--tauri-standards)

## 9. Rust & Tauri Standards

### Formatting (Required)

- **rustfmt** is the formatter of record.
- Use the pinned toolchain and run the project's read-only formatting check, commonly `cargo fmt --all -- --check`.
- Formatting config is shared repo-wide.

### Linting (Required)

- Run [Clippy](https://doc.rust-lang.org/stable/clippy/) for the configured targets and features. Keep local lint exceptions narrow and explain the invariant or compatibility constraint.

### Concurrency (Required)

- Prefer structured concurrency (async/await + explicit cancellation).
- Shared mutable state MUST be isolated (channels, actors, or controlled ownership).
- `unsafe` is forbidden unless:

  - ADR exists,
  - mitigation is documented,
  - tests or an appropriate checker cover the affected safety boundary.

### Tauri

- Commands MUST validate inputs and return typed errors.
- UI-facing state must be testable. Keep Tauri [capabilities](https://v2.tauri.app/security/capabilities/) scoped to the intended windows, origins and commands.
- Avoid blocking the main thread; spawn heavy work to worker tasks.

### Testing

- Unit tests MUST run in CI (`cargo test`).
- UI/desktop end-to-end tests SHOULD be separated from unit tests in CI.

---
