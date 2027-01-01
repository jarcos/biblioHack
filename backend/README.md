# biblioHack — backend

FastAPI + SQLAlchemy 2 (async), hexagonal, one module per bounded context.

```bash
uv sync --all-extras       # or `uv sync` for runtime + dev only
uv run pytest              # needs Docker: the integration tests start Postgres and Redis
uv run bibliohack --help   # the CLI: crawler jobs, shelves, operations
uv run uvicorn bibliohack.interfaces.http.app:app --reload
```

Lint, types and the rest of the gate: `make backend-check` from the repository root.

- Contexts and layers: [System overview](../docs/architecture/overview.md#bounded-contexts)
- Tables and migrations: [Data model](../docs/architecture/data-model.md)
- Setup and tests: [Development](../docs/operations/development.md)
