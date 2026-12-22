#!/usr/bin/env bash
# Run from the checkout root with the repository's mise-pinned uv.
set -eu

for argument in "$@"; do
  if [ "$argument" = --checks-only ] && [ "$#" -ne 1 ]; then
    printf '%s\n' '--checks-only must be used on its own.' >&2
    exit 2
  fi
done

if [ -z "${UV_PROJECT_ENVIRONMENT:-}" ]; then
  baseline_dir="$(mktemp -d)"
  trap 'rm -rf -- "$baseline_dir"' EXIT
  export UV_PROJECT_ENVIRONMENT="$baseline_dir/venv"
fi

uv sync --locked
status=0
check() {
  if ! uv run --locked "$@"; then
    printf 'Failed: %s\n' "$*" >&2
    status=1
  fi
}

check ruff check --no-cache .
check ruff check --no-cache --preview --select RUF055 .
check python -B scripts/check-python-shape.py --all
check ruff format --check scripts/
check ty check scripts/
if [ "${1:-}" != --checks-only ]; then
  check pytest "$@"
fi
check pip-audit --strict
exit "$status"
