"""How much the public search may spend on hosted models.

Search is open to anyone and some searches call paid models (the query's
embedding, the LLM rewrite). Each caller gets an allowance, and all of them
together a daily ceiling. Past either, the search still answers, by keyword:
the same degradation as a provider outage.
"""

from __future__ import annotations

from typing import Annotated, Protocol

from fastapi import Depends, Request

from bibliohack.catalog.application.use_cases.rewrite_aware_search import should_rewrite
from bibliohack.interfaces.http.dependencies import client_ip, get_rate_limiter
from bibliohack.shared.infrastructure.ratelimit import RedisRateLimiter  # noqa: TC001
from bibliohack.shared.infrastructure.settings import Settings, get_settings

_CALLER_WINDOW_SECONDS = 300
_DAY_SECONDS = 24 * 3600


class Limiter(Protocol):
    async def hit(self, key: str, *, limit: int, window_seconds: int) -> bool: ...


def needs_ai(query: str, *, mode: str, rewrite: bool) -> bool:
    """True when this search would call a hosted model."""
    return mode != "keyword" or (rewrite and should_rewrite(query))


class AiAllowance:
    """One caller's share of the AI-backed searches."""

    def __init__(self, limiter: Limiter, *, caller: str, per_caller: int, per_day: int) -> None:
        self._limiter = limiter
        self._caller = caller
        self._per_caller = per_caller
        self._per_day = per_day

    async def take(self) -> bool:
        """Spend one AI-backed search; False when there is none left.

        The caller's own limit goes first, so a refused caller doesn't use up
        the day for the rest.
        """
        return await self._limiter.hit(
            f"search-ai:ip:{self._caller}",
            limit=self._per_caller,
            window_seconds=_CALLER_WINDOW_SECONDS,
        ) and await self._limiter.hit(
            "search-ai:day", limit=self._per_day, window_seconds=_DAY_SECONDS
        )


def get_ai_allowance(
    request: Request,
    limiter: Annotated[RedisRateLimiter, Depends(get_rate_limiter)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AiAllowance:
    return AiAllowance(
        limiter,
        caller=client_ip(request),
        per_caller=settings.search_ai_per_caller,
        per_day=settings.search_ai_per_day,
    )
