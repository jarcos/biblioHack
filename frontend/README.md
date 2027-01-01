# biblioHack — frontend

Static [Astro 5](https://astro.build) site with React islands, Tailwind, TanStack Query
and API responses validated with Zod.

```bash
pnpm install
pnpm dev          # http://localhost:4321
pnpm test         # Vitest
pnpm build        # checks types first
```

Formatting, lint, types and tests together: `make frontend-check` from the repository root.

Pages and React components stay thin; rules go in `src/lib/`, without React, and API calls
in `src/infrastructure/api/`. Folders and routes:
[System overview](../docs/architecture/overview.md#frontend).
