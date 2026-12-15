"""Timed decorators of the search ports, for the `Server-Timing` header.

The search route wraps the embedder and the query rewriter it was handed so a
response says how long each external call took (`embed`, `rewrite`). They are
decorators of the ports themselves, so the use cases don't know they're timed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from bibliohack.catalog.application.dto import RewrittenQuery
    from bibliohack.catalog.application.ports import Embedder, QueryRewriter
    from bibliohack.interfaces.http.server_timing import ServerTiming


class TimedEmbedder:
    """An `Embedder` that times query embeddings under `embed`."""

    def __init__(self, inner: Embedder, timing: ServerTiming) -> None:
        self._inner = inner
        self._timing = timing

    @property
    def dimensions(self) -> int:
        return self._inner.dimensions

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return self._inner.embed_documents(texts)

    def embed_query(self, text: str) -> list[float]:
        with self._timing.measure("embed"):
            return self._inner.embed_query(text)


class TimedQueryRewriter:
    """A `QueryRewriter` that times each rewrite under `rewrite`."""

    def __init__(self, inner: QueryRewriter, timing: ServerTiming) -> None:
        self._inner = inner
        self._timing = timing

    async def rewrite(self, query: str) -> RewrittenQuery | None:
        with self._timing.measure("rewrite"):
            return await self._inner.rewrite(query)
