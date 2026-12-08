# Contributing to Dots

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
