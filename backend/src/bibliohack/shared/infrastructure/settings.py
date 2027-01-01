"""Application settings, loaded from environment variables.

We use pydantic-settings so the settings object is a single source of truth that
is typed, validated at startup, and discoverable in tests via dependency
override.
"""

from __future__ import annotations

from datetime import date  # noqa: TC003 - pydantic resolves the annotation at runtime
from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

AppEnv = Literal["development", "test", "production"]


class Settings(BaseSettings):
    """Process-wide configuration, loaded from env vars / .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ───── App ─────
    app_env: AppEnv = "development"
    app_log_level: str = "INFO"
    app_cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:4321"])

    # ───── Database ─────
    database_url: str = "postgresql+asyncpg://bibliohack:bibliohack@localhost:5432/bibliohack"
    database_url_sync: str = "postgresql+psycopg://bibliohack:bibliohack@localhost:5432/bibliohack"
    # Per-statement cap on the API's sessions (never the crawler's, whose
    # backfills run long on purpose). A request the proxy has given up on must
    # not leave a full scan running in Postgres.
    api_statement_timeout_seconds: float = Field(default=30.0, gt=0)
    # How often Postgres checks, during a query, that its client is still there.
    # On every session, the crawler's too: a job that is killed for overrunning
    # must not leave its query running (100 of them blocked a migration once).
    database_client_check_seconds: float = Field(default=10.0, gt=0)
    # Build the browse facet cubes when the API starts, so the first reader
    # after a deploy doesn't wait 20-38 s for «solo disponibles». On in prod
    # (docker-compose.prod.yml); off elsewhere so tests and dev don't scan.
    warm_facet_cubes_on_startup: bool = False
    # Also prewarm the catalogue heap (1.2 GB) on deploy. Only with a
    # shared_buffers that holds it beside the vector index (2.2 GB) and the
    # copy status (1 GB): 4.5 GB, and prod has 4.
    prewarm_catalogue_heap: bool = False

    # ───── Hibernation (docs/operations/hibernation.md) ─────
    # Set while the project is paused (crawler off): the web shows «datos
    # congelados desde <fecha>» because availability stops being reliable.
    frozen_since: date | None = None
    # False cuts every OpenRouter / hosted-embedding call: semantic search
    # degrades to keyword search and recommendations write no LLM rationales.
    semantic_search_enabled: bool = True

    # ───── Redis ─────
    redis_url: str = "redis://localhost:6379/0"

    # ───── Scraper ─────
    scraper_user_agent: str = "bibliohack/0.1 (+https://github.com/your-user/biblioHack)"
    # Fetch record pages over plain HTTP before falling back to the Camoufox
    # render (see absysnet/gateway.py module docstring). Kill switch: set
    # SCRAPER_HTTP_FIRST=false to force the old browser-only behaviour.
    scraper_http_first: bool = True
    scraper_min_interval_seconds: float = 1.0
    scraper_max_interval_seconds: float = 1.8
    # Declared daily budget (NOT enforced in code yet — the real gate is the
    # 1 req/s TokenBucket, ceiling 86.4k/day). Raised 30k→60k on 2026-07-02
    # when the HTTP-first fetcher + WORKER_MAX=2000 lifted steady state to
    # ~50k requests/day; keep this ≥ actual usage so it stays honest.
    scraper_daily_request_cap: int = 60_000

    # ───── OpenRouter ─────
    openrouter_api_key: str = ""
    openrouter_model: str = "openrouter/auto:free"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    # The longest a search waits for the LLM query rewrite before it runs the
    # literal query. The free tier answers in 0.7-7 s (2026-12-13) and the
    # whole search has a 2 s target, so a slow rewrite is dropped, not waited on.
    # 1.0 s (md-1): the literal query is embedded meanwhile, so waiting longer
    # only buys a rewrite that then needs a second embedding on top.
    query_rewrite_budget_seconds: float = 1.0
    # The rewrite is the one LLM call a user waits on, so it gets a fast paid
    # model of its own (José's call, 2026-12-13): measured on prod queries,
    # Haiku 5.5 answered in a median 0.9 s and the free tier in 3-32 s. Its
    # cost is about $0.0001 a query. Background jobs keep `openrouter_model`.
    query_rewrite_model: str = "anthropic/claude-haiku-5.5"

    # Searches that may call a paid model: per caller every 5 minutes, and in
    # total per day. Past either, search answers by keyword. At about $0.0001
    # each, the daily ceiling is around $0.30.
    search_ai_per_caller: int = Field(default=60, ge=0)
    search_ai_per_day: int = Field(default=3000, ge=0)

    # ───── Recommendations (§4 / M5) ─────
    recommendations_limit: int = 12
    # Who writes the reason under each book. The free tier picks any model, and some
    # write poor Spanish («le enthralla»). It also spots books read in
    # another language. Two calls per new list, about $0.001.
    recommendation_rationale_model: str = "anthropic/claude-haiku-5.5"

    # ───── Embeddings ─────
    embedding_model: str = "BAAI/bge-m3"
    embedding_device: Literal["cpu", "cuda", "mps"] = "cpu"
    # Which hosted BGE-M3 serves the vectors. OpenRouter since 2026-11-26:
    # Hugging Face no longer gives free accounts Inference credits (402 on
    # every call). Same model, same 1024-d vectors; reuses OPENROUTER_API_KEY.
    embedding_provider: Literal["openrouter", "huggingface"] = "openrouter"
    openrouter_embedding_model: str = "baai/bge-m3"
    # Fallback provider (EMBEDDING_PROVIDER=huggingface): the HF Inference API,
    # BGE-M3, 1024-d. Hosted either way — the model stays off the NAS's RAM.
    # Free HF accounts get no Inference credits since autumn 2026 (402).
    huggingface_api_token: str = ""
    huggingface_embedding_endpoint: str = (
        "https://router.huggingface.co/hf-inference/models/BAAI/bge-m3/pipeline/feature-extraction"
    )

    # ───── Covers (§7.5) ─────
    # Content-addressed cover store root. Filesystem for now (dev + NAS
    # volume); a MinIO/S3 CoverStore is a drop-in behind the same port.
    covers_store_path: str = "~/biblioHack-data/covers"
    covers_user_agent: str = "bibliohack/0.1 (+https://biblio.josearcos.me)"

    # ───── Branch geocoding (Libraries L0) ─────
    # Nominatim's usage policy requires a descriptive UA with contact info.
    nominatim_user_agent: str = "bibliohack/0.1 (+https://biblio.josearcos.me; hello@josearcos.me)"

    # ───── Identity / auth (§4) ─────
    # Public base URL used in emails (verification / password-reset links).
    public_base_url: str = "https://biblio.josearcos.me"
    # Sessions: opaque random ids stored server-side in Redis, delivered via
    # an httpOnly cookie. `secure` defaults False so plain-http local dev
    # works; production compose sets SESSION_COOKIE_SECURE=true.
    session_ttl_seconds: int = 60 * 60 * 24 * 30  # 30 days
    session_cookie_name: str = "bibliohack_session"
    session_cookie_domain: str | None = None
    session_cookie_secure: bool = False
    # Argon2id parameters (argon2-cffi). Defaults match the library's
    # RFC-9106 low-memory profile; tune via env if NAS RAM allows more.
    argon2_time_cost: int = 3
    argon2_memory_cost_kib: int = 65536
    argon2_parallelism: int = 4
    # Public registration kill-switch (abuse response: flip env var, restart).
    registration_enabled: bool = True
    # Require a verified email before login succeeds (public-registration
    # hygiene; relax in dev where no mailer is configured).
    require_verified_email_login: bool = True
    # NAS SMTP mailer. Empty host = mails are logged instead of sent (dev).
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = True
    mail_from: str = "biblioHack <no-reply@biblio.josearcos.me>"
    # Cloudflare Turnstile (register/login bot protection). Empty secret =
    # verification disabled (dev default); set both keys in production.
    turnstile_site_key: str = ""
    turnstile_secret: str = ""

    # ───── Shelf imports (background jobs) ─────
    # Guardrails on the public CSV upload: a Goodreads export of a few
    # thousand books is ~1-2 MB, so these caps are generous for real
    # libraries while keeping malicious uploads off the worker.
    import_max_upload_bytes: int = 5 * 1024 * 1024
    import_max_rows: int = 10_000


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Singleton accessor. Cached so we only parse env once per process."""
    return Settings()
