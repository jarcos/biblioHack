---
title: "biblioHack — Deployment"
h1: "Deployment"
tagline: "CI/CD, the tunnel, migrations, the crawler and configuration"
---
## From push to production

A push to `main` runs `.github/workflows/ci.yml`:

```
backend ─┐
frontend ─┤
docs ─────┼─► deploy (only on main, only if all pass)
monitoring┤
docker ───┘
```

The `deploy` job:

1. Joins the private network with Tailscale, as a temporary node.
2. Copies the code to `/volume1/docker/bibliohack` with `tar` over SSH (Synology
   blocks `rsync`).
3. Runs `docker compose up -d --build` through `infra/deploy/compose.sh`, which
   respects [hibernation](hibernation.md).
4. Runs `infra/deploy/migrate.sh`: migrations, then loading the hot data in memory.
5. Asks for the home page, the catalogue (at least a million records) and a search, for
   up to six minutes. If they don't answer, the deploy fails.

The site may return errors for a few minutes. **A green CI is not a green deploy**:
look at the `deploy` job. A second push waits for the running one to finish; it never
cancels a deploy halfway.

To stop automatic deploys, set the repository variable `AUTODEPLOY_ENABLED` to
`false`. The job uses the secrets `NAS_SSH_HOST`, `NAS_SSH_PORT`, `NAS_SSH_USER`,
`NAS_SSH_KEY`, `TS_OAUTH_CLIENT_ID` and `TS_OAUTH_SECRET`.

**Not deployed by CI**: the crawler, the alert rules, the Grafana dashboard, the
tunnel routes and the `.env` of the NAS.

## The crawler is rebuilt by hand

Needed after a change to the crawler's code, its crontab, its limits **or any
migration**. In `/volume1/docker/bibliohack`, on the NAS:

```sh
docker compose -f docker-compose.crawler.yml up -d --build
docker logs --tail 50 bibliohack-crawler
```

- **Never add `--remove-orphans`.** The crawler shares its project name with the main
  stack; that flag would delete every other container.
- Don't add `-p` either: it clashes with the existing container.
- Wait until no job is running, or it will be cut short.

## Migrations

1. Write the Alembic revision and change `EXPECTED_SCHEMA_REVISION` in the same
   commit.
2. If it only builds or drops indexes, do it `CONCURRENTLY` in an autocommit block
   and mark the revision `ONLINE = True`. It runs in `bibliohack-migrate-online`
   after the deploy job ends: `docker logs -f bibliohack-migrate-online`.
3. Anything else is blocking and has to fit in the job's 35 minutes, together with the build.
4. Push, wait for the deploy, and **rebuild the crawler**. Until then its jobs refuse
   to run and `BiblioEsquemaDesincronizado` fires.

Before building again an index that appears as invalid, check
`pg_stat_progress_create_index`: it may still be building.

## Routes

The Cloudflare Tunnel is managed from Cloudflare's dashboard; there is no file on the
NAS. In order:

| Path | Goes to |
| --- | --- |
| `/api/*`, `/catalog/*`, `/healthz` | `bibliohack-api:8000` |
| Anything else | `bibliohack-frontend:4321` |

`infra/cloudflared-config.example.yml` shows the same rules as a file. The tunnel
doesn't rewrite paths. In the dashboard, public routes are under «Published
application routes», not «Hostname routes».

## Configuration

The NAS keeps its values in `/volume1/docker/bibliohack/.env`, which CI never touches.
After editing it, recreate the container. Every setting, with its default, is in
`backend/src/bibliohack/shared/infrastructure/settings.py`.

| Variable | For | If missing |
| --- | --- | --- |
| `POSTGRES_PASSWORD`, `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD` | Storage | The stack doesn't start |
| `NAS_BIND_IP` | LAN address for Postgres and MinIO. Must be the NAS's current one | The stack doesn't start |
| `OPENROUTER_API_KEY` | Embeddings, query rewriting, reasons, new readers | Keyword search only, no reasons |
| `EMBEDDING_PROVIDER`, `HUGGINGFACE_API_TOKEN` | Another embedding provider | OpenRouter |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `MAIL_FROM` | Account emails | Emails are only logged |
| `TURNSTILE_SITE_KEY`, `TURNSTILE_SECRET` | Anti-bot check. Set both together | No check |

`TURNSTILE_SITE_KEY` and the Umami id are baked into the web when it is built.

## Traps of this NAS

- **Postgres stores its data in `/home/postgres/pgdata`.** With the volume mounted
  anywhere else it starts empty and looks healthy.
- **Limit CPU with `cpuset`, not `cpus`**: the 4.4 kernel doesn't support it. Every
  service needs a `mem_limit`. Tests check both.
- Docker doesn't create missing folders or files for a volume. The metrics file must
  exist before the crawler first starts.
- Builds use `network: host`, or they can't resolve names.
- `docker` is at `/usr/local/bin/docker`, outside the PATH of an SSH command. There is
  no `git`, and `scp` doesn't work: send files with `cat` over SSH.
- `pgdata/` belongs to another user. Inspect or copy it from a temporary container:

  ```sh
  docker run --rm -v /volume1/docker/bibliohack:/x alpine ls -la /x/pgdata
  ```

- The browser in the crawler needs `shm_size: 1gb` and `seccomp:unconfined`.
- After weeks without deploying, first compare what will change on the NAS.
