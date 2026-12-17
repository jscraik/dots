#!/usr/bin/env bash
# Run from the repository root. The shared runner creates the evidence directory.
set -euo pipefail

candidate=${1:?expected a candidate SHA}
evidence=${2:?expected a new evidence directory}
runner_sha=44df4943a3826c523ee0c94dbdb9cd0c5b699eb2
[[ "$candidate" =~ ^[0-9a-f]{40}$ ]] || { echo "Invalid candidate SHA" >&2; exit 2; }
[[ ! -e "$evidence" && ! -L "$evidence" ]] || { echo "Evidence path already exists" >&2; exit 2; }

if ! python3 -E -s -B -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
  echo "Python 3.12 or later is required" >&2
  exit 2
fi

runner=$(mktemp -d)
trap 'rm -rf -- "$runner"' EXIT
git -C "$runner" init --quiet --template=
git -C "$runner" fetch --quiet --no-tags --depth=1 https://github.com/jscraik/.github.git "$runner_sha"
git -C "$runner" checkout --quiet --detach FETCH_HEAD
if [[ "$(git -C "$runner" rev-parse HEAD)" != "$runner_sha" ]]; then
  echo "Unexpected OSV runner revision" >&2
  exit 2
fi
python3 -E -s -B "$runner/scripts/osv_audit.py" run \
  --repository "$PWD" --candidate "$candidate" --evidence "$evidence"
