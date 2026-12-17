"""Shared FastAPI dependencies — DB session, settings, …

The session dependency yields a per-request `AsyncSession` bound to the
process-wide async engine. We don't open a transaction here — read
endpoints don't need one, and write endpoints (none yet) can open their
own via `async with session.begin()`.
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING, Annotated

from fastapi import Depends, HTTPException, Request, status

from bibliohack.catalog.application.ports import (
    Embedder,  # noqa: TC001 (FastAPI dep introspection)
    FacetCubeSource,  # noqa: TC001 (FastAPI dep introspection)
    QueryRewriter,  # noqa: TC001 (FastAPI dep introspection)
    ScopedFacetCubes,  # noqa: TC001 (FastAPI dep introspection)
)
from bibliohack.catalog.application.use_cases.warm_facet_cubes import WarmFacetCubes
from bibliohack.catalog.infrastructure.embeddings.factory import build_embedder
from bibliohack.catalog.infrastructure.facet_cube_cache import (
    CachedFacetCube,
    CachedScopedFacetCubes,
)
from bibliohack.catalog.infrastructure.llm.openrouter_query_rewriter import (
    NullQueryRewriter,
    OpenRouterQueryRewriter,
)
from bibliohack.catalog.infrastructure.llm.rewriter_decorators import (
    CachedQueryRewriter,
    TimeBoxedQueryRewriter,
)
from bibliohack.catalog.infrastructure.postgres.facet_cube_source import (
    PostgresFacetCubeSource,
    PostgresScopedFacetCubeSource,
)
from bibliohack.shared.infrastructure.db import (
    make_engine,
    make_session_factory,
)
from bibliohack.shared.infrastructure.ratelimit import RedisRateLimiter
from bibliohack.shared.infrastructure.settings import Settings, get_settings

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from redis.asyncio import Redis
    from sqlalchemy.ext.asyncio import (
        AsyncEngine,
        AsyncSession,
        async_sessionmaker,
    )


# Pydantic-settings `BaseSettings` instances aren't hashable, so we can't
# use them as lru_cache keys directly. Cache on the database_url string
# (which IS hashable). Tests swap the URL via env vars and a settings
# cache_clear, so this re-resolves on the next call.
@lru_cache(maxsize=1)
def _engine_factory_pair_for_url(
    _database_url: str,
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    settings = get_settings()
    engine = make_engine(settings, statement_timeout_seconds=settings.api_statement_timeout_seconds)
    return engine, make_session_factory(engine)


def _engine_factory_pair(
    settings: Settings,
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    return _engine_factory_pair_for_url(settings.database_url)


# Re-export the inner cache_clear so tests (and any operator hot-reload
# code) can reset the engine without reaching into the private name.
_engine_factory_pair.cache_clear = _engine_factory_pair_for_url.cache_clear  # type: ignore[attr-defined]


async def get_session(
    settings: Annotated[Settings, Depends(get_settings)],
) -> AsyncIterator[AsyncSession]:
    """FastAPI dependency that yields an open AsyncSession per request."""
    _, factory = _engine_factory_pair(settings)
    async with factory() as session:
        yield session


# How old the cached catalogue facet cube may get before a read triggers a
# background rebuild. The mirror grows by a few thousand records a day, so ten
# minutes of drift in a 1.7M-record count is invisible.
_CATALOGUE_FACETS_TTL_SECONDS = 600.0


@lru_cache(maxsize=1)
def _catalogue_facets_for_url(database_url: str) -> FacetCubeSource:
    _, factory = _engine_factory_pair_for_url(database_url)
    return CachedFacetCube(
        PostgresFacetCubeSource(factory), ttl_seconds=_CATALOGUE_FACETS_TTL_SECONDS
    )


def get_catalogue_facets(
    settings: Annotated[Settings, Depends(get_settings)],
) -> FacetCubeSource:
    """FastAPI dependency: the whole-catalogue facet cube, cached per process.

    One instance per database URL (like the engine), so every request shares
    the cube and its background refresh.
    """
    return _catalogue_facets_for_url(settings.database_url)


# Scoped cubes (a reader's libraries, «solo disponibles») cost tens of seconds
# to count and availability is re-crawled over hours, so they live longer than
# the catalogue cube. One per scope, the most recently read few kept.
_SCOPED_FACETS_TTL_SECONDS = 1800.0
_SCOPED_FACETS_MAX = 64


@lru_cache(maxsize=1)
def _scoped_facets_for_url(database_url: str) -> ScopedFacetCubes:
    _, factory = _engine_factory_pair_for_url(database_url)
    return CachedScopedFacetCubes(
        lambda scope: PostgresScopedFacetCubeSource(factory, scope),
        ttl_seconds=_SCOPED_FACETS_TTL_SECONDS,
        max_keys=_SCOPED_FACETS_MAX,
    )


def get_scoped_facets(
    settings: Annotated[Settings, Depends(get_settings)],
) -> ScopedFacetCubes:
    """FastAPI dependency: the per-scope facet cubes, cached per process."""
    return _scoped_facets_for_url(settings.database_url)


def build_facet_cube_warmer(settings: Settings) -> WarmFacetCubes:
    """The startup warmup, over the very caches the requests read."""
    return WarmFacetCubes(
        _catalogue_facets_for_url(settings.database_url),
        _scoped_facets_for_url(settings.database_url),
    )


async def get_tx_session(
    settings: Annotated[Settings, Depends(get_settings)],
) -> AsyncIterator[AsyncSession]:
    """An AsyncSession inside a transaction: commits on success, rolls back on error.

    For write endpoints (auth, imports, …). FastAPI caches dependencies per
    request, so every provider depending on this within one request shares a
    single session/transaction — a use case touching several repositories
    commits or rolls back atomically.
    """
    _, factory = _engine_factory_pair(settings)
    async with factory() as session, session.begin():
        yield session


@lru_cache(maxsize=1)
def redis_client_for_url(redis_url: str) -> Redis:
    """Process-wide redis client (sessions, rate limiting).

    Imported lazily so unit tests that override the redis-backed providers
    never touch redis at all.
    """
    from redis.asyncio import Redis

    return Redis.from_url(redis_url)


def get_rate_limiter(
    settings: Annotated[Settings, Depends(get_settings)],
) -> RedisRateLimiter:
    return RedisRateLimiter(redis_client_for_url(settings.redis_url))


def client_ip(request: Request) -> str:
    """Best-effort caller identity behind the Cloudflare tunnel.

    `request.client.host` is the tunnel's container address in production,
    so prefer Cloudflare's header, then the first X-Forwarded-For hop.
    """
    cf_ip = request.headers.get("cf-connecting-ip")
    if cf_ip:
        return cf_ip.strip()
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def rate_limit(scope: str, *, limit: int, window_seconds: int) -> Callable[..., Awaitable[None]]:
    """A FastAPI dependency that 429s a caller exceeding `limit` per window.

    Keyed by (scope, client IP). Assign the result to a module-level name so
    tests can target it via `dependency_overrides`.
    """

    async def dependency(
        request: Request,
        limiter: Annotated[RedisRateLimiter, Depends(get_rate_limiter)],
    ) -> None:
        if not await limiter.hit(
            f"{scope}:{client_ip(request)}", limit=limit, window_seconds=window_seconds
        ):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="too many requests — slow down",
            )

    return dependency


# One embedder per process and configuration: its HTTP connection and its
# recent-query cache are what make a repeated or follow-up search cheap.
_EMBEDDERS: dict[tuple[str, ...], Embedder | None] = {}


def get_embedder(
    settings: Annotated[Settings, Depends(get_settings)],
) -> Embedder | None:
    """FastAPI dependency: the query embedder, or None if none is configured.

    None (no credential for `EMBEDDING_PROVIDER`) makes semantic search degrade
    to keyword search at the router. Built once per configuration and kept:
    construction is config only, no network.
    """
    if not settings.semantic_search_enabled:
        return None
    key = (
        settings.embedding_provider,
        settings.openrouter_api_key,
        settings.openrouter_base_url,
        settings.openrouter_embedding_model,
        settings.huggingface_api_token,
        settings.huggingface_embedding_endpoint,
    )
    if key not in _EMBEDDERS:
        _EMBEDDERS[key] = build_embedder(settings)
    return _EMBEDDERS[key]


def get_query_rewriter(
    settings: Annotated[Settings, Depends(get_settings)],
) -> QueryRewriter:
    """FastAPI dependency: the LLM query rewriter (§8.3.1).

    A real OpenRouter rewriter when the key is configured, else a Null rewriter
    that never rewrites — so search degrades cleanly to the literal query. The
    real one is time-boxed and cached, and shared by the whole process so its
    cache outlives a request.
    """
    if not settings.semantic_search_enabled or not settings.openrouter_api_key:
        return NullQueryRewriter()
    return _query_rewriter_for(
        settings.openrouter_api_key,
        settings.query_rewrite_model,
        settings.openrouter_base_url,
        settings.query_rewrite_budget_seconds,
    )


_REWRITES_TTL_SECONDS = 24 * 3600.0
_REWRITES_MAX = 2048


@lru_cache(maxsize=1)
def _query_rewriter_for(
    api_key: str, model: str, base_url: str, budget_seconds: float
) -> QueryRewriter:
    llm = OpenRouterQueryRewriter(api_key=api_key, model=model, base_url=base_url)
    return CachedQueryRewriter(
        TimeBoxedQueryRewriter(llm, budget_seconds=budget_seconds),
        ttl_seconds=_REWRITES_TTL_SECONDS,
        max_entries=_REWRITES_MAX,
    )
