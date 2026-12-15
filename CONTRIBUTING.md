# Contributing to Dots

## Prepare the PR before committing

Use the [validation environment](docs/validation.md#local-checks) for review
and both hooks. Check that `python3 -I -B -c "import markdown_it"` succeeds
in the same PATH that Git uses. The validator uses the pinned CommonMark parser.

In a new Dots checkout with no other hook manager, review `prek.toml` and
run `prek install`. Keep the description in `.tmp/pr-description.md`.

GitHub inherits the [account template](https://github.com/jscraik/.github/blob/main/.github/PULL_REQUEST_TEMPLATE.md).
Local validation, installed instructions and Dots PR repairs use the
[single offline copy](codex/instructions/PULL_REQUEST_TEMPLATE.md).
Keep GitHub template locations free of overrides. When the account template
changes, refresh the offline copy, its [provenance](codex/templates/guidance-provenance.json)
and the blob pin in `tests/test_pr_description.py` together. Compare the upstream
blob with `git hash-object codex/instructions/PULL_REQUEST_TEMPLATE.md` and run
`python3 -m pytest tests/test_pr_description.py`.

Use the staged tree identity for pre-commit evidence. Resolve the final head
before publication and verify the saved body against that commit.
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
4. Use the existing PR governance and the reviewed body. Check that GitHub
   saved the intended description against the right head. These local checks
   grant no publication rights and cannot establish hosted readiness.

## Development checks

Read [AGENTS.md](AGENTS.md) for checkout, scope and delivery requirements.
[Architecture](ARCHITECTURE.md) explains where workstation defaults, policy
and local state belong.

1. Work from the repository root. Review the relevant
   [CODESTYLE modules](CODESTYLE.md) and keep the change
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
