# Workflow Guardrails

When a workflow priority could affect the requested outcome, run
`python3 scripts/workflow-priority-gate.py --dry-run` from the Codex directory.

For `blocked_by_p0`, check the reported item against the active project's
tracker and the requested work. Pause dependent actions only. Continue
independent work and leave unrelated repairs with their owners.

The session-start hook uses this gate in warning mode.
Follow the [evidence requirements](../AGENTS.md#evidence-and-readiness-boundaries)
when reporting the result.
