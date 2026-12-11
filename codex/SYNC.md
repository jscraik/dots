# Use Codex in ChatGPT Desktop on a Mac

Use the same reviewed Dots revision on each Mac. ChatGPT Desktop supplies the
Codex runtime. Each Mac keeps its own sign-in, project paths, plugin installs,
automations and hook approvals.

When using 1Password beta Environments, connect the environment on each Mac
through 1Password. Check the runtime endpoint with `test -p "$HOME/.codex/.env"`.
Leave the FIFO and its backing connection in place during sync, backup and
rollback. Never open it for a configuration comparison. Keep the explicit
credential-path denies in the network-enabled permission profiles.

Keep private storage paths and private service access in the account that
uses them. Before a Dots or Desktop update, record the effective settings in
that account's private installation state. After the update, check the same
storage path, service registration, domain and FIFO deny in Desktop. The
current installer still uses its private bindings for those settings. A new
installation must pass that readback before it can replace the previous one.

> **Local approvals required.** On first install, open the intended private
> checkout in ChatGPT Desktop and review its project-trust prompt on this Mac.
> Review the enabled Dots hooks in Desktop. Project trust and hook approval
> are separate decisions. Until Desktop recognises the required approvals and
> both fresh-thread probes below pass, record **Awaiting local approval** or
> the specific failed check. A successful file copy alone leaves setup pending.

Use the same checkout path when reviewing trust and running the two probes.
If a command reports `hook fixture admission failed` for `field=cwd`,
compare Desktop's selected checkout with the command's working directory.
A linked worktree can have a different path and require its own local review.

Before applying, run this in the reviewed checkout to see the events and
commands you will be asked to review. On an update, set `previous_revision`
to the last verified full Dots revision on **this Mac** and run the diff as
well. Inspect changed handlers and helpers even if the command text is identical.

```sh
printf '%s\n' 'Review project trust and the following hooks in ChatGPT Desktop on this Mac.'
jq -r '.hooks | to_entries[] | .key as $event | .value[].hooks[] | [$event, .command] | @tsv' codex/templates/hooks.json
```

For an update with a known installed revision:

```sh
git diff --name-status "$previous_revision" HEAD -- codex/config.toml codex/templates/policy-bundle.json codex/templates/hooks.json codex/hooks codex/scripts
```

## Set up the Mac

1. Sync the [workstation files](../mise/SYNC.md). Install ChatGPT Desktop in
   `/Applications/ChatGPT.app` using the [official download](https://chatgpt.com/download/).
   Check the [macOS requirements](https://help.openai.com/en/articles/9275200-downloading-the-chatgpt-macos-app)
   and open Codex in the app.
2. From Terminal, record the Desktop build and compare the app and its embedded
   runtime architectures with `uname -m`. Use a native shell on Apple silicon.

   ```sh
   uname -m
   sw_vers -productVersion
   app=/Applications/ChatGPT.app
   plutil -extract CFBundleVersion raw "$app/Contents/Info.plist"
   /usr/bin/codesign --verify --strict -R='anchor apple generic and certificate leaf[subject.OU] = "2DC432GLL2"' "$app"
   /usr/bin/lipo -archs "$app/Contents/MacOS/ChatGPT"
   /usr/bin/lipo -archs "$app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
   "$app/Contents/Resources/codex-cli/bin/codex" --version
   ```

3. Prepare the native [protected hook tools](../docs/installation.md#protected-hook-tools-prerequisite)
   and this Mac's private bindings. From a clean checkout at the selected
   revision, use the [managed installer](../docs/installation.md). Review
   the plan against the folder inventory below. Apply and check the same
   plan digest. Retain the predecessor and rollback inputs. Use the
   [adoption procedure](../docs/installation.md#adopt-an-unmanaged-first-installation)
   for an existing unmanaged home. Install selected plugins through Desktop
   and grant changed hooks consent on this Mac.

## What each Mac gets

Cloning the selected revision brings all nine tracked `codex/` folders to
`~/dev/dots/codex/`. A full installation publishes six of them as real
directories under `~/.codex/`. Use the installer so each copy includes
the nested files and generated inputs that belong to that Mac's package.

| Dots folder | Destination on the Mac | Contents |
| --- | --- | --- |
| [hooks/](hooks/) | `~/.codex/hooks/` | Hook handlers and the prepared manifest. Desktop also reads the top-level `~/.codex/hooks.json`. |
| [scripts/](scripts/) | `~/.codex/scripts/` | Packaged helpers, their runtime dependencies and required fixtures. |
| [instructions/](instructions/) | `~/.codex/instructions/` | Shared guidance, including nested instruction modules. |
| [schemas/](schemas/) | `~/.codex/schemas/` | Configuration, hook and workflow schemas. |
| [model-catalogs/](model-catalogs/) | `~/.codex/model-catalogs/` | Model definitions referenced by the shared profiles. |
| [rules/](rules/) | `~/.codex/rules/` | Reviewed workflow guidance and the execution rules prepared from `templates/rules/`. |
| [agents/](agents/) | Dots checkout | Shared report templates, schemas and evaluation examples. Desktop owns the separate `~/.codex/agents/` directory on each Mac. |
| [docs/](docs/) | Dots checkout | Hook governance references. |
| [templates/](templates/) | Dots checkout and installer inputs | Sources for policy, manifests, executable rules and the installation map. The installer publishes their outputs at the paths above and below. |

The full install also publishes `AGENTS.md`, `config.toml`, `hooks.json`
and seven `*.config.toml` profiles under `~/.codex/`. The installer writes
`.dots-package.json` locally to identify the package. The
[shared TOML](config.toml) is the source for portable settings. During machine
preparation, the installer verifies a verbatim copy in private staging and
uses Desktop to add reviewed account settings. Apply publishes the prepared
config atomically. Keep the prepared plan and its retained predecessor for
recovery. [Local approval and update procedure](../ALGORITHM.md#local-approvals-on-first-install-and-dots-updates)

Desktop keeps its live `agents/`, `automations/` and `usage-data/` on each
Mac, along with sessions, sign-in, caches and native consent. Install the
same selected plugins and skills through their owning installer and compare
their enabled state in Desktop. Register any intended schedules on their
chosen Mac. Copying those stores from Studio would also copy its private state.

## Verify the folder inventory

From the checkout root, list the source folders and the planned destinations
for the selected revision. The [projection map](templates/projection-map.json)
also identifies the profile files and Desktop-owned directories.

```sh
git ls-tree -d --name-only HEAD:codex
git rev-parse HEAD:codex
jq -r '.codex_projection[] | [.name, .target] | @tsv' codex/templates/projection-map.json
```

After a full install, use the state directory and reviewed plan digest from
that Mac's preparation to verify the installed contents. Set `state_dir`
and `plan_digest` to those two values before running the check.

```sh
python3 -B scripts/install-codex.py check --state-dir "$state_dir" --plan-digest "$plan_digest"
```

A missing folder, stale nested file or unexpected link needs investigation
before marking the Mac synced. Record the verified Dots revision and the
`HEAD:codex` tree ID on each Mac. Matching tree IDs cover every tracked file
and subfolder in the source. A passing install check ties each Mac's installed
files to its prepared package, including native bindings such as
`scripts/.hook-toolchain.json`. After the folder check, verify that Desktop
loads the policy and hooks in a fresh thread.

## Check a Desktop update or hook change

| What changed | What to do on this Mac |
| --- | --- |
| Fresh install or newly selected private checkout | Open that checkout in Desktop. Review the exact path and the requested hooks. Keep declined or deferred approvals local and report which feature is pending. |
| Dots revision, with identical Codex configuration and hook implementation | Leave the live TOML and its recognised local approvals in place. Check the new revision's managed files and rerun both probes. |
| Canonical TOML, hook definitions or handler code | Before applying, show which hooks were added, changed or removed and whether replacing the TOML will displace local project trust or consent. Save the existing local file privately. After the copy, read back the selected project and the loaded hooks. Review changed code even when its manifest command stayed the same. Reapprove in Desktop where required. |
| Desktop app build only | Keep the installed Dots files. Reopen the checkout, inspect the hooks loaded for the new thread, and run both probes. Review locally if Desktop again requires consent. |

In the verbatim-copy design the shared TOML contains no private project
approvals or hook trust hashes. An exact replacement can therefore clear
entries that Desktop stored in the old file. Tell the operator **before**
replacing it, then report only outstanding actions on readback. A removed
hook must disappear from the loaded set. Keep a prior refusal or revocation
in effect. A private backup is for recovery and grants no new consent.
The current managed installer uses the review procedures below.

1. Identify the installed Desktop build using the commands above. Read
   `~/.codex/.dots-package.json` and follow its `state_dir`. A full install
   has a plan and result. A hook-only release has a `hook-plan.json` that
   records its source revision and predecessor. Follow the predecessor for
   the base policy revision. Keep both identities when diagnosing drift.
2. Open a **new Codex thread in ChatGPT Desktop** in the trusted Dots checkout.
   Ask it to run `git status --short`, then separately `cd .; git status --short`.
   Record two passes when Git exits 0 and PreToolUse denies the compound
   command before the shell starts. For an unexpected denial during normal
   work, record the exact command and checkout. Use the shell tool's working
   directory option for ordinary Git commands. If the compound command runs,
   compare the installed
   `features.hooks` setting with the sealed policy and inspect this Mac's
   native hook approvals. Recheck the fresh thread after a reviewed repair.
   For loaded-hook inspection,
   use the [thread-specific discovery procedure](../docs/installation.md#first-machine-installation-candidate).
3. If Desktop changed a registration or preference, use the
   [Desktop review procedure](../docs/installation.md#desktop-restart-compatibility-candidate).
   For a planned Dots update, use one reviewed full revision for policy,
   folders and hooks. If the installed receipt identifies an older
   [hook-only release](../docs/installation.md#hook-only-updates), use its
   own check and predecessor records during migration. A hook-only check
   covers that release's targets. Verify the full installation before
   reporting cross-Mac parity.
