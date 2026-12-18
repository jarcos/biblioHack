"""Semantic search use case — embed the query, then KNN over the catalogue.

The read API embeds the user's free-text query with the same BGE-M3 model used
to embed records (via the `Embedder` port), then asks the read repository for
the nearest neighbours by cosine distance. Keeping this in a use case (rather
than the router) means the embedding call + repo call are tested together with
fakes, and the HTTP layer stays a thin adapter.

The embedder is synchronous and makes a blocking HTTPS call to the hosted model, so
we run it off the event loop with `asyncio.to_thread` — the read API serves
many requests concurrently and must not block on a network round-trip.

If the embedding call fails (provider down, or unpaid: both HF and OpenRouter
answered 402 on 2026-11-26), the search degrades to keyword with the same
filters instead of answering 500 — the same contract `HybridSearch` keeps.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import structlog

from bibliohack.catalog.domain.literary_profile import SearchScope

if TYPE_CHECKING:
    from bibliohack.catalog.application.dto import SearchPage
    from bibliohack.catalog.application.ports import Embedder


class SemanticSearch:
    """Embed a query and return its nearest catalogue neighbours."""

    def __init__(self, *, read_repo: object, embedder: Embedder) -> None:
        # `read_repo` is a CatalogReadRepository; typed loosely to avoid a
        # runtime import of the Protocol (it lives behind TYPE_CHECKING use).
        self._read_repo = read_repo
        self._embedder = embedder

    async def execute(
        self,
        *,
        query: str,
        limit: int = 20,
        offset: int = 0,
        scope: SearchScope = SearchScope.LITERARY,
        library_branch_codes: list[str] | None = None,
        query_vector: list[float] | None = None,
    ) -> SearchPage:
        """`query_vector` is the embedding of `query` when the caller already
        has it (it was computed while another step ran); else it is embedded here."""
        from bibliohack.catalog.application.dto import SearchPage

        cleaned = query.strip()
        if not cleaned:
            return SearchPage(query=query, items=(), total=0, limit=limit, offset=offset)

        try:
            vector = query_vector
            if vector is None:
                # Blocking HTTPS call to the provider — keep it off the event loop.
                vector = await asyncio.to_thread(self._embedder.embed_query, cleaned)
        except Exception as exc:  # degrade to keyword — never 500 a search
            structlog.get_logger().warning(
                "semantic_search.embedding_failed_degrading_to_keyword",
                error_type=type(exc).__name__,
                error=str(exc),
            )
            return await self._read_repo.search(  # type: ignore[attr-defined,no-any-return]
                query=query,
                limit=limit,
                offset=offset,
                scope=scope,
                library_branch_codes=library_branch_codes,
            )

        return await self._read_repo.semantic_search(  # type: ignore[attr-defined,no-any-return]
            query_vector=vector,
            query=query,
            limit=limit,
            offset=offset,
            scope=scope,
            library_branch_codes=library_branch_codes,
        )
