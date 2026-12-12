# Dots code style

Follow the [shared coding baselines](codex/instructions/CODESTYLE.md#baselines)
and the applicable [language modules](codex/instructions/codestyle/README.md).
Use the [repository architecture](ARCHITECTURE.md) to trace source policy,
generated packages and the installed runtime.

## Repository boundaries

- Edit the tracked policy and source named in the architecture. Generated
  projections and live Codex settings have their own installation and readback
  procedure.
- Keep installer, policy validation and publication responsibilities separate.
  Reuse the owning validator when adding an invariant. Use isolated fixtures
  for tests that write configuration, exercise hooks or rehearse rollback.
- Keep functions focused, minimize nesting and document why a boundary exists.
  Apply the shared size and counting rules to the language and file type in use.

## Validation

Use the Python environment documented in the [validation guide](docs/validation.md#local-checks).
Start with the check that exercises the changed contract.

```sh
python3 scripts/check-source.py
python3 -B scripts/check-public-guidance.py
python3 -B scripts/check-project-docs.py codex codex/scripts docs scripts tests
```

Run the relevant focused tests and lint commands from the validation guide.
