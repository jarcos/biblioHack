---
title: "biblioHack — Documentation"
h1: "📚 biblioHack documentation"
tagline: "Reverse catalogue, availability tracker and recommender for the Andalusian public libraries"
---
Start here. Each subject has one document, and each document describes the
system **as it is now**; what happened before is in the
[history](project/history.md) and the [incident log](operations/incidents.md).

## Architecture — how it is built

| Document | Read it for |
| --- | --- |
| [System overview](architecture/overview.md) | The planes, the containers, the bounded contexts, the stack, the HTTP surface |
| [Data model](architecture/data-model.md) | Tables, triggers, indexes, migrations |
| [Catalogue ingest](architecture/catalogue-ingest.md) | The OPAC, the crawler and its schedule, classification, canon, covers |
| [Search and recommendations](architecture/search-and-recommendations.md) | Browse, search modes, relevance, libraries, availability badge, recommender, chat plan |
| [Accounts and shelves](architecture/accounts-and-shelves.md) | Registration, sessions, GDPR, Goodreads import |
| [Decisions](architecture/decisions.md) | What is settled, and why. Read it before proposing a change of direction |

## Operations — how it runs

| Document | Read it for |
| --- | --- |
| [Development](operations/development.md) | Local setup, the gate, tests, how to edit these docs |
| [Deployment](operations/deployment.md) | CI/CD, the tunnel, migrations, rebuilding the crawler, configuration |
| [Production runbook](operations/production.md) | Health checks, monitoring and alerts, what to do when something is down |
| [Hibernation](operations/hibernation.md) | Pausing the system and waking it up |
| [Incidents](operations/incidents.md) | What broke, why, and the rule each one left |

## Project — where it stands

| Document | Read it for |
| --- | --- |
| [Status](project/status.md) | What runs by itself, what is next, what is deferred |
| [History](project/history.md) | Milestones and changes by date |
| [MARC dump request](project/marc-dump-request.md) | Draft letter to the library network (in Spanish, not sent) |

Rules for contributors and AI assistants are in
[`AGENTS.md`](https://github.com/jarcos/biblioHack/blob/main/AGENTS.md).

## Section numbers quoted in the code

Some comments cite sections (`§8.3.1`) of the single design document that these
pages replaced. They map to:

| Old section | Now in |
| --- | --- |
| §2, §6 (OPAC, crawler), §5.5 (audience and form) | [Catalogue ingest](architecture/catalogue-ingest.md) |
| §3, §4, §5.1, §5.3, §7 (shape, contexts, stack, frontend) | [System overview](architecture/overview.md) |
| §5.2 (database) | [Data model](architecture/data-model.md) |
| §7.5 (covers) | [Catalogue ingest](architecture/catalogue-ingest.md#covers) |
| §8 (embeddings, retrieval, LLM jobs) | [Search and recommendations](architecture/search-and-recommendations.md) |
| §9 (shelf imports) | [Accounts and shelves](architecture/accounts-and-shelves.md) |
| §10 (deployment, CI/CD) | [Deployment](operations/deployment.md) |
| §12.1 (legal basis), §13 (decisions) | [Decisions](architecture/decisions.md) |
| «chat-recs P1, §4 / §6» | [Search and recommendations](architecture/search-and-recommendations.md#recommendations) |
| D1–D18, D-A–D-J | [Decisions](architecture/decisions.md#relevance-and-libraries) |
