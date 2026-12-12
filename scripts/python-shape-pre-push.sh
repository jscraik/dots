#!/bin/sh
set -eu

# Prek only exposes the first outgoing ref, so check Git's entire input here.
head=$(git rev-parse --verify HEAD)
while read -r local_ref oid remote_ref old_oid extra; do
    # A deletion carries no source revision.
    if [ "$local_ref" = "(delete)" ] && [ "$oid" = "$(printf '%0*d' "${#head}" 0)" ]; then
        continue
    fi
    # Signed tags name a tag object rather than its target commit.
    case "$remote_ref" in
        refs/tags/*) oid=$(git rev-parse --verify --end-of-options "$oid^{commit}") ;;
    esac
    if [ -z "$old_oid" ] || [ -n "$extra" ] || [ "$oid" != "$head" ]; then
        echo "Push only the checked-out HEAD. Check each branch separately." >&2
        exit 1
    fi
done

# Both assume-unchanged and skip-worktree can hide edits from diff-index.
listing=$(git ls-files -v)
if printf '%s\n' "$listing" | LC_ALL=C grep -E '^[a-zS] ' >/dev/null; then
    echo "Use a full checkout without hidden index changes." >&2
    exit 1
fi
if ! git diff-index --quiet HEAD --; then
    echo "Commit or set aside tracked changes before pushing." >&2
    exit 1
fi

# Every outgoing commit above was checked against this exact HEAD.
export PRE_COMMIT_TO_REF="$head"
exec prek run --config prek.toml --stage pre-push --all-files
