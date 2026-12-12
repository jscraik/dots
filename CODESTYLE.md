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

## Python

Use Python 3.12 or later. Count each function from its declaration to its final
body line, including comments and blank lines, excluding decorators. Keep it
within 15 lines and three nested control blocks. An elif stays at the same
level. Nested functions start their own count. Ruff C901 limits each function to a cyclomatic complexity of 10.

Handwritten implementation files have a 500-line ceiling and no minimum.
Review short files for cohesion. Never pad a module to meet a line target.

Run `python3 -B scripts/check-python-shape.py --all` from the root. The same
zero-finding check runs before push and in CI. The commit hook checks staged
files. See [validation](docs/validation.md#python-source-shape) for setup.

## Linting

[ruff.toml](ruff.toml) keeps the existing E4, E7, E9 and F checks explicit
across upgrades. Run the separate RUF055 preview command in the validation
guide too. Evaluate additional default rules against the whole repository
before adopting them. Keep tool upgrades separate from broad source rewrites.

## Validation

Use the Python environment documented in the [validation guide](docs/validation.md#local-checks).
Start with the check that exercises the changed contract.

```sh
python3 scripts/check-source.py
python3 -B scripts/check-public-guidance.py
python3 -B scripts/check-project-docs.py codex codex/scripts docs scripts tests
```

Run the relevant focused tests and lint commands from the validation guide.
