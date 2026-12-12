# Validate Dots

Run local checks from the repository root. For installation readback and rollback, see the [installation reference](installation.md).

## Local checks

For the shared Python development profile, use the mise-pinned uv and
run `bash scripts/check-python-baseline.sh` from the checkout root.
The wrapper syncs the development environment from `uv.lock`, runs
both Ruff lint checks, checks formatting and types for all Python under `scripts/`, runs pytest, and audits
the installed environment with pip-audit. It returns a failure if any check
fails. Arguments select pytest cases for local diagnosis. The default runs
all cases discovered under `tests/`. The default environment is temporary and
outside the checkout. Set `UV_PROJECT_ENVIRONMENT` to an external directory
to reuse it. Required CircleCI validation runs the profile on shard zero with
pytest smoke cases. The full Linux suite retains its existing unittest shards. The protected Linux operator tests
also require the disposable toolchain described below.

Use Python 3.12 or newer in an existing validation environment containing the
pins in `requirements/codex-validation.txt`. The instruction-pointer checker
uses the already-declared `markdown-it-py==4.2.0`. For the full test suite, use
[the CI validation lock](../requirements/codex-validation-ci.lock), which also
pins the validator used for readiness receipt schema parity. The schema
validator is a test dependency.

Without the separately administered `/opt/dots-hook-tools` installation, local
installation-route operator tests report an explicit skipped prerequisite.
Component tests still run; skipped operator tests do not prove installation or
protected-runtime acceptance. Disposable CI provisions and validates the real
toolchain first and sets `DOTS_REQUIRE_PROTECTED_TOOLCHAIN=1`, so a missing
prerequisite fails that lane instead of producing skipped operator coverage.
CI runs the native sandbox canary and the three diagnostic regressions first on
shard 0. It distributes the rest of the suite across all three shards. Each shard
stops at its first failure to preserve the traceback.

Print the Linux unittest catalog and three shard assignments from the checkout
root with `python3 -B -m scripts.run_ci_tests 0 3 --plan`. CircleCI checks
the ordered catalog digest in `.circleci/test-durations.json` on every shard.
When changing test discovery, inspect the proposed catalog and update that
digest in the same change. New case IDs use the median recorded duration until
a complete main validation supplies measurements for them. The initial
weights came from timing-only PR #92, CircleCI job 1133. Job 1151 on main
served as the independent comparison. Coverage-enabled timings replace
those estimates and the temporary five-minute shard zero reserve.

For each refresh, use all shards of a successful main validation from one
commit. Match every completed case to its measured duration exactly once.
Record the commit and CircleCI job in the timing file. Keep the ordered
catalog digest tied to the candidate's discovery, including new tests.
The validation step checks that every assigned case finished and prints the
assignment digest for comparison across shard logs.

The separate CircleCI `coverage` job combines Python line data from every
successful Linux validation shard for the checked-out commit. It fails on
missing, empty or stale data and checks the exact ratio of executed to
executable statements against a 90% floor. This also bounds the drop from
any previous result on the same metric to ten percentage points. The
`coverage/coverage.json` artifact includes every tracked Python source file in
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
The nested hook and readiness regression suites discover the complete case
list, then run two subprocesses under the original shared deadline. The
runner balances cases using a separate local coverage profile in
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
python3 -B scripts/check-python-shape.py scripts/check-python-shape.py scripts/check-project-docs.py
python3 scripts/check-source.py
python3 -B scripts/check-public-guidance.py
bash -n scripts/resolve-homebrew-bin.sh
gitleaks dir --no-banner --redact --log-level error .
```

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

## Python source shape

For a new or deliberately migrated handwritten implementation file, use the
explicit Python shape check. From the checkout root, for example:

```sh
python3 -B scripts/check-python-shape.py scripts/check-python-shape.py scripts/check-project-docs.py
python3 -B -m unittest discover -s tests -p test_python_shape.py -v
```

Pass the applicable `.py` paths explicitly or supply NUL-delimited paths with
`--stdin0`. Add `--json` for a versioned result containing the checked file
count and per-file diagnostics. Select only maintained implementation files
covered by the policy.
The checker rejects an empty selection and uses the [shared counting rules](../codex/instructions/CODESTYLE.md#baselines).
The existing unit-test job exercises its positive and negative controls.
Dots runs the same selected-file command in local validation and CircleCI.
The hosted selection covers both new validators. Add files to both commands
when the repository adopts the gate for more implementation paths.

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

Run the repository’s Desktop test wrapper with the installed CLI. Native runtime evidence is separate from the Linux validation job.

```sh
bash scripts/test-app-codex.sh
```

## Pull request guidance

For pull requests that use the shared format, start with the
[five-section template](../codex/instructions/PULL_REQUEST_TEMPLATE.md). Apply the
target repository’s own template when it has one. PR Writer helps turn the
change and its evidence into a concise description. Use the target repository’s
documented checks and receipt commands to establish readiness.

The public [jscraik/.github repository](https://github.com/jscraik/.github) is the
intended destination for a copy of the shared template as a GitHub account
default. Publishing a copy there is a separate step. If a repository’s
validator reads a template from its own Git tree, keep a tracked local copy and
verify it against that validator before adopting the shared format.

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
three medium Linux VMs pinned to a dated image snapshot. Each discovered case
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
