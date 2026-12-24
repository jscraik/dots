# Appendices and Project Overrides

## Table of Contents

- [Appendix A — EU AI Act (dates for governance)](#appendix-a--eu-ai-act-dates-for-governance)
- [Appendix B — Waivers (Uniform Model)](#appendix-b--waivers-uniform-model)
- [Project-Specific Style Rules](#project-specific-style-rules)

## Appendix A — EU AI Act (dates for governance)

Regulatory applicability belongs to the responsible project's compliance
record. Use [the European Commission's AI Act guidance](https://digital-strategy.ec.europa.eu/en/policies/regulatory-framework-ai)
when a task depends on dates or obligations, and check the applicable scope.

## Appendix B — Waivers (Uniform Model)

For an adopted check, follow the owning project's exception mechanism. Scope
the exception to the failing rule and affected path. Keep the reason, owner
and any required tracking or expiry with the exception. Expiry is enforceable
only where the project has a checker. Inapplicable guidance needs no waiver.

<!-- PROJECT-SPECIFIC: START -->

## Project-Specific Style Rules

> Keep project-specific lint, formatting and architecture rules in the project's own CODESTYLE, check configuration or architecture record.

### Additional Rules

```jsonc
{
  // Extend the local configured linter/formatter with project-specific rules
}
```

### Architectural Boundaries

<!-- Define project-specific import restrictions or layer rules -->

<!-- PROJECT-SPECIFIC: END -->
