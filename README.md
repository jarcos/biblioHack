<div align="center">

# 📚 biblioHack

**A reverse catalogue, availability tracker, and recommender for the Andalusian public-library network — built to help you find the book you didn't know you were looking for.**

[![CI](https://github.com/jarcos/biblioHack/actions/workflows/ci.yml/badge.svg)](https://github.com/jarcos/biblioHack/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)
![Python](https://img.shields.io/badge/python-3.12+-3776ab.svg)
![Node](https://img.shields.io/badge/node-20%20%7C%2022-339933.svg)
![Astro](https://img.shields.io/badge/astro-frontend-ff5d01.svg)
![Postgres](https://img.shields.io/badge/postgres-timescale%20%2B%20pgvector-336791.svg)

[Live instance](https://biblio.josearcos.me) · [Documentation](./docs/README.md) · [Status](./docs/project/status.md)

</div>

> A personal side project that mirrors public catalogue data. **Not affiliated with the Junta de Andalucía or any of its libraries.**

---

## What is this?

The official public-library OPAC (AbsysNET) is great if you already know the title you want. biblioHack flips it around: it keeps a **local, searchable mirror** of the catalogue so you can explore it the way you'd browse a bookshop — search in natural Spanish (accents optional), filter to the literary catalogue, see **which branch has a copy on the shelf right now**, import your Goodreads shelf, and get **recommendations based on what you've already read**.

It's also a study in doing this **politely and sustainably**: a rate-limited crawler that's a good citizen of a public system, a history-preserving availability time-series, and a clean hexagonal codebase.

### What it does

- 🔎 **Search in Spanish**, ignoring accents, by keyword, by meaning, or both combined. «Lo último de Irene Vallejo» works too.
- 📖 **Browse** the whole catalogue by author, genre, language, year and availability. Adult literature first; children's books and non-fiction are one filter away.
- 🟢 **Availability in your library** and how many nearby libraries have a copy. Your location never leaves your device.
- 🖼️ **Covers**, or a typographic one when there is none.
- 📥 **Your shelf**, imported from Goodreads and matched with the catalogue. Books we don't have yet are looked up in the network.
- ✨ **Recommendations** from what you have read, which learn from your likes and dislikes.
- 👤 **Accounts** with verified email, data export and deletion.

It mirrors about **1.7 million records** from the eight provinces.

---

## How it works

```
   Cloudflare Tunnel ──► frontend (static Astro + React islands)
          │
          └────────────► api (FastAPI) ──► PostgreSQL (TimescaleDB · pgvector · full text)
                                                  ▲
   public OPAC ◄── 1 request/s ── crawler ────────┘
```

The backend is a hexagonal modular monolith. The site only reads the mirror: a visit never causes a request to the library system. The crawler runs apart, slowly and on a schedule. See the [system overview](./docs/architecture/overview.md).

| Layer | Choice |
|---|---|
| Backend | Python 3.12, FastAPI, SQLAlchemy 2 (async), `uv` |
| Database | PostgreSQL 16, TimescaleDB, pgvector |
| Crawler | `httpx`, with Scrapling as fallback |
| Frontend | Astro, React, Tailwind, `pnpm` |
| AI | BGE-M3 embeddings and LLM calls through OpenRouter, all optional |
| Infrastructure | Docker Compose, Synology NAS, Cloudflare Tunnel, GitHub Actions |

---

## Documentation

Everything starts at **[`docs/`](./docs/README.md)**.

| Folder | Contents |
|---|---|
| [`docs/architecture/`](./docs/architecture/overview.md) | How it is built: overview, data model, ingest, search, accounts, decisions |
| [`docs/operations/`](./docs/operations/development.md) | How to develop, deploy and run it, and past incidents |
| [`docs/project/`](./docs/project/status.md) | Status, next steps and history |

```
biblioHack/
├── AGENTS.md         rules for contributors and AI assistants
├── backend/          FastAPI, domain, CLI and migrations
├── frontend/         Astro site
├── infra/            Dockerfiles, crawler schedule, deploy scripts, alerts
├── docs/             documentation (Markdown) and its generated site
├── tools/            docs generator
├── scripts/          occasional checks
├── herramientas/     the commit script
└── docker-compose*.yml   development · prod · crawler · hibernate
```

---

## Getting started

You need Python 3.12 with [`uv`](https://docs.astral.sh/uv/), Node 20 or 22 with [`pnpm`](https://pnpm.io/), Docker and `make`.

```bash
git clone https://github.com/jarcos/biblioHack.git
cd biblioHack
cp .env.example .env
make dev-up       # API at http://localhost:8800/docs, web at http://localhost:4321
make check        # every check that CI runs
```

More in [Development](./docs/operations/development.md).

---

## Contributing

A personal project, but issues, ideas and pull requests are welcome. Read [`AGENTS.md`](./AGENTS.md), written for AI assistants and valid for people, and make sure `make check` passes. **Please don't make the crawler more aggressive**: it talks to a live public library system.

---

## Responsible use & data

biblioHack mirrors **public-sector bibliographic data** that belongs to the Junta de Andalucía and the Spanish public-library system, reused under the [Spanish public-sector information rules (Ley 37/2007)](https://www.boe.es/buscar/act.php?id=BOE-A-2007-19814). **Información obtenida del Portal de la Junta de Andalucía** (CC-BY 3.0 ES); derivatives of this data must carry the same attribution. The crawler identifies itself, throttles every request, and caps its volume so it never burdens the source system. This project is independent and unaffiliated.

---

## License

[MIT](./LICENSE) © José Arcos.

---

<div align="center">
<sub>Built with care for readers, libraries, and a polite internet.</sub>
</div>
