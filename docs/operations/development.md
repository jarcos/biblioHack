---
title: "biblioHack — Development"
h1: "Development"
tagline: "Local setup, the gate, tests and how to edit these docs"
---
## Requirements

Python 3.12, [`uv`](https://docs.astral.sh/uv/), Node 20 or 22, `pnpm`, Docker with
Compose, and `make`. Vitest fails on Node 26.

## Start

```bash
git clone https://github.com/jarcos/biblioHack.git && cd biblioHack
cp .env.example .env
make dev-up          # postgres, redis, api and frontend
make db-upgrade      # needs DATABASE_URL_SYNC pointing at localhost
```

| Service | Address |
| --- | --- |
| API and its interactive docs | <http://localhost:8800/docs> |
| Web | <http://localhost:4321> |

The database starts empty. To work outside Docker, run `make install`, then
`make backend-run` and `make frontend-run`; `.env` must use `localhost` instead of
the `postgres` and `redis` host names. Without API keys the features that need them
fall back (see [Deployment](deployment.md#configuration)).

`make help` lists every command.

## The gate

`make check` runs what CI runs, except building the images. It takes about five
minutes.

| Target | Checks |
| --- | --- |
| `backend-check` | `ruff check`, `ruff format --check`, `mypy src` (strict), `pytest` with coverage |
| `frontend-check` | Prettier, ESLint, `astro check` and `tsc`, Vitest |
| `docs-check` | That `docs/site` matches the Markdown and every link works |
| `monitoring-check` | The alert rules and their tests, with `promtool` in Docker |

It needs:

- Docker running: the integration tests start Postgres and Redis. With OrbStack,
  `export DOCKER_HOST=unix://$HOME/.orbstack/run/docker.sock`.
- The backend's extras: `uv sync --all-extras`, or
  `uv sync --extra scraper --extra covers`. If the repository folder moves, add
  `--reinstall`.
- `pip install -r tools/requirements.txt` in the Python used by `make docs`.

`pytest` also fails when coverage falls below the floor in `backend/pyproject.toml`,
even if every test passes.

## Commit

Rules are in `AGENTS.md`. Agents commit with `herramientas/commit-en-verde.sh`, which
shows what is staged, runs the gate and only then commits and pushes. Add files by
path: adding a whole folder has carried in unrelated work before.

## Tests

| Kind | Where |
| --- | --- |
| Domain and use cases, with fakes | `backend/tests/<context>` |
| Repositories and HTTP against a real Postgres (Testcontainers) | The same, `*_integration` and `*_http` |
| Parser against saved OPAC pages | `backend/tests/catalog/fixtures` |
| API contract, generated from OpenAPI | `backend/tests/contract` |
| Compose files, crontab, alerts and deploy scripts | `backend/tests/ops` |
| Web | `frontend/tests` |

When the OPAC changes its pages, save one as a fixture first.

## The crawler, locally

```bash
make scraper-install-browsers      # once, about 600 MB
cd backend && uv run bibliohack catalog --help
```

It talks to the real public catalogue: keep the limits low and never raise the rate.

## Editing these docs

- Markdown in `docs/` is the source. `docs/site/*.html` is generated: never edit it.
- After a change, run `make docs` and commit both. CI fails on a difference and on a
  broken link.
- Link to other pages with their `.md` path; the generator rewrites the links.
- A new page goes in `PAGES`, in `tools/build_docs.py`.
- **One subject, one page, in the present tense.** When something changes, rewrite
  the sentence; don't add a dated note under it. The old story goes to
  [History](../project/history.md) or [Incidents](incidents.md).
- This repository is public: no addresses, account names, private emails or keys.
