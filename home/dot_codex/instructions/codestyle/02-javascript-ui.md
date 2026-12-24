# JavaScript and UI Standards

## Table of Contents

- [4. JavaScript / TypeScript](#4-javascript--typescript)
- [5. React Standards](#5-react-standards)
- [6. Vite Standards](#6-vite-standards)
- [7. Tailwind Standards](#7-tailwind-standards)
- [8. Storybook Standards](#8-storybook-standards)
- [Cross-cutting JS/UI rules](#cross-cutting-jsui-rules)

## 4. JavaScript / TypeScript

- Canonical TypeScript rules live in [08-typescript.md](./08-typescript.md).
- Do not duplicate TypeScript policy rules in this file.

## 5. React Standards

- Canonical React rules live in [09-web.md](./09-web.md#react).

## 6. Vite Standards

- Canonical Vite rules live in [09-web.md](./09-web.md#vite).

## 7. Tailwind Standards

- Canonical Tailwind rules live in [09-web.md](./09-web.md#tailwind).

## 8. Storybook Standards

- Canonical Storybook rules live in [09-web.md](./09-web.md#storybook).

## Cross-cutting JS/UI rules

- Keep JS/UI standards split by domain and avoid parallel copies.
- If a rule applies to TypeScript and web UI, place it in the domain-specific module and link to it.
- Use the framework and TypeScript modules above, with the checks declared by the project.
