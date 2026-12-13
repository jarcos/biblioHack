"""A time budget and a per-process cache around any `QueryRewriter`.

The LLM call is the slowest step of a long search: 0.7-7 s on the free tier,
measured 2026-12-13, against a 2 s target for the whole request. Rewriting is
best-effort by contract, so the cheapest fix is to stop waiting:
`TimeBoxedQueryRewriter` gives up after a budget and the search runs the
literal query, as on any other rewriter failure. `CachedQueryRewriter` keeps
the answers it got, so a query asked again skips the call entirely.

Only answers are cached, never a ``None``: ``None`` also means "timed out", and
caching it would pin a slow afternoon's misses for the whole TTL. The cache is
per process (per uvicorn worker), like the facet cubes.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from bibliohack.catalog.application.dto import RewrittenQuery
    from bibliohack.catalog.application.ports import QueryRewriter


class TimeBoxedQueryRewriter:
    """A `QueryRewriter` that answers ``None`` once `budget_seconds` have passed."""

    def __init__(self, inner: QueryRewriter, *, budget_seconds: float) -> None:
        if budget_seconds <= 0:
            msg = f"budget_seconds must be positive, got {budget_seconds}"
            raise ValueError(msg)
        self._inner = inner
        self._budget = budget_seconds

    async def rewrite(self, query: str) -> RewrittenQuery | None:
        try:
            return await asyncio.wait_for(self._inner.rewrite(query), timeout=self._budget)
        except TimeoutError:
            return None


class CachedQueryRewriter:
    """A `QueryRewriter` that remembers its answers, least recently used out first."""

    def __init__(
        self,
        inner: QueryRewriter,
        *,
        ttl_seconds: float,
        max_entries: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if ttl_seconds <= 0:
            msg = f"ttl_seconds must be positive, got {ttl_seconds}"
            raise ValueError(msg)
        if max_entries <= 0:
            msg = f"max_entries must be positive, got {max_entries}"
            raise ValueError(msg)
        self._inner = inner
        self._ttl = ttl_seconds
        self._max = max_entries
        self._clock = clock
        self._entries: OrderedDict[str, tuple[float, RewrittenQuery]] = OrderedDict()

    async def rewrite(self, query: str) -> RewrittenQuery | None:
        key = " ".join(query.lower().split())
        entry = self._entries.get(key)
        if entry is not None and self._clock() - entry[0] < self._ttl:
            self._entries.move_to_end(key)
            return entry[1]
        answer = await self._inner.rewrite(query)
        if answer is not None:
            self._entries[key] = (self._clock(), answer)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max:
                self._entries.popitem(last=False)
        return answer
