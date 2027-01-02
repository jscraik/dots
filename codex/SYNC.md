# Codex in ChatGPT Desktop on macOS

Use this guide for a clean install, an upgrade from Dots or a read-only
audit. It is self-contained. The vanilla setup uses native Codex with
a small set of personal defaults, three working agreements and 14 Git
rules. No Dots daemon, installer, global guard or custom sandbox profile.

## Identify the target

Confirm the authorised Mac, account, operation and optional integrations.
Without installation authority, use the read-only audit route below. Work
as the owner in native zsh. Stop the affected step on any failed check,
Rosetta or an unexpected target.

```zsh
dots_native() {
  case "$(/usr/bin/uname -sm)" in
    'Darwin arm64') prefix=/opt/homebrew; platform=macos-arm64 ;;
    'Darwin x86_64')
      local translated
      translated=$(/usr/sbin/sysctl -in sysctl.proc_translated) || return 1
      [[ -z $translated || $translated == 0 ]] || return 1
      prefix=/usr/local; platform=macos-x64 ;;
    *) return 1 ;;
  esac
  print -r -- "$platform $prefix"
}
dots_native
```

Check the OS and date with `sw_vers -productVersion` and `date +%F`.
If Homebrew is present, verify `brew --prefix` matches the result above.
Resolve executables on this Mac. Never copy binaries between architectures.

## Read-only audit

If the requested operation is an audit, follow this route even if you
have installation authority:

1. Run the native architecture, OS, date and Homebrew prefix checks above.
2. If ChatGPT is installed, use only the version, signature and architecture
   checks in the [app bundle inspection block](#prepare-desktop). Check the
   verified bundled CLI's version and where the shell resolves `codex`.
   Record missing or incompatible components.
3. Inspect the intended Codex home's relevant settings, instructions, rules
   and hook registrations, following the privacy limits in
   [Inspect before changing anything](#inspect-before-changing-anything).
   Note managed policy, overrides and suspected Dots entries without
   executing hooks or changing settings.

Skip app installs and updates, sign-in, Desktop initialisation and creation
of staging or rollback directories. Return a redacted report of findings,
blocked checks and proposed changes, then stop before staging, uninstalling
or applying anything.

For an authorised install or upgrade, continue below and check each command
before proceeding.

## Prepare Desktop

Check [Mac requirements](https://help.openai.com/en/articles/9275200-downloading-the-chatgpt-macos-app)
and [Intel support](https://help.openai.com/en/articles/20001756-end-of-intel-mac-support-for-chatgpt-and-codex)
before changing software. The documented minimum is macOS 14.

- **Apple silicon** — use the native arm64 build or a universal build with arm64.
- **Intel** — require x86_64 in both executables. Confirm a compatible
  replacement is available before touching an existing installation.
  Official support ends **15 January 2027**, including the CLI and IDE
  extension. From that date default to audit only unless support changes.
  Preserve the working build and report the gap. An unsupported install
  or a move to another host needs a separate decision.

Use the existing signed app when suitable. For a new install use the
[official download](https://chatgpt.com/download/) in Applications.
For an authorised update save work, quit the app, retain the previous
signed build and use the native updater. Keep Gatekeeper enabled.
Leave sign-in and system permission prompts to the owner.

```zsh
app=/Applications/ChatGPT.app
bundled="$app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
plutil -extract CFBundleVersion raw "$app/Contents/Info.plist"
/usr/bin/codesign --verify --strict -R='anchor apple generic and certificate leaf[subject.OU] = "2DC432GLL2" and identifier "com.openai.codex"' "$app"
/usr/bin/codesign --verify --strict -R='anchor apple generic and certificate leaf[subject.OU] = "2DC432GLL2"' "$bundled"
/usr/bin/lipo -archs "$app/Contents/MacOS/ChatGPT"
/usr/bin/lipo -archs "$bundled"
```

Require successful signatures and the native architecture in both outputs.
If the bundle layout, identifier or signing team differs, verify the new
distribution before continuing. Run `"$bundled" --version` and compare
`command -v codex` and `codex --version` when available. Use the verified
bundled CLI below. Resolve any different shell CLI separately.

## Inspect before changing anything

1. Confirm Desktop and the CLI use the same intended home. Check
   `${CODEX_HOME:-$HOME/.codex}` and any managed policy. On a new Mac
   let the owner sign in and initialise Desktop once. Use a private
   staging directory from `umask 077` then `mktemp -d /private/tmp/codex-sync.XXXXXXXX`.
   Keep a separate, dated, owner-only rollback directory outside Codex
   and Git. Record the app build, file modes, hashes and absent targets.
2. Inspect only the relevant settings, instruction files, rules and hook
   registrations. Never dump the config or recursively copy the home.
   Never open, hash or copy `.env` (a 1Password FIFO), credentials, auth
   files, Keychain items, session contents or databases. Keep history,
   memories, storage links, worktrees, trust, approvals, caches, shell
   snapshots, installation IDs and runtime files on their original Mac.
3. Respect managed settings and nonempty `AGENTS.override.md`. Resolve
   unexpected symlinks, ownership, path conflicts and stricter policies
   before writes. Preserve unrelated settings and local additions. Check
   root keys, active profiles and project overrides for conflicting sandbox
   or approval settings. Never create `workspace-net` or `protected-workspace`.
   If saved chats still depend on either, keep the definitions and report
   migration separately. Never rewrite conversations.

## Uninstall the old Dots setup during an upgrade

Skip this section on a clean install. This removes the old Codex
customisations only. Keep ChatGPT, the CLI, Dots checkout, shell setup
and other apps. Never reset the Codex home. Plan now and execute only
at the switch in [Verify and apply](#verify-and-apply).

**Identify ownership.** Inventory active file and inline registrations,
rules and instruction sources before editing. Compare with a verified
backup or the previous guide at Dots `c3a32b1`. The following SHA-256
values identify its exact file blocks (UTF-8, LF, one final newline).
Hash only these named regular files after checking ownership and paths.
A filename or partial match alone proves nothing.

| Relative path | Previous SHA-256 |
| --- | --- |
| `AGENTS.md` | `b4afd3b4a9efaf729fb19dd53cfeca56a4b99adf53facb36a8cb2674e7859bcf` |
| `rules/dots.rules` | `4a1b915678331d5df575c27018837f0a3a97b235296fede646f63bd916998952` |
| `hooks/dots_guard.py` | `3ef7764eba8f1b7b5b9deca7cc6e393817396c467a97c07021681186ebdda45e` |
| `hooks.json` | `5e72c65957af2da900a974a5e5c516255191bb212b92278e051c41ebbd77a380` |

For older installer-managed Macs, check for `.dots-package.json` in the
active home and `~/.local/share/dots/instruction-updater/pending.json`.
An interrupted update blocks the switch. Preserve its recovery state.
Validate the receipt's owner and physical `state_dir` against this Mac's
private Dots state before consulting `origin.json`, `plan.json` and any
`hook-plan.json`. Reconcile the active revision, payload and current files.
Do not execute old scripts or follow unverified paths. If the chain is
incomplete, stop the migration and list the evidence needed.

**Prepare the removal list.** Explain which broad prompts, edit guards,
compound-command denials or other gates will disappear. Confirm migration
authority covers that loss. Record each change and its inverse, including
any verified Codex-specific updater or scheduled job that could reinstall
Dots. Leave unrelated jobs, shared tools and services alone. Verify a
private restore of the affected files in staging before retiring anything.

**Switch with all writers closed.** After the new rules are installed,
perform the following in order.

1. Keep verified Dots Codex writers paused. Remove only the old command
   entries for the verified handler from PreToolUse and PermissionRequest
   in `hooks.json` and the equivalent inline registrations. Inspect other
   events for older receipt-owned commands. Parse structured files,
   retaining sibling commands, matchers, other events, trust records and
   plugin hooks. Prune only newly empty Dots containers. Move an entirely
   Dots-owned hook file to rollback. Keep the shared hooks feature intact.
2. Install the merged config and working agreements. Replace only the
   verified old block, retaining local additions. Move verified old rules
   out of every active rules directory. In mixed files subtract only
   proven Dots entries. Never rename a backup to another active rule file.
3. Check remaining references across config, hook sources and jobs.
   Move the unused verified handler and any other proven, unreferenced
   Dots files to rollback. For a receipt install, retire the receipt last
   only after reconciling every managed item. Keep the old state and
   backups for recovery. Never bulk-remove scripts, instructions,
   automations, profiles or directories. Preserve uncertain or modified
   entries and report a partial migration.
4. Reparse changed files. Confirm no retired registrations, dangling
   commands or old rules remain active, and local additions still work.
   Check again after restart. If anything returns, identify the writer
   before retrying. Restore the old payload, handler and rules before
   registrations, then the receipt and previously active jobs on rollback.

## Stage the portable settings

Build a candidate from this target's own files. Merge only the keys below
into [config.toml](https://developers.openai.com/codex/config-reference/).
Put root keys before tables. Reuse existing tables, preserve comments and
avoid duplicate keys. Treat arrays as complete values. Review differences
before replacing any local filter. Preserve stricter filtering. Never
reintroduce shell variable injections, static tokens or copied runtime values.
The two feature flags are under development in the reference CLI.
Check support on the target before use. Record any gap. Do not weaken
permission checks to make a build pass.

```toml
approval_policy = "on-request"
default_permissions = ":workspace"

[shell_environment_policy]
ignore_default_excludes = false
exclude = ["AWS_*", "AZURE_*", "GCP_*", "OPENAI_ORG_ID", "OPENAI_ORGANIZATION"]
include_only = [
  "PATH", "HOME", "USER",
  "SHELL", "TERM", "TMPDIR",
  "LANG", "LC_ALL", "LC_CTYPE",
  "LC_COLLATE", "LC_MESSAGES", "LC_MONETARY",
  "LC_NUMERIC", "LC_TIME", "NODE_EXTRA_CA_CERTS",
  "CODEX_HOME", "CUA_REPL_ENABLED_SURFACES", "NODE_REPL_UNTRUSTED_ENV_ALLOWLIST",
  "NODE_REPL_TRUSTED_SERVICES", "NODE_REPL_JS_BANNER", "NODE_REPL_TRUSTED_RPC_ENABLED",
  "NODE_REPL_NODE_MODULE_DIRS", "NODE_REPL_TRUSTED_CODE_PATHS", "BROWSER_USE_TINYSKY_ENABLED",
]

[features]
request_permissions_tool = true
exec_permission_approvals = true

[history]
max_bytes = 104857600

[skills]
max_context_tokens = 10000

[apps._default]
default_tools_approval_mode = "prompt"
destructive_enabled = false
open_world_enabled = false
```

The allowlist carries variable names only. Let Desktop supply trusted
browser and Node REPL values. Leave `notify`, `sqlite_home`, project trust,
marketplace paths, per-tool approvals and app-managed settings local.
Keep 1Password MCP disabled. On a clean install leave it absent. If
already configured, check `enabled = false` without connecting or clearing
authorisations. Keep the SSH agent and CLI integration independent.

## AGENTS.md

Use this exact global content on a fresh install. For updates, merge once
and leave project policy with the project. Check [instruction precedence](https://developers.openai.com/codex/guides/agents-md/).

```markdown
For tasks that benefit from specialised guidance, consult the applicable installed skills, including their required procedures and references. Answer simple, self-contained questions directly when no specialised guidance is needed.

If a required read is truncated or incomplete, retrieve the missing sections in bounded chunks and verify coverage before relying on the guidance.

Before launching installed Chrome with Playwright on macOS, check for `CODEX_SANDBOX=seatbelt`. If present, follow the project's approved browser workflow or report the check blocked. Never bypass the marker or disable Chrome sandboxing.
```

## rules/git-safety.rules

Stage the following file verbatim. These [prefix rules](https://developers.openai.com/codex/rules/)
cover specific argument orders. They cannot cover every alias, wrapper,
remote, refspec or reordered flag. A missing match grants no authority.
Keep native sandboxing, review and signing safeguards.

```python
prefix_rule(pattern=["git","reset","--hard"],decision="forbidden", justification="Use a scoped restore from a verified recovery point.")
prefix_rule(pattern=["git","push",["--force","-f","--mirror","--no-verify"]],decision="forbidden",justification="Preserve review and history.")
prefix_rule(pattern=["git","push","origin",["--force","-f","--mirror","--no-verify"]],decision="forbidden")
prefix_rule(pattern=["git","commit",["--no-verify","-n"]],decision="forbidden")
prefix_rule(pattern=["git","branch",["-d","-D"],["main","master","develop"]],decision="forbidden")
prefix_rule(pattern=["git","clean",["-f","--force","-fd","-df","-fx","-fdx","-ffdx","-xdf","-dxf","-xfd","-fxd","-dfx"]],decision="forbidden")
prefix_rule(pattern=["git","push","origin","HEAD",["--force","-f","--mirror","--no-verify"]],decision="forbidden")
prefix_rule(pattern=["git", "reset", ["HEAD", "HEAD~1", "--quiet", "-q"], "--hard"],decision="forbidden")
prefix_rule(pattern=["git", "-C", ".", "reset", "--hard"],decision="forbidden")
prefix_rule(pattern=["git", "--no-pager", "reset", "--hard"],decision="forbidden")
prefix_rule(pattern=["git", "branch", ["--delete", "-df", "-fd"], ["main", "master", "develop"]],decision="forbidden")
prefix_rule(pattern=["git", "branch", "--delete", "--force", ["main", "master", "develop"]],decision="forbidden")
prefix_rule(pattern=["git", "clean", ["-d", "-x", "-X", "-q", "--quiet"], ["-f", "--force"], "--"],decision="forbidden")
prefix_rule(pattern=["git", "clean", ["-ff", "-ffd", "-fdX", "-fX"], "--"],decision="forbidden")
```

## Verify and apply

Stage the working agreements as `AGENTS.md` and Git rules as
`rules/git-safety.rules` under the staging root. From there run the following with the verified `bundled`
variable still set. The Git arguments are **checker input only**.
Never execute them separately.

```zsh
"$bundled" execpolicy check --rules rules/git-safety.rules -- git reset --hard
"$bundled" execpolicy check --rules rules/git-safety.rules -- git reset HEAD~1 --hard
"$bundled" execpolicy check --rules rules/git-safety.rules -- git -C . reset --hard
"$bundled" execpolicy check --rules rules/git-safety.rules -- git --no-pager reset --hard
"$bundled" execpolicy check --rules rules/git-safety.rules -- git push --force
"$bundled" execpolicy check --rules rules/git-safety.rules -- git push origin -f
"$bundled" execpolicy check --rules rules/git-safety.rules -- git push origin HEAD --mirror
"$bundled" execpolicy check --rules rules/git-safety.rules -- git commit -n
"$bundled" execpolicy check --rules rules/git-safety.rules -- git branch -D main
"$bundled" execpolicy check --rules rules/git-safety.rules -- git branch --delete master
"$bundled" execpolicy check --rules rules/git-safety.rules -- git branch --delete --force develop
"$bundled" execpolicy check --rules rules/git-safety.rules -- git clean -fdx
"$bundled" execpolicy check --rules rules/git-safety.rules -- git clean -x -f -- sample
"$bundled" execpolicy check --rules rules/git-safety.rules -- git clean -ff -- sample
"$bundled" execpolicy check --rules rules/git-safety.rules -- git status --short
"$bundled" execpolicy check --rules rules/git-safety.rules -- git restore --staged -- sample
"$bundled" execpolicy check --rules rules/git-safety.rules -- git reflog show
"$bundled" execpolicy check --rules rules/git-safety.rules -- git clean -nd
```

Expect 14 forbidden decisions then four empty match lists with this
file alone. Repeat with all candidate rule files using additional
`--rules` arguments. Inspect unexpected matches. Preserve stricter policy.

Parse the complete staged TOML with a TOML parser. In a separate empty
temporary Codex home containing only the portable settings, guidance and
rules, run `CODEX_HOME="$stage" "$bundled" features list` from outside
any project, setting `stage` to that absolute temporary home first.
Check warnings and feature availability. Do not copy login state.
Review the redacted diff and verify only intended changes remain.

Close Desktop and other Codex writers before switching. If the updating
agent runs in that home, hand off the prepared switch to a separate
Terminal session and resume verification after restart. Never kill the
current session. Back up only affected regular files privately with
permissions and verify the copies against their sources. Recheck hashes
for concurrent edits. Use owner-only directories and atomic same-directory
replacements, mode 0600 for files. Skip unchanged files. Install the new
rules before retiring old protections. For an upgrade follow the
[uninstall sequence](#uninstall-the-old-dots-setup-during-an-upgrade).
For a clean install put the staged config and guidance in place. Repeat
the policy checks in place.

## Desktop preferences and integrations

Use native settings for the following personal preferences when requested.
Keep existing local choices on upgrades unless the owner requests parity.

- Git branch prefix `codex/`, draft PRs on, detached reviews, automatic
  worktree cleanup on with 10 retained. Check repository exceptions.
- The reference Mac enables memories and Computer History. Confirm privacy
  consent separately on each Mac before enabling either. Never import data.
- Prefer account plugins on the correct signed-in account. Verify the
  intended release and skill discovery after restart. For a supplied
  private offline bundle verify its provenance and checksums, keep the
  extracted marketplace in a permanent folder and use `sh Install.command`
  there for selected missing plugins. Avoid `ALL`, duplicate hosted copies
  and overlapping legacy Emil skills. Never copy caches or absolute skill
  exclusions. Preserve local skills and verify replacements before retiring any.
- Inventory integrations individually. Restore only requested connections
  using native OAuth or the target's existing credential provider.
  Check GitHub, Linear, Mobbin, Tessl Docs, OpenAI Developer Docs, Aikido,
  Codex Repo, shadcn, Safari and Desktop Node REPL where applicable.
  Verify native mise-managed tools and app paths first. Preserve server
  restrictions. Report missing authentication once and stop retries.
  Never probe 1Password MCP or grant broad disk access.

For Git workflow parity use the following native fields. Review existing
text before changing it. Keep these prompts out of global AGENTS.md.

### Git → Commit instructions

```text
Write a short imperative subject describing the diff. Follow any supplied commit convention. Add a brief body only when the reason or impact needs explanation. Omit unsupported issue references, trailers, test claims and sensitive data.
```

### Git → Pull request instructions

```text
Use supplied target title rules. Otherwise write a short imperative title.

Use the effective target base template exactly, keeping headings, fields and tasks in order. Leave every box unchecked. Only if the template is missing, conflicting or unresolved, start the body with “Provisional draft” and identify the template gap. A shared example alone does not establish inheritance.

Explain impact, verification gaps, rollback and AI assistance within the existing fields. Never invent checks, approvals or readiness. Omit secrets and private paths.
```

### Code Review → Review instructions

```text
Review the diff against the trusted base and applicable repository instructions. For pull requests, use PR Shepherd’s PR Review and consult GitHub Governance when available. For my projects, check template drift against jscraik/.github and preserve stricter base requirements. For third-party contributions, follow the upstream owner’s rules.

Prioritise introduced regressions, security and privacy risks, data loss, compatibility and error handling. Lead with actionable findings in severity order. Cite the changed file and line, trigger, impact and smallest fix or regression test. Skip style-only comments. If no defect is supported, say so.

Separate confirmed findings from unverified feedback and testing gaps. Check signatures across all PR commits when required. Distinguish current-head checks and approvals from stale, dismissed or incomplete evidence. State what you could not verify. A clean review alone does not establish merge readiness. Keep the review read-only unless separately authorised.
```

## Accept or roll back

1. Restart Desktop. In fresh signed-in CLI and Desktop sessions check
   the effective home, `:workspace`, on-request approvals, global guidance
   and skill discovery. Use a disposable project with existing authority.
   Check a harmless local edit and test, then decline a scoped permission
   request. Confirm no out-of-scope write occurred. Never force a prompt
   by weakening policy. Report unobservable decisions as unverified.
2. Check a projectless chat and visibility of existing conversations
   without reading their contents. Check requested plugin skills and
   read-only MCP discovery, browser and Computer Use where available.
   Verify no repeated 1Password prompts. Do not trigger CI, publish a PR
   or run destructive probes. Repeat the audit and expect no further edits.
3. Report per Mac the architecture, OS, app and CLI builds, changed files,
   rollback location, passing checks, preserved differences and gaps.
   Distinguish CLI checks from Desktop results and physical Intel testing.
4. On failure, stop writers. Restore only this run's changes from verified
   backups, handler before registrations. Move newly created files aside
   only when unchanged since install. Preserve later edits and reconcile
   conflicts separately. Undo only newly added integrations and preferences.
   Restore the retained signed build if needed. Restart and recheck the
   previous behaviour before declaring recovery.
