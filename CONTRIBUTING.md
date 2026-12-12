# Contributing to Dots

## Prepare the PR before committing

Studio uses the existing Git hooks installed by prek. In a new Dots checkout
with no other hook manager, run `prek install` after reviewing `prek.toml`.
Keep the description in this worktree's ignored `.tmp/pr-description.md`.
Start from [the five-section template](codex/instructions/PULL_REQUEST_TEMPLATE.md).
Fill every field, including the summary and reviewer focus, and record
each check as in ``- Command: `git diff --cached --check` -> pass`` using
the observed result. Distinguish pending hosted checks from local evidence.

1. Stage only the intended paths. Review the staged diff and the full
   change from the intended base, including earlier commits on the branch.
2. After reviewing the description against that diff, run
   `python3 scripts/check-pr-description.py review`. This records a local
   digest of the branch, staged tree and description.
3. Commit normally with signing. Push the current branch from this worktree
   only when authorised. Both Git hooks verify the same reviewed description.
   Repeat the review after changing the candidate or description.
   During a push, prek supplies `PRE_COMMIT_TO_REF` to identify the outgoing
   commit. Running the push check by hand without that ref fails by design.
4. Use the existing PR governance and the reviewed body. Check that GitHub
   saved the intended description against the right head. These local checks
   grant no publication rights and cannot establish hosted readiness.

## Development checks

Read [AGENTS.md](AGENTS.md) for checkout, scope and delivery requirements.
[Architecture](ARCHITECTURE.md) explains where workstation defaults, policy
and local state belong.

1. Work from the repository root. Review the relevant
   [CODESTYLE modules](codex/instructions/CODESTYLE.md) and keep the change
   focused on one outcome. Keep private bindings, credentials and session
   data out of the checkout.
2. Use the [local checks](docs/validation.md#local-checks) for the affected
   files. Test projection and hook changes with disposable inputs. When
   changing user-facing behaviour, exercise the normal entry point and record
   what worked, failed or remains unverified.
3. Follow the repository's [Git and release guidance](codex/instructions/agents/16-git-and-release.md)
   for signing, review evidence and authorised pull requests.

Use the [security policy](SECURITY.md) to report a suspected vulnerability
privately.
