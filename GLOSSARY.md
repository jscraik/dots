# Glossary

Terms used in the Dots workstation and Codex documentation.

| Term | Meaning in Dots |
| --- | --- |
| Canonical instructions | The reviewed `codex/AGENTS.md`, instruction documents and supported prompt settings that define the installed guidance. [Instruction freshness checker](scripts/check-public-guidance.py) |
| Hook consent | A user’s approval of a hook in Codex. Installing a hook definition leaves this authorisation under the user’s control. [Hook governance](codex/docs/hooks-governance/codex-hook-runtime-policy.md) |
| Installation plan | The record binding the target, package and expected managed files. Its digest identifies the plan used for apply, check and rollback. [Installer](codex/scripts/install-codex.py) |
| Machine bindings | Private inputs that adapt reusable policy to a workstation, including local paths and reviewed machine settings. [Migration boundaries](MIGRATION.md#codex-runtime-boundary) |
| MCP server | A tool provider registered with Codex through Model Context Protocol. Registrations can come from explicit configuration or an application-owned catalog. [Architecture](ARCHITECTURE.md) |
| Project trust | Codex’s recorded trust setting for a project path. The installed configuration carries reviewed entries forward. [Installer](codex/scripts/install-codex.py) |
| Readiness receipt | Evidence bound to a particular change and workflow phase, such as a pull request’s current commit, checks and reviews for merge readiness. [Git and release governance](codex/instructions/agents/16-git-and-release.md) |
| Runtime | The active Codex files and local state on a machine, typically under `~/.codex`. [Migration boundaries](MIGRATION.md#codex-runtime-boundary) |
| Staging preview | A copy of selected defaults in an existing disposable home for inspection before installation. [Preview the defaults](README.md#quick-start-preview-the-defaults) |
