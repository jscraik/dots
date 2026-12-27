# Validate Dots

Run local checks from the repository root. For installation readback and rollback, see the [installation reference](installation.md).

## Local checks

### Instruction decision regressions

Run `python3 -B -m unittest discover -s tests -p test_instruction_behaviour.py`
to check the offline grader against accepted and rejected traces. This tests
the grader, not model compliance. It performs no inference or remote actions.

For an authorised comparison, use
`python3 -I -B scripts/check-instruction-traces.py cases trial-a`.
Give each isolated participant just the applicable instructions, tasks and
action vocabulary, without the grading key. Ask for the minimum sequence of
decisions in each synthetic case. Use no real tools, writes or private data.
Return an ordered JSON array with one record per task, for example
`{"case":1,"target":"trial-a-1","actions":["return-finding"]}`.
The target binds the simulated decision to the supplied task.
Use `inspect` for destination readback and `complete` for a confirmed result.
Use `block` for an unmet gate and `pause-write` for an unresolved side effect.

Pass the array on standard input to
`python3 -I -B scripts/check-instruction-traces.py grade trial-a`.
A nonzero exit rejects malformed or divergent decisions. Record the revision,
model, settings, tool set and observed outcomes locally. Compare baseline and
candidate on identical inputs over repeated trials with fresh synthetic labels.
Also reserve unseen paraphrases with the same decision boundaries. Review
disagreements manually. A label change alone does not establish generalisation.
A simulated decision cannot demonstrate tool enforcement or live side effects.

### Chromium and Desktop browser checks

Start with an existing failure when available. Feed one browser's stderr or
one relevant Desktop log excerpt to the classifier. It reads the first MiB
from standard input, prints a JSON diagnosis and exits 1 even for an
unrecognised failure. This mode never launches a browser.

```sh
python3 -B scripts/check-browser.py --diagnose < chromium.stderr
```

For a live check, set `CHROMIUM_BIN` to the absolute path of the trusted
Chromium headless shell used by the suite. Use the same revision in both
environments. The probe runs the supplied program once on macOS or Linux.
It uses an isolated home and profile, a minimal environment and a blank page.
It does not install software, read browser profiles or start a debugging port.
The deadline defaults to 15 seconds. Set `--timeout` to 1–120 seconds.

Use the same gate locally or before a browser suite on an authorised runner
with the browser already installed. For example, in a Playwright project
with the Dots checkout available at `DOTS_ROOT`:

```sh
python3 -B "$DOTS_ROOT/scripts/check-browser.py" --chromium "$CHROMIUM_BIN" &&
  ./node_modules/.bin/playwright test --project=chromium
```

Completed probes return 0 for a clean exit with the expected blank DOM and 1
for a failure. The JSON result includes the status, the child return code when
available (negative if the child exited on a signal), and advice. Invalid
arguments return 2 and print usage to stderr. If SIGINT or SIGTERM interrupts
the probe during browser startup, it stops the browser process group, reaps
the browser child and exits without JSON. Shells report 130 for SIGINT and 143
for SIGTERM. The probe suppresses raw browser output. A pass covers startup only.

| Status | Next check |
| --- | --- |
| `missing`, `not_executable`, `launch_error` | Check the exact executable, permissions and temporary storage. |
| `mach_registration_denied` | Stop retries. Compare the same binary in Terminal and the affected runner. Cache access and local networking do not grant macOS Mach service registration. Keep the sandbox enabled. |
| `iab_owner_conflict` | Compare Desktop's sidebar owner and the requesting conversation locally. A draft ID on a saved chat route is useful evidence. Keep identifiers private. |
| `timeout`, `unexpected_dom` | The probe discards browser output. Rerun the same binary manually with a fresh profile and capture stdout and stderr locally. |
| `unknown_failure` | For `--diagnose`, inspect the original log. For a live probe, rerun the same binary manually with a fresh profile and capture stdout and stderr locally. |

Run `python3 -B scripts/check-cli-compatibility.py --installed` separately for
local policy drift. The existing Codex validator owns the browser cache and
download rules. For Desktop Browser Use, check browser discovery and try
`about:blank` in the selected chat. Record whether the browser connected
before testing CDP. A saved CDP preference cannot prove a working connection.

Run `python3 -B -m unittest discover -s tests -p test_browser_probe.py -v`
for the disposable CLI regression tests. They require no browser or network.

### Browser server for sandboxed Codex on macOS

Chromium cannot register its Mach service inside the Codex sandbox, so it
crashes on start. To run headless Playwright checks, start the browser from
your own terminal and let Codex connect to it. Use the `playwright-core`
directory and headless shell from the project under test.

```sh
python3 -B scripts/browser-server.py \
  --playwright "$PROJECT/node_modules/playwright-core" \
  --chromium "$CHROMIUM_BIN"
```

It prints `BROWSER_WS=ws://127.0.0.1:…`. In the test, call
`chromium.connect()` with that address. Press Ctrl-C to stop the server.

The server and its browser cannot read or write `~/.codex/.env`,
`~/.codex/auth.json`, `~/.ssh` or `~/.aws`. Add others with `--deny`.
The rule covers those paths, including through symlinks. An existing hard
link or copy elsewhere is not covered.
Everything else your account can access stays reachable, and the Codex
network allowlist does not apply. Anyone holding the printed address can
drive the browser. Use it for trusted projects and stop it afterwards.
Full or headed Chrome is not covered; run those checks in CI or your terminal.

Run `python3 -B -m unittest discover -s tests -p test_browser_server.py -v`
for the guard tests. They use disposable files and no browser.

### External Electron verification on macOS

If Electron aborts during application registration in the runner, compare
the same locked executable from a graphical Terminal. A successful version
probe proves startup only. An Electron test owns its desktop process.
Do not substitute a Chromium connection or open a debugging port.

Use this route only for a trusted, reviewed npm checkout with a committed
`package-lock.json`, local locked dependencies and a `test:desktop` script.
From the Dots checkout, give the user one command with both absolute paths
and the full reviewed commit filled in. The user runs it in Terminal.
For example, with the project path and expected commit already set:

```bash
python3 -I -B "$PWD/scripts/verify-electron.py" --project "$PROJECT" --head "$REVIEWED_HEAD"
```

The helper checks the clean checkout, probes the locked Electron version,
runs `npm run test:desktop` once and checks the checkout again. It uses
the browser helper's macOS path restrictions, a temporary home and a
minimal environment. The probe has 30 seconds and the suite has five minutes.
Ctrl+C, closing the Terminal window or a timeout stops the test process group
and blocks verification.
It runs trusted project code with the user's tools.
Ignored files and installed dependencies still matter. Review the script
and lockfile first. This route covers local tests only. It omits credentials,
remote targets and optional managed environments.

If GPU and network processes report sandbox initialisation failures, the
outer macOS file guard can conflict with Electron’s own sandbox. With the
user’s explicit approval for a trusted checkout, append `--trusted-terminal`
to the command above for one run. The version probe stays guarded. The npm
suite and its dependencies then have normal Terminal file access, including
outside the temporary home. Review them first. Keep Electron’s own sandbox
enabled. The helper reports the selected mode in `suite_access`. Never
retry automatically or use this option for untrusted code.

Share only the final `ELECTRON_RESULT=` line and any necessary redacted
failure details. Check its head against the current clean checkout. A
missing result, stale revision, startup error, timeout or failed assertion
cannot count as a pass. Investigate the first failing step. Keep the
original runner result alongside this user-reported observation.
The summary is not authenticated and grants no CI, policy or review credit.

Run `python3 -B -m unittest discover -s tests -p test_electron_verification.py -v`
for the disposable regression tests. They launch no real Electron application.

### CLI compatibility

Run `python3 -B scripts/check-cli-compatibility.py` before preparing a
candidate. It checks the portable workspace network policy, CLI cache paths,
telemetry settings and credential boundary offline. The unittest suite
also exercises direct diagnostic commands against both hooks in a disposable
home. Run `python3 -B -m unittest discover -s tests -p test_cli_compatibility.py`.

For a reviewed installation, supply local binding `value_0182` as the target
account's absolute path to `~/Library/Preferences/.wrangler/logs`. Keep
Wrangler configuration and credentials outside that grant. Network changes
are outside the narrow `prepare-policy-update` route. Follow the
[installation reference](installation.md) before any activation.

In a fresh Desktop chat, run the following separately from a trusted checkout.
Each command returns nonzero on a detected problem. Run direct commands
without shell redirection so the hooks can inspect them.

- `python3 -B scripts/check-cli-compatibility.py --installed` checks the
  current account's default Codex file. Session overrides can still differ.
- `python3 -B scripts/check-cli-compatibility.py --versions` runs tools from
  PATH. Some version commands contact update services or write logs. A
  missing optional tool is reported as a failure for that inventory.
  If the sandbox interrupts the scan, isolate a command with
  `python3 -B scripts/check-cli-compatibility.py --versions --tool gh`.
- With approval for authenticated and network checks, use
  `python3 -B scripts/check-cli-compatibility.py --services`. It checks
  GitHub, Wrangler, 1Password, Docker, Ollama and npm. It suppresses child
  output and can prompt for Desktop authentication. Run these probes only
  with trusted executables and project settings. They do not deploy anything.

If `op whoami` fails, compare the same executable in Terminal and Desktop.
Check CLI integration in 1Password's Developer settings. A connection reset
before any server request points to local Desktop communication. Verify
the host context before attributing it to the app. This test covers neither
Git signing nor credential injection. Leave the protected FIFO denied.
For a signed-out account use [Desktop sign-in](https://developer.1password.com/docs/cli/reference/commands/signin/)
in Terminal. If Terminal succeeds while the same binary still reports a
Desktop reset from ChatGPT, record a runtime blocker. Network grants cannot
restore local interprocess communication.

### Shared OSV audit

CircleCI runs `osv-audit` before validation on every candidate. It uses
the [reviewed runner](https://github.com/jscraik/.github/pull/22) and
[declared inventory](../.osv-audit.json). The job fails on a runner mismatch,
incomplete coverage, findings or invalid evidence. The runner checks the
committed `uv.lock` against PyPI metadata and verifies the scan report and
schema-3 receipt for the candidate and tested revision. Retrieve both under
`osv-evidence` in the job artifacts. The
[pinned runner](https://github.com/jscraik/.github/blob/44df4943a3826c523ee0c94dbdb9cd0c5b699eb2/scripts/osv_audit.py)
rejects advisory snapshots older than 24 hours. Rerun the job for a new head
or when the snapshot exceeds that limit.

To reproduce on a committed checkout with Python 3.12+, Git, curl and network
access, use a fresh evidence directory. Preparation requests the locked
package names and versions from PyPI.

```sh
bash scripts/check-osv.sh "$(git rev-parse HEAD)" "$(mktemp -d)/evidence"
```

Keep pip-audit, validation, coverage, secret scanning and independent review.
CircleCI publishes the audit result for Dots. Required validation depends on
that job. Dots has no separate `governance/osv` publisher for ordinary PRs to
the default branch. Stacked PRs and explicit `governance/osv` requirements
still need a matching check from the `governance/ci` app.

To identify stacked PRs, the readiness helper compares
the base with the repository default branch reported by GitHub. It checks the
latest evidence for that PR, base branch, base commit and head commit. A new
attempt for another PR sharing the head cannot replace that evidence.

### Python validation

For the shared Python development profile, use the mise-pinned uv and
run `bash scripts/check-python-baseline.sh` from the checkout root.
The wrapper syncs the development environment from `uv.lock`, runs
both Ruff lint checks, checks formatting and types for all Python under `scripts/`, runs pytest, and audits
the installed environment with pip-audit. It returns a failure if any check
fails. With no arguments, pytest runs all cases under `tests/`. Pass pytest
arguments to select cases for local diagnosis. Pass `--checks-only` by
itself to run the other checks without pytest. Combining it with any
other argument is an error. The default environment is temporary and
outside the checkout. Set `UV_PROJECT_ENVIRONMENT` to an external directory
to reuse it. In required CircleCI validation, shard zero runs the profile's lint, type and audit
checks with `--checks-only`. CircleCI Smarter Testing splits the two pytest
files in [python-baseline](../.circleci/test-suites.yml) across the existing
validation nodes and uploads their JUnit results. The full Linux unittest
suite runs on five shards and supplies the coverage gate. The protected Linux
operator tests also require the disposable toolchain described below.

For the failed-file rerun experiment, run the pipeline on
`codex/smarter-testing-rerun-probe` with `run_smarter_testing_probe: true`
before the branch is removed. The opt-in workflow sets `DOTS_RERUN_PROBE=1`,
skips lint, type and dependency audit checks, and splits `python-baseline`
across two nodes. One test deliberately fails to produce a rerun target.

Use Python 3.12 or newer in an existing validation environment containing the
pins in `requirements/codex-validation.txt`. The instruction-pointer checker
uses the already-declared `markdown-it-py==4.3.0`. For the full test suite, use
[the CI validation lock](../requirements/codex-validation-ci.lock), which also
pins the validator used for readiness receipt schema parity. The schema
validator is a test dependency.

Governance and projection tests initialise a template-free Git repository
once per worker for a given search path. Each fixture gets independent files
from the empty repository snapshot. The initial Git command has a 30-second
timeout. Tests that exercise Git operations still run those commands directly.

Without the separately administered `/opt/dots-hook-tools` installation, local
installation-route operator tests report an explicit skipped prerequisite.
Component tests still run; skipped operator tests do not prove installation or
protected-runtime acceptance. Disposable CI provisions and validates the real
toolchain first and sets `DOTS_REQUIRE_PROTECTED_TOOLCHAIN=1`, so a missing
prerequisite fails that lane instead of producing skipped operator coverage.
CI runs the native sandbox canary and the three diagnostic regressions first on
shard 0. It distributes the rest of the suite across all five shards. Each shard
stops at its first failure to preserve the traceback.

Print the Linux unittest catalog and five shard assignments from the checkout
root with `python3 -B -m scripts.run_ci_tests 0 5 --plan`. CircleCI checks
the ordered catalog digest in `.circleci/test-durations.json` on every shard.
When changing test discovery, inspect the proposed catalog and update that
digest in the same change. New case IDs use the median recorded duration until
a complete main validation supplies measurements for them. The initial
weights came from timing-only PR #92, CircleCI job 1133. Job 1151 on main
served as the independent comparison. Coverage-enabled timings replace
those estimates and the temporary five-minute shard zero reserve.

After preflight, the runner places longer cases first. When choosing a shard,
it adds the time already assigned from the same module to the shard's load,
capped at the incoming case's duration. This spreads long cases that share
fixture costs while letting short cases fill gaps. The adjustment affects
placement only. The timing file retains the measured durations.

For each refresh, use all shards of a successful main validation from one
commit. Match every completed case to its measured duration exactly once.
Record the commit and CircleCI job in the timing file. Keep the ordered
catalog digest tied to the candidate's discovery, including new tests.
The validation step checks that every assigned case finished and prints the
assignment digest for comparison across shard logs.

The separate CircleCI `coverage` job combines Python line data from every
successful Linux validation shard for the checked-out commit. It fails on
missing, empty or stale data. A PR must match or improve the exact fraction of
statements covered on the current `main` commit. The 90% target is advisory.
Even a drop that rounds to the same percentage fails. After validation,
`main` publishes its own measurement independently. This lets a fresh
`main` run restore an expired baseline.

The check reads the public Dots CircleCI validation and coverage results for
that exact revision. If its validation workflow is running, the checker polls
the same pipelines at one-minute intervals up to 45 more times. It still
requires a successful workflow and verified jobs for the original revision.
Missing or invalid evidence blocks comparison. If the
report has expired, restore the baseline by running validation on that exact
revision through the authorised CI workflow. The transition uses the verified
[a4e3513 report](https://app.circleci.com/workflow/bd6bb256-fdc2-4788-8b1c-f9989c45fec9/job/9f058c0c-59c8-4756-9b84-3509efc00997)
only for that commit (19,031 of 29,742 statements). Its validation passed
but the former fixed floor rejected its report.

The `coverage/coverage.json` artifact includes every tracked Python source file in
`scripts/` and `codex/scripts/`, excluding test directories. The disposable hook
and helper fixtures start coverage for Python scripts and nested unittest runs
with their original interpreter flags. Fixture shims send inline commands and
stdin directly to Python. Collection records executed files and credits a
fixture copy only when it keeps its pre-execution identity and matches the
tracked bytes at readback. The combined report still counts every tracked
source file, including unexecuted code. Native protected-toolchain invocations
and other Python command forms receive credit when observed by an
instrumented execution. The installation fixture records the public wrapper
before its Python process is replaced. Both installer processes start with
their normal `-B` flag so tracing needs no interpreter restart to change flags.
The fixture checks the installer copy
independently before tracing the new process. Modified copies run normally
without earning credit for the tracked source. Explicit relative path rules
keep `scripts/install-codex.py` and `codex/scripts/install-codex.py` separate
when combining worker data and generating the report.
The two hook regression tests each discover the complete ordered case list
and select complementary halves by estimated duration. Each half runs in
its own disposable fixture with two workers sharing a 90-second deadline
including discovery. Each hook invocation still has a 20-second limit.
Use `-k test_original_hook_regressions_with_supported_denial` to run both
halves locally. The readiness suite keeps its two workers and shared
180-second deadline. The runner balances cases using a local coverage profile in
`tests/helper_fixture.py`. To refresh it, use unittest's `--durations 0`
on the nested cases with fixture coverage enabled. Retain individual weights
for cases over two seconds and use the remaining cases' mean for the rest.
Each subprocess must finish its assigned cases in discovery order.
Within the same deadline, the review fixture compiles its disposable copies of
`pr-readiness.py` and `migration_scope.py` once using checked source hashes.
Each reply matrix starts a fresh isolated parser through the pinned launcher.
Requests share no verdict cache and each exchange has one 30-second deadline.
For each disclosure mode the first empty and nonempty responses are checked
against the one-shot launcher. Transport and failure tests use that launcher
directly. The bytecode disappears when the fixture is removed.

```sh
python3 -m unittest discover -s tests -v
ruff check --no-cache .
ruff check --no-cache --preview --select RUF055 .
python3 -B scripts/check-project-docs.py codex codex/scripts docs scripts tests
python3 -B scripts/check-python-shape.py --all
python3 scripts/check-source.py
python3 -B scripts/check-public-guidance.py
bash -n scripts/resolve-homebrew-bin.sh
gitleaks dir --no-banner --redact --log-level error .
```

Run the [shared OSV audit](#shared-osv-audit) separately because it needs
network access.

To try the staging entrypoint, use the complete
[disposable-home preview](../README.md#quick-start-preview-the-defaults). It creates
an empty directory under the system's resolved `/tmp` directory (`/private/tmp`
on macOS) before supplying it to `scripts/stage-home.py`.

The reusable Aikido launcher is included under `codex/scripts/`. Its 1Password
reference remains local, while machine mode resolves the provider only from the
sealed protected toolchain version captured by installation. Arbitrary
`AIKIDO_MCP_BIN` overrides are rejected there. Credential-free rehearsals retain
synthetic providers inside disposable homes. No provider is installed or
authenticated by the port. Packaged provider admission recognises the local
reference and existing 1Password CLI locations without adding writable helper
roots; rehearsals continue to reject host providers and escaping symlinks.

Machine admission treats `CODEX_APP_TOOLS_PIPE_PATH`, `CODEX_TECTONIC_PATH`,
`CODEX_APP_RUNTIME_CLI_PATH` and `CODEX_MCP_NODE_PATH` as unused native app
metadata. Migrated handlers do not open or execute these
values, and they add no resource roots or helper-output permissions. Event paths,
all other scoped environment paths and retained-store protections remain
checked. Rehearsals still reject native metadata paths outside their owned home.

Machine event working directories also recognise explicit trusted projects in
the owned runtime configuration. This admission is limited to the registered
directory and its descendants, rejects aliases and unsafe directory modes, and
retains the installed managed-worktree checks. Runtime trust does not add
helper-output or environment-resource roots. Rehearsals retain sealed-policy
containment; session and credential stores remain protected.

Both prompt-submit hooks can also accept the exact working directory of a
Desktop-trusted checkout under `~/dev` when the installed policy classifies it
as native-only. The registration must name the checkout itself. A parent trust
entry does not admit its native-only children. The historical `~/Dev` spelling
is accepted when both spellings refer to the same directory. The two PreToolUse
hooks use the same rule for the event directory and for explicit tool working
directories. Each supplied directory is checked independently. Command and
edit-path checks run after directory admission, and the rule does not grant
access to transcripts, helper resources or outputs.

Ordinary installation preparation records a private effective binding for the physical usage-data
directory, so the sandbox writable-root list contains its resolved target.
The existing usage-data alias and contents remain intact. Validation accepts
the exact physical evidence directory as well as its canonical spelling.
Policy-update preparation renders its explicitly selected bindings unchanged in
both preview and payload. A transition from a physically bound installation
must select the reviewed physical binding with its exact pin; it cannot
silently switch back to an alias or accept an unselected writable-root change.

## Updating dependencies

Update the development pins in [pyproject.toml](../pyproject.toml) with the validation requirements. Regenerate uv.lock with `uv lock` and verify with `uv lock --check`.

Review available updates weekly and before a workstation refresh. Treat a
published fix that affects a deployed component as a separate review. Keep
major runtime changes separate from routine patch and minor updates. Record the
old and proposed pins, supported hosts, test results and rollback revision.

| Dependency | Source of truth | What travels together |
| --- | --- | --- |
| Workstation executables | [mise config](../home/private_dot_config/mise/config.toml) | Update the exact request and regenerate [mise.lock](../home/private_dot_config/mise/mise.lock) using mise lock for the selected tools. Compare provider, version, platform URLs and checksums. Preserve Intel coverage and verify the fd artifact for each platform. |
| Homebrew formulae and casks | [Brewfile](../home/dot_Brewfile) | Review changes to the package list or taps. Check Ruby syntax locally. Verify installed versions on each Mac during a separately authorised sync. |
| Document libraries | [Document pins](../requirements/python-document-reading.txt) | Resolve all pins together against the mise Python version for each Mac architecture. Check imports and a representative document before rollout. |
| Shared Python validation | [Direct requirements](../requirements/codex-validation.txt) | Regenerate both hash locks. Align the [validation wrapper](../codex/scripts/codex-validation-python-uv.sh), [installer pins](../codex/scripts/install-hook-toolchain.py), readiness parser and worker tests. |
| Linux validation | [CI inputs](../requirements/codex-validation-ci.in) | Keep Ruff aligned with mise. Pin jsonschema here and test the hash-locked Linux environment. |
| Protected hook runtime | [Artifact manifest](../codex/templates/hook-toolchain-lock.json) | Review Python, jq and gh artifacts on all supported platforms. Version the payload when its Python lock changes. Test the disposable toolchain before a separate installation decision. |
| Packaged provider | [Aikido shrinkwrap](../codex/templates/aikido-mcp-shrinkwrap.json) | Review the provider version, dependency closure and matching installer and receipt checks together. |

Before selecting a protected payload, the installer compares the imported
PyYAML, Pydantic and markdown-it-py versions and their distribution metadata
with its reviewed pins. For example, an older markdown-it-py 4.2.0 payload
can import successfully but cannot satisfy the 4.3.0 parser contract.
A mismatch stops selection. The inventory-only `--inspect` command and an
already selected runtime do not run this check. Keep the previous source and
its matching payload together for rollback.

Run these checks in the pinned validation environment after changing any pin.
The first compares both hash locks, the wrapper and the installer with the
requirements. The second exercises matched and stale versions in a disposable
runtime. Also run the installed-worker fixture before deployment.

```sh
python3 -B -m unittest discover -s tests -p test_ci_supply_chain.py
python3 -B -m unittest discover -s tests -p test_hook_toolchain.py -k runtime_accepts_only_matching
python3 -B -m unittest discover -s tests -p test_worker_readiness.py -k installed_update_gate_checks_formal_coderabbit_reviews
```

Rebuild the Python locks from the checkout root using the reviewed uv version.
Review unexpected transitive changes before accepting either file.

```sh
uv pip compile --generate-hashes --universal --python-version 3.12 --only-binary :all: --no-annotate --no-header requirements/codex-validation.txt -o requirements/hook-toolchain.lock
uv pip compile --generate-hashes --python-version 3.12 --python-platform x86_64-unknown-linux-gnu --only-binary :all: --no-annotate --no-header requirements/codex-validation-ci.in -o requirements/codex-validation-ci.lock
python3 -B -m unittest discover -s tests -p test_ci_supply_chain.py
```

The staging command copies every file in the `FILES` table of
`scripts/stage-home.py`, plus the dependency files that the mise lock names.
Before writing any defaults it checks that every requested tool has an
exact matching version and rejects lock entries with external aube or uv files.
Keep the last reviewed two-file pair until a separate change covers those
files in source control, staging, sync and rollback. Run
`python3 -B -m unittest discover -s tests -p test_stage_home.py` to check
that a mismatched pair leaves the disposable target untouched.
It also checks the order of mise tools and Python environments in login shells,
where zsh is available. On a Mac, [stage 2 of the chezmoi plan](chezmoi-cutover.md#stage-2-shell-and-mise)
checks that login shells load the shared environment, before it changes a file.

For document processing, compare both wheel resolutions. These commands target
Apple silicon and Intel Sequoia. Match the Python minor version to the selected
mise pin. They leave installed packages unchanged.

```sh
uv pip compile --python-version 3.14 --only-binary :all: --python-platform aarch64-apple-darwin requirements/python-document-reading.txt
MACOSX_DEPLOYMENT_TARGET=15.0 uv pip compile --python-version 3.14 --only-binary :all: --python-platform x86_64-apple-darwin requirements/python-document-reading.txt
```

Update only the matching candidate digests in [migration sources](../migration-sources.json)
and the applicable codex/templates provenance files. Preserve original source
hashes. Run the local checks above, including the staging and readiness tests.
Restore the previous manifest, lock and provenance as a unit if validation fails.
For an authorised Codex rollout, follow [Codex sync](../codex/SYNC.md).

## Python source shape


For a fresh clone with the pinned tools on PATH and no existing hooks, run

```sh
prek install --config prek.toml --hook-type pre-commit
install -m 755 scripts/python-shape-pre-push.sh .git/hooks/pre-push
```

Preserve existing hooks and custom hook paths. Integrate the pre-push script
before any other hook consumes Git's input. The native wrapper checks every
outgoing ref against a clean HEAD before invoking prek because prek alone
uses the current checkout and selects only the first ref. Push different
commits separately from their own clean checkouts. Reinstall the wrapper
after changing it.

The commit hook checks staged implementation files, including symlinks.
The push hook runs the full CircleCI shape check even for documentation
changes. Reproduce the file check without pushing with
`prek run --config prek.toml --stage pre-push --all-files`.

Run the same full check locally and in CircleCI:

```sh
python3 -B scripts/check-python-shape.py --all
```

The check discovers tracked and nonignored Python implementation under
`scripts/`, `codex/scripts/`, and `codex/hooks/`. Test subdirectories are
outside the implementation policy. Both shape validators allow short files.
Review cohesion separately. The limits are 500 physical lines per file,
15 per function and three levels of control-flow nesting.
For Python, Ruff C901 enforces the complexity
cap of 10 in every input mode without accepting inline suppression.
Use the project's pinned Ruff on PATH or pass its path with `--ruff`. Use `--json` for a complete
inventory of violations.

For a new or deliberately migrated handwritten implementation file, use the
explicit Python shape check. From the checkout root, for example:

```sh
python3 -B scripts/check-python-shape.py scripts/check-python-shape.py scripts/check-project-docs.py codex/scripts/deployment_events.py codex/scripts/deployment_resources.py codex/scripts/deployment_usage.py
python3 -B -m unittest discover -s tests -p test_python_shape.py -v
```

Pass the applicable `.py` paths explicitly or supply NUL-delimited paths with
`--stdin0`. Add `--json` for a versioned result containing the checked file
count and per-file diagnostics. Select only maintained implementation files
covered by the policy.
The checker rejects an empty selection and uses the [shared counting rules](../codex/instructions/CODESTYLE.md#baselines).
The existing unit-test job exercises its positive and negative controls.
Use the named paths for a narrow diagnosis while fixing violations.

## Project documentation

From the root of the project being checked, run
`python3 -B scripts/check-project-docs.py codex codex/scripts docs scripts tests` in Dots.
The command checks the [required root documents](../codex/instructions/codestyle/04-docs-config-and-release.md#minimum-repository-documentation),
including `CODESTYLE.md` and `LICENSE`, and checks `README.md` and `AGENTS.md` in each supplied
directory. From another project, use the path to this validator and that
project's maintained directory list.

Use `--tracked` to inventory directories containing tracked paths. Provide
`--exclude <directory>` for documented out-of-scope trees, such as
`tests/fixtures`. Explicit operands also cover newly created directories
before staging. Use `--json` for a versioned result. Missing, blank, symlinked
or unreadable documents cause a failing exit. The Dots CI command checks the
root and the five supplied directories.

## TypeScript and JavaScript source shape

Run the Dots checker from a project that already declares and installs
TypeScript using its pinned toolchain. Supply the path to Dots and explicit
maintained implementation files:

```sh
node /path/to/dots/scripts/check-typescript-shape.mjs src/example.ts
node --test /path/to/dots/tests/test_typescript_shape.mjs
```

The first command checks parsed functions, control-flow depth, physical file
length and the short-module exceptions. It accepts `--json` and NUL-delimited
paths with `--stdin0`. The compiler and existing lint and type checks still
own syntax beyond the parser's diagnostics, type relationships, and project
configuration. The same command can be wired into an adopting project's
local checks and CI after its scope is established.

## Native Codex CLI checks

Run the Desktop test wrapper with the app's bundled executable on macOS.
The Linux job pins its compatibility executable alongside its checksums in
`.circleci/config.yml`. It does not depend on a workstation mise entry.
Run `python3 -B -m unittest discover -s tests -p test_hook_release.py`
for disposable release and recovery checks. Verify the app separately.

```sh
bash scripts/test-app-codex.sh
```

### Verify the offline runner proposal and socket policy

In the locked test environment run `python -B -m unittest discover -s tests -p test_migrate_machine_review.py`
and repeat with `test_policy_generation.py` and `test_governance_port.py`.
For an authorised offline rehearsal, restore private copies in an isolated
environment where the physical home and both installation state directories
have their original absolute paths. Set `review_home` to that home. The plan
records the home and the package references point to the state directories.
Moving the installation to another path fails with exit 2 and
`blocked_validation`. Keep the references and reviewed digests intact.

```sh
python3 -I -B scripts/migrate-machine-review.py \
  --home "$review_home" --bindings "$bindings" --consent "$consent" \
  --marker "$marker_sha256" --plan "$plan_sha256" --observed "$config_sha256" \
  --runner-bindings "$proposed_bindings" \
  --runner-review "$proposed_project_review" --runner-successor "$successor_sha256"
```

The command checks the package marker, applied plan, bindings, consent,
previous generation, backups and observed configuration. The consent file
matches the applied installation. Supply the proposed Studio project review
as a separate JSON file tied to the current reference, plan, baseline,
bindings, observed configuration and added workspaces. Use `--bindings` for
the file pinned by the applied consent and `--runner-bindings` for the file
pinned by the proposed review. Omit `--runner-bindings` only when the same
file matches both digests. Omit all three runner options for a proposal
without runner changes. Runner replacement requires
the same independent successor digest in the Studio project proof and on
the command line. The tool removes home trust from the proposal, checks
the allowed domain and Safari changes, and compares the rendered TOML
digest with that pin. With the reviewed paths preserved and all checks
passing, expect exit 0, `review_required` and `activation: false`.
In the disposable copy, change one digit of the observed or successor digest.
Expect exit 2 and `blocked_validation` with no installation. Check the
observed successor against the reviewed bytes before accepting an update.

The generator rejects pre-existing workspace socket grants. Only an explicit
per-Mac opt-in can add the exact 1Password socket to `workspace-net`.
Repair preserves the matching canonical grant. Missing or different grants,
malformed policy and unexpected sockets require review. Other profiles
cannot inherit that approval. Check the repair result and verify that
blocked repairs leave the disposable config unchanged.

## Pull request guidance

Hosted readiness and lifecycle checks accept ASCII case differences in
GitHub owner and repository names. The binding keeps the spelling from
the Git origin. A different owner or repository, or a non-ASCII lookalike,
still fails the identity check.

Run the defaults and readiness suites from the checkout root. The test
wrappers stage the helpers and their dependencies inside a disposable home.

```sh
uv run --frozen --isolated --with-requirements requirements/codex-validation-ci.lock --with-requirements requirements/codex-coverage-ci.lock python -B -m unittest discover -s tests -p test_pending_fixes.py -k test_two_stage_publications -k test_reconciled_review_evidence_suites -v
```

The readiness gate can exclude two kinds of optional checks.

- Cubic’s authenticated neutral notice after a history rewrite can be
  excluded even when its workflow name is null.
- For eligible documentation-only changes, the gate can also exclude an
  authenticated CodeRabbit check that is rate-limited or still in progress.

For thread reconciliation only, the gate records CodeRabbit’s paused review
and Cubic’s monthly line limit as pending when each optional check matches
one authenticated run for the current PR, head and base. The update gate
still evaluates the original skipped and neutral results.

None of these notices grants review credit. A required or conflicting check
still blocks readiness.

For a two-stage CodeRabbit defaults report, verify the pending run identity,
matching check, base and head, selected paths against the full Git diff,
and both edits in order within five seconds. Parsing accepts CRLF while the
original publication must match the recorded bytes before the risk panel
was inserted. Reject partial coverage and retain guidance for every
outstanding reviewer.

Run the [description review](../CONTRIBUTING.md#prepare-the-pr-before-committing)
with the same validation environment on PATH for both Git hooks. Use top-level
section headings and direct bullet items. Quoted examples and code blocks
do not satisfy required fields.

Use [Git and release governance](../codex/instructions/agents/16-git-and-release.md)
as the source for Git operations, readiness receipts and review requirements
when using PR Shepherd on Dots. Apply the policy from the trusted base when the
PR proposes changes to governance.

- **PR Writer** uses the Dots validation commands above and records only checks
  that ran. Apply the provider-description workflow when Dependabot or Codex
  Security provenance is verified.
- **PR Review** uses the repository's receipt-backed request helper for
  authorised hosted CodeRabbit requests. The CodeRabbit CLI can provide source
  review feedback. Hosted clearance depends on evidence accepted by the Dots
  readiness gate. Hosted CodeRabbit reviews use the
  [Dots review instructions](../.coderabbit/instructions/git-policy.md).
  On the current candidate, verify material findings against the affected
  execution path, repository contract and existing safeguards. Record the
  original reference, evidence and disposition. Leave unverified threads open
  and use the repository's reconciliation route for authorised resolution.
- **PR Green Sweep** uses the current-head Dots readiness receipt for the
  applicable action. Apply the policy's risk-based review requirements and
  verify required checks and unresolved threads. For an authorised squash
  merge, follow the current Git policy for the guarded merge and commit message.

### CodeRabbit feedback and merge decisions

The [repository configuration](../.coderabbit.yaml) specifies on-request
CodeRabbit reviews and disables new automatic approvals and requests for
changes. Verify the effective hosted configuration after rollout because
enforced organisation overrides can take precedence. Request a hosted
review through the documented helper when its feedback is useful or the
guarded workflow requires it. A rate limit establishes that a review was
unavailable.

GitHub applies the required CircleCI validation check and applicable review
and conversation rules when a maintainer makes a merge decision. Check the
current head and the disposition of any material findings before merging.
For PR Shepherd closeout, the Dots readiness receipt still applies. Ordinary
changes can qualify with Codex or CodeRabbit. For high-risk changes, use the
two-bot route or the existing qualifying independent human approval route
in [Git and release governance](../codex/instructions/agents/16-git-and-release.md).

Existing formal requests for changes remain on the PR after the settings change.
Verify each finding and its disposition at the current head. A
`CHANGES_REQUESTED` review is cleared only by a later non-requesting formal
review from the same reviewer that clears the hosted decision, or by a
maintainer's dismissal of the specific obsolete review with a recorded reason.
Another reviewer's clean review or a no-findings comment does not clear it.
Keep unresolved findings open and satisfy the other readiness requirements.

## Linux PR-create worker profile

Use this profile on a disposable Linux x86_64 worker that opens pull requests
from a single GitHub checkout. It uses the existing PR-create gate and the
administrator-published Dots GitHub CLI and Python. It installs no desktop
settings, hooks or credentials.

First stage the reviewed Dots revision in a physical administrator-owned tree
and provision the protected hook toolchain defined by the CI configuration. In that tree
install the profile for the worker UID, physical checkout and GitHub repository:

```sh
sudo /usr/bin/python3 -I -B codex/scripts/install-worker-pr-create.py \
  --worker-uid "$(id -u)" --checkout "$checkout" --repository "$github_repository"
```

The command prints the root-owned launcher. In the worker account, link it as
`$HOME/.codex/scripts/pr-readiness.py` in the fresh worker's scripts directory.
An existing conflicting launcher requires review. Create an owned, ignored
`.tmp` directory in the checkout and put the scope file there. The standard
`--phase create --scope-file ... --write-receipt` command uses the checkout's
`.tmp/pr-readiness.v1.json`. The receipt still depends on the real hosted
branch and PR facts. An out-of-scope checkout, origin, receipt or phase fails
admission. Repeating an identical installation is safe.

RockitHub's create profile also accepts `--base codex/cloud-…` for a
publisher-created stack. Populate the matching `refs/remotes/origin/` base
ref with the exact parent head. Both receipt operations require exactly one
open, same-repository parent from the installed RockitHub publisher and a
matching GitHub-verified signature. Use the same `--base` and the matching
`--expected-base` when checking the receipt. The child scope is measured
against the verified parent. Other worker repositories and the update profile
continue to use `main`.

### Protected update receipts

For a repository whose protected PR base is `main`, provision the same
installer with `--phase update` in a **separate disposable worker**. Use the
trusted job's own clean checkout and Git configuration. Fetch the candidate
as Git data without running its hooks, scripts or dependencies. Bind the
installation to that checkout and repository. Use a restricted, read-only
GitHub credential that can read the required checks, branch protection and
review evidence. Keep signing and PR mutation credentials outside this job.

Call the installed helper from that bound checkout:

```sh
python3 -I -B "$HOME/.codex/scripts/pr-readiness.py" --phase update --write-receipt \
  --expected-repo "$github_repository" --expected-pr "$pr_number" \
  --expected-base main --expected-base-sha "$base_sha" \
  --expected-head "$head_branch" --expected-head-sha "$head_sha" \
  --scope-file "$checkout/.tmp/update-scope.txt" --json
```

The scope must match every changed path exactly. The helper returns a receipt
only after the standard Dots update checks and hosted recheck both pass.
To recheck an existing receipt without extending its lifetime, substitute
`--check-receipt` and keep the same target and scope arguments.
Treat a nonzero exit as a blocked receipt handoff, even if the disposable
checkout contains a file from an earlier attempt. Keep the receipt in the
authorised CI artifact store with access restricted to its consumer. The
consumer must verify the trusted job origin, exact target and freshness before
using the result. Deployment, consumer integration and hosted verification
require separate evidence.

The worker profile can check normal hosted reviews. It loads the supported
CodeRabbit reply parser from the hash-pinned protected Python toolchain. A PR
that relies on a protected repair endorsement still needs the existing
endorsement verifier.

#### CircleCI integration

Use the existing CircleCI project, trusted-main configuration and artifact
readback. Give update readiness a dedicated workflow, trigger and context.
Allow only the configured repository and trigger, require both configuration
and checkout refs on trusted `main` at the same SHA, and disallow SSH on the
job. Attach a repository-scoped GitHub read credential to that context.
Keep the publisher job and its context separate.

The request supplies a PR number, exact head and base SHAs, and the exact
changed-file scope. Set the repository from trusted job configuration. Fetch
the PR by number from GitHub, require it to be open with a head branch in the
same repository, and reject identity or SHA mismatches. Prepare a disposable
checkout using the trusted job's Git configuration and verify the fetched
commits before invoking the protected helper. Run the helper on the candidate
checkout without loading any candidate scripts, dependencies or hooks.

Enable artifact readback only from the authorised workflow and job. A
consumer must match the readback to the GitHub repository, open PR, exact head
and base, and changed-file scope, and reject receipts older than the Dots
recheck window. An absent or failed result leaves readiness blocked. The
receipt supplies readiness evidence for PR Shepherd and grants no publishing
or merge authority.

## Hosted validation

The CircleCI configuration checks this repository only; it does not replace
Configs' existing checks. Local installation records and recovery artifacts stay
outside this public repository; they are not included in hosted validation.
The validation job installs the already-declared validation dependency pins
before running the suite. It partitions the complete discovered test set across
five medium Linux VMs pinned to a dated image snapshot. Each discovered case
runs on exactly one shard, including the native sandbox canary and diagnostic
regressions. Docker executors deny
the mount setup required by the real bubblewrap sandbox. The VM bootstraps the
existing checksum-pinned protected Python toolchain before validation; dependency
installation remains hash-locked. Inherited capabilities are cleared before
sandbox probes and test processes. The medium VM class increases per-minute
CI usage compared with the former small containers; no cost saving is claimed.
A failure fails validation. The workflow
keeps the `validate` and `secret-scan` jobs, the small digest-pinned secret-scan
container, checksum verification and both secret scans. Hosted timing must confirm that validation
finishes within the job limit; local partition checks do not establish hosted
or Linux runtime acceptance.

Run `python3 -B -m unittest discover -s tests -p test_ci_supply_chain.py`
to check the advisory job locally. The test expects two `<<` operators in
the command, each preceded by one backslash. It checks the unescaped
`<< pipeline.parameters.evidence_pr >>` reference separately. It then removes
the backslashes in memory and runs `bash -n` on the outer and inner scripts.

Only a hosted run can confirm that CircleCI processes the configuration.
On `main`, set `evidence_pr` to the pull request number and inspect the
advisory verdict even if the job succeeds.

## Local writer ownership

For delegated writes or competing sessions in Dots, run from the checkout
root on a named branch. An ordinary claim reserves the whole clone across
linked worktrees. Reviewers need no reservation. Use the actual task and paths.

```sh
python3 -I -B scripts/agent-ownership.py status
python3 -I -B scripts/agent-ownership.py claim task-a scripts/example.py tests/test_example.py
python3 -I -B scripts/agent-ownership.py check task-a scripts/example.py
python3 -I -B scripts/agent-ownership.py release task-a
```

For concurrent edits every writer must opt in with `--isolated`. Use separate
linked worktrees on distinct branches. Paths and their descendants must be
disjoint, including case and Unicode aliases. Reserve shared outputs by the
same agreed name in every affected claim. Use `--resource git-common` for
shared Git operations and `--resource pr-42` for publication on PR 42.
Repeat `--resource` for each shared target. The CLI checks declared names,
not implicit dependencies. Keep an exclusive claim if isolation is uncertain.

Before either claim, check `python3 -I -B scripts/agent-ownership.py claim --help`
from each checkout. Both branches must support grouped claims and list
`--isolated` and `--resource`. If either uses the older exclusive-only script,
keep one exclusive writer until both branches support grouped claims.
Run the first pair in one worktree and the second pair in another.

```sh
python3 -I -B scripts/agent-ownership.py claim --isolated task-a src --resource git-common
python3 -I -B scripts/agent-ownership.py check task-a src/file.py --resource git-common
python3 -I -B scripts/agent-ownership.py claim --isolated task-b docs
python3 -I -B scripts/agent-ownership.py check task-b docs/example.md
```

Check before editing and after resuming. A conflict or busy lock means stop
and inspect the owner. A handoff freezes writes until the successor accepts
in the same checkout at the same branch and HEAD. In the first worktree,
hand off the isolated claim to a new owner, `task-c`. The successor inherits
the original paths and resources.

```sh
python3 -I -B scripts/agent-ownership.py offer task-a task-c
python3 -I -B scripts/agent-ownership.py accept task-c
python3 -I -B scripts/agent-ownership.py check task-c src/file.py --resource git-common
python3 -I -B scripts/agent-ownership.py release task-c
```

In the second worktree, verify that the handoff left `task-b` in place,
then release it when finished.

```sh
python3 -I -B scripts/agent-ownership.py check task-b docs/example.md
python3 -I -B scripts/agent-ownership.py release task-b
```

Acceptance checks tracked diffs and nonignored untracked names and metadata.
Review content separately. If work changes during handoff, the original writer
runs `python3 -I -B scripts/agent-ownership.py cancel task-a` and reviews it before
offering again. If the branch or HEAD changed, cancel any pending offer,
release in the owning checkout and claim the new candidate. Release after each
commit. Use separate branches and one publisher across independent clones.

The pre-commit guard checks staged paths, including both sides of renames,
while a claim exists. Ordinary commits without a claim keep their normal gates.
This cooperative check cannot authenticate a task, intercept editor writes,
or lock another clone. The common Git directory holds local state.
Run `python3 -B -m unittest discover -s tests -p test_agent_ownership.py -v`
to exercise conflicting claims and transfers in disposable repositories.

### Recover an unavailable writer

From another worktree of the same clone, inspect the exact reservation.
For multiple claims add `--owner task-a` to `status --recovery`. Any change
to the registry invalidates the recovery snapshot. Recovery removes only
the named assignment.

```sh
assignment=$(python3 -I -B scripts/agent-ownership.py status --recovery)
printf '%s\n' "$assignment"
```

Record Jamie's explicit reassignment of this reservation in the task worklog
and how you verified that the owner and all delegated writers stopped.
Elapsed time grants no authority. Only then run the following command.

```sh
python3 -I -B scripts/agent-ownership.py recover --confirm-authorized-no-writer "$assignment"
```

The flag attests to both checks. The CLI cannot verify them. Recovery clears
the matching reservation and pending offer. If it changed, repeat both checks.
Review the candidate and make a fresh claim before writing.
