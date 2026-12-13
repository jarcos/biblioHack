"""The rewriter's time budget and its per-process cache.

The LLM call is the slowest step of a long search (0.7-7 s on the free tier,
measured 2026-12-13), so a search never waits for it past a budget, and a query
already rewritten is not sent again.
"""

from __future__ import annotations

import asyncio

import pytest

from bibliohack.catalog.application.dto import RewrittenQuery
from bibliohack.catalog.infrastructure.llm.rewriter_decorators import (
    CachedQueryRewriter,
    TimeBoxedQueryRewriter,
)

_INTENT = RewrittenQuery(author="Yuval Noah Harari", sort="newest")


class _Rewriter:
    """Answers `result` after `delay` seconds and records every query it gets."""

    def __init__(self, result: RewrittenQuery | None = _INTENT, *, delay: float = 0.0) -> None:
        self.result = result
        self.delay = delay
        self.calls: list[str] = []

    async def rewrite(self, query: str) -> RewrittenQuery | None:
        self.calls.append(query)
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.result


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


# ───── time budget ─────


async def test_an_answer_inside_the_budget_passes_through() -> None:
    inner = _Rewriter(delay=0.01)
    assert await TimeBoxedQueryRewriter(inner, budget_seconds=1.0).rewrite("q") == _INTENT


async def test_an_answer_past_the_budget_is_dropped_for_the_literal_query() -> None:
    inner = _Rewriter(delay=5.0)
    started = asyncio.get_running_loop().time()
    assert await TimeBoxedQueryRewriter(inner, budget_seconds=0.05).rewrite("q") is None
    assert asyncio.get_running_loop().time() - started < 1.0


@pytest.mark.parametrize("budget", [0.0, -1.0])
def test_the_budget_must_be_positive(budget: float) -> None:
    with pytest.raises(ValueError, match="budget_seconds"):
        TimeBoxedQueryRewriter(_Rewriter(), budget_seconds=budget)


# ───── cache ─────


def _cached(
    inner: _Rewriter, clock: _Clock, *, ttl: float = 60.0, max_entries: int = 8
) -> CachedQueryRewriter:
    return CachedQueryRewriter(inner, ttl_seconds=ttl, max_entries=max_entries, clock=clock)


async def test_a_repeated_query_is_not_sent_again() -> None:
    inner = _Rewriter()
    rewriter = _cached(inner, _Clock())
    assert await rewriter.rewrite("lo último de Sapiens") == _INTENT
    assert await rewriter.rewrite("lo último de Sapiens") == _INTENT
    assert inner.calls == ["lo último de Sapiens"]


async def test_case_and_spacing_do_not_make_a_new_query() -> None:
    inner = _Rewriter()
    rewriter = _cached(inner, _Clock())
    await rewriter.rewrite("Lo último  de Sapiens")
    await rewriter.rewrite(" lo ÚLTIMO de sapiens ")
    assert len(inner.calls) == 1


async def test_no_answer_is_not_cached_so_a_slow_day_does_not_stick() -> None:
    inner = _Rewriter(result=None)
    rewriter = _cached(inner, _Clock())
    assert await rewriter.rewrite("q") is None
    inner.result = _INTENT
    assert await rewriter.rewrite("q") == _INTENT
    assert len(inner.calls) == 2


async def test_an_entry_expires_after_the_ttl() -> None:
    inner = _Rewriter()
    clock = _Clock()
    rewriter = _cached(inner, clock, ttl=60.0)
    await rewriter.rewrite("q")
    clock.now = 59.9
    await rewriter.rewrite("q")
    clock.now = 60.0
    await rewriter.rewrite("q")
    assert len(inner.calls) == 2


async def test_the_least_recently_used_query_goes_first() -> None:
    inner = _Rewriter()
    rewriter = _cached(inner, _Clock(), max_entries=2)
    await rewriter.rewrite("a")
    await rewriter.rewrite("b")
    await rewriter.rewrite("a")  # a is now the most recent
    await rewriter.rewrite("c")  # evicts b
    await rewriter.rewrite("a")
    await rewriter.rewrite("b")
    assert inner.calls == ["a", "b", "c", "b"]


@pytest.mark.parametrize(("ttl", "max_entries", "field"), [(0.0, 8, "ttl"), (60.0, 0, "max")])
def test_ttl_and_size_must_be_positive(ttl: float, max_entries: int, field: str) -> None:
    with pytest.raises(ValueError, match=field):
        CachedQueryRewriter(_Rewriter(), ttl_seconds=ttl, max_entries=max_entries)
