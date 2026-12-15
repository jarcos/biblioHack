"""Timed decorators of the search ports: they time each call into a ServerTiming."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bibliohack.catalog.application.dto import RewrittenQuery
from bibliohack.catalog.interfaces.http.timed_ports import TimedEmbedder, TimedQueryRewriter
from bibliohack.interfaces.http.server_timing import ServerTiming

if TYPE_CHECKING:
    from collections.abc import Sequence


class _Clock:
    def __init__(self) -> None:
        self._now = 0.0

    def __call__(self) -> float:
        self._now += 0.5
        return self._now


class _Embedder:
    dimensions = 3

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [[1.0, 0.0, 0.0] for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return [0.0, 1.0, 0.0]


class _Rewriter:
    async def rewrite(self, query: str) -> RewrittenQuery | None:
        return RewrittenQuery(author=query)


def test_timed_embedder_times_the_query_embedding() -> None:
    timing = ServerTiming(clock=_Clock())
    embedder = TimedEmbedder(_Embedder(), timing)

    assert embedder.embed_query("faro") == [0.0, 1.0, 0.0]
    assert timing.header() == "embed;dur=500.0"


def test_timed_embedder_delegates_the_rest_untimed() -> None:
    timing = ServerTiming(clock=_Clock())
    embedder = TimedEmbedder(_Embedder(), timing)

    assert embedder.dimensions == 3
    assert embedder.embed_documents(["a", "b"]) == [[1.0, 0.0, 0.0], [1.0, 0.0, 0.0]]
    assert timing.header() == ""


async def test_timed_rewriter_times_the_rewrite_and_returns_it() -> None:
    timing = ServerTiming(clock=_Clock())
    rewriter = TimedQueryRewriter(_Rewriter(), timing)

    assert await rewriter.rewrite("Cercas") == RewrittenQuery(author="Cercas")
    assert timing.header() == "rewrite;dur=500.0"
