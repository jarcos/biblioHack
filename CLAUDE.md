# CLAUDE.md

The rules for this repository are in [`AGENTS.md`](./AGENTS.md), and the
documentation starts at [`docs/README.md`](./docs/README.md). This file exists
because Claude Code looks for it.

The ones that cost most when forgotten:

- Test first. `make check` green before every commit; coverage only goes up.
- Edit `docs/**/*.md`, then `make docs`. Never edit `docs/site/*.html`.
- Every schema change: an Alembic revision, `EXPECTED_SCHEMA_REVISION` in the same
  commit, and a rebuild of the crawler after the deploy.
- Never raise the crawler's request rate.
- Subagents in `.claude/agents/`: `verificador` runs the gate and gives a verdict before
  each commit; `arquitecto` reviews boundaries and only reads.
