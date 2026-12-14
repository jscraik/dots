# Bounded Subagent Governance

> Public library port. Read [migration scope](../migration-scope.md) before using
> retained Configs commands or installation recipes. Source-specific
> checks remain Configs requirements; this candidate grants no activation.


## Table of Contents

- [When to delegate](#when-to-delegate)
- [Dispatch contract](#dispatch-contract)
- [Artifact contracts](#artifact-contracts)
- [Coordinator closeout](#coordinator-closeout)

## When to delegate

[Work modes](../../AGENTS.md#work-modes) decides when to delegate.
Use [parallel sessions](15-parallel-sessions.md) for isolation and integration.
The coordinator retains the decision and checks every return against the candidate.

## Dispatch contract

1. Verify inputs and identify the checkout, branch, HEAD and relevant dirty diff.
   Assign one outcome, allowed operations, paths, proof and stop condition.
2. Use the narrowest supported access. Reviewers inspect only. Use disposable
   targets for tests. Give an implementer only the assigned writes. A role,
   permission profile or task ID cannot grant publication or installation.
   If the host cannot isolate a writer, keep implementation with the coordinator.
3. Before competing writes, record `owner_task`, `checkout`, `branch`, `head`,
   `owned_paths` and `shared_git_operations` in the task-local worklog.
   Record the last command, result, observation time, running work, blocker
   and next action. Keep user authority and tool approval separate.
4. On transfer, freeze writes, record relinquishment and obtain acceptance
   on the same candidate. Follow [reassignment rules](../../AGENTS.md#durable-steering-uptake)
   if the owner is unavailable. Resuming the same task retains ownership.

Each return must identify the candidate/base, result, findings or blocker,
command evidence, and what the evidence does and does not prove. A blocker
uses one of `blocked_runtime`, `blocked_missing_artifact`,
or `blocked_validation` with the exact failure and
next action.

Delegate a concrete task whose inputs, files, output, and proof can all be
stated in the dispatch. Inherit the coordinator's model and context by default.
Override model, reasoning effort, or fork depth only when the user, the selected
contract, or the task's bounded needs justify it and the active tool supports
those parameters. Do not invent tool parameters or assign a worker peer
coordination without explicit authority.

## Artifact contracts

Mailbox completion is normally sufficient review evidence. Require a durable
artifact only when the selected repository contract names the artifact path,
owner, and validator. The coordinator, not a reviewer, owns any required
durable capture unless the selected contract explicitly delegates it.
Before a large swarm, run a one-agent artifact probe only when runtime health
is uncertain or the selected artifact contract requires it; verify the probe's
assigned output.

Role names and routing metadata do not assign artifact-writing work. The parent
must explicitly assign that deliverable and its scope. Implementation children
may edit assigned source files and tests; reviewers normally remain read-only.
Preserve attribution in consolidated records: a child-reported result is not
independently reproduced evidence unless the coordinator actually reruns it.
The retired role catalog and routing map are removed. Dispatch through the active
tool using task scope and capability, not a named-role registry. Retained templates
and schemas support explicitly assigned artifacts and historical evidence only.
The stop hook records lifecycle completion, not acceptance. It does not parse
completion markers or validate files. For a required report, the coordinator
runs `python3 scripts/validate-agent-artifacts.py <artifact-path>` from
`codex/`, then checks candidate binding and provenance before accepting it.

### Artifact-required compatibility controls

These controls apply only when a selected artifact contract requires them;
they are not a prerequisite for ordinary Direct Work or a normal reviewer
return.

- **Path verification before delegation:** verify every required input and
  output path before dispatch so a `missing-file` failure is reported before
  work starts. When the selected contract supplies `agent-knowledge.json`,
  read it as advisory session context and include **Known current subagent risks**
  in the dispatch.
- **Structured blocker result:** use
  `STATUS: complete | blocked_runtime | blocked_missing_artifact | blocked_validation`
  and include `blocker_class`, `exact_failure`, the fallback attempted, and
  the coordinator's next action.
- **Artifact receipt:** a role that owns a required artifact returns
  `WROTE: <artifact_path>` only after the coordinator or deterministic
  validator can verify it. In an artifact-required route, missing artifacts are retried once;
  a second miss is a stated coverage gap rather than a
  manufactured success.

### Explicit subagent output controls

For an artifact-required route, the selected repository contract must identify
the minimum controls that make the output auditable:

- **Per-run provenance manifest** and an **Artifact validator** bind the
  artifact to its candidate and owner.
- A **Structured output schema** defines the verdict, findings, evidence, and
  claims boundary.
- **Eval fixtures**, **Positive-performance tracking**, and
  **Review-quality rules** prevent the contract from measuring only failures.

## Coordinator closeout

Wait for every requested subagent before synthesizing results. Verify that each
return binds the requested candidate and role, retry one malformed return with
a narrow follow-up, and state any coverage gap instead of inventing a verdict.
Do not claim a parent outcome complete from a subtask alone.
Close consumed agents when they are no longer needed.

For an artifact-required route, record **agents requested**, agents completed,
agents blocked, invalid returns, coverage gaps, and **agents closed**. Classify
every reported gate failure as **introduced by current patch**,
**pre-existing**, **unrelated dirty worktree**, or environment/tooling failure.
