"""Rewrite-aware search — natural language in, structured results out (§8.3.1).

Wraps the ordinary search with one optional step: when the query *looks* like
natural language, ask the LLM to parse it into structured intent (author / year
range / sort). If it extracts real filters, run a faceted browse with them;
otherwise fall back to a plain keyword / semantic / hybrid search.

Three deliberate safety nets keep this from ever making search worse:

- A cheap local heuristic (`should_rewrite`) gates the LLM call, so a one-word
  title or author never pays the round-trip (or the OpenRouter budget). In
  semantic mode a second one (`asks_for_structure`) also skips descriptive
  phrases, which the embedding reads as well as their rewrite.
- The rewriter is best-effort: any failure returns None and we run the literal
  query.
- A rewritten browse that returns nothing falls back to the literal search,
  so a mis-parsed author can't strand the user on an empty page.

`execute` returns the page plus the *applied* intent (or None) so the API can
show a revertible "showing results for…" chip.
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING

import structlog

from bibliohack.catalog.application.use_cases.hybrid_search import HybridSearch
from bibliohack.catalog.application.use_cases.semantic_search import SemanticSearch
from bibliohack.catalog.domain.literary_profile import SearchScope

if TYPE_CHECKING:
    from bibliohack.catalog.application.dto import RewrittenQuery, SearchPage
    from bibliohack.catalog.application.ports import Embedder, QueryRewriter

# Spanish (and a few English) cues that a query is a phrase to interpret rather
# than a literal title/author lookup. Word-boundary matched, accent-insensitive
# enough for the common cases.
_NL_CUES = (
    "lo ultimo",
    "lo último",
    "lo nuevo",
    "libros de",
    "libros sobre",
    "libro de",
    "libro sobre",
    "novelas de",
    "novela de",
    "obras de",
    "parecido a",
    "parecidos a",
    "similar a",
    "similares a",
    "como ",
    "del autor",
    "de la autora",
    "ordenad",
    "mas reciente",
    "más reciente",
    "mas nuevo",
    "más nuevo",
    "que tratan",
    "que traten",
    "que hablen",
    "recomienda",
    "recomiénda",
    "busco ",
    "quiero ",
    "algo de",
    "sobre ",
    "ambientad",
    "escritos por",
    "escrito por",
)

# Below this word count a query is almost certainly a title/author — skip the
# LLM entirely.
_MIN_WORDS_FOR_NL = 4


def should_rewrite(query: str) -> bool:
    """True when `query` reads like natural language worth rewriting.

    Pure and cheap (no I/O) so it can gate the LLM call for free. Fires on an
    explicit NL cue, a trailing question mark, or simply a longer multi-word
    phrase. Short keyword queries return False and search runs literally.
    """
    cleaned = query.strip().lower()
    if not cleaned:
        return False
    if cleaned.endswith("?") or cleaned.startswith("¿"):
        return True
    if any(cue in cleaned for cue in _NL_CUES):
        return True
    return len(re.findall(r"\w+", cleaned)) >= _MIN_WORDS_FOR_NL


# What makes a query worth the LLM in semantic mode: a request for an order, a
# date, an author or "something like X". The embedding reads a descriptive
# phrase as well as the rewrite's cleaned version of it, so those skip the call.
_STRUCTURE_CUES = (
    "lo ultimo",
    "lo último",
    "lo nuevo",
    "reciente",
    "mas nuevo",
    "más nuevo",
    "ordenad",
    "antes de",
    "despues de",
    "después de",
    "anteriores a",
    "posteriores a",
    "desde ",
    "hasta ",
    "decada",
    "década",
    "parecid",
    "similar",
    "al estilo de",
    "en la linea de",
    "en la línea de",
    "del autor",
    "de la autora",
    "escrito por",
    "escritos por",
    "obras de",
)
_YEAR = re.compile(r"\b(1[0-9]|20)[0-9]{2}\b")
_DECADE = re.compile(
    r"\baños (veinte|treinta|cuarenta|cincuenta|sesenta|setenta|ochenta|noventa|[0-9]0)\b"
)
_CAPITALISED = re.compile(r"^[A-ZÁÉÍÓÚÑÜ]")


def asks_for_structure(query: str) -> bool:
    """True when `query` asks for an author, a date, an order or a likeness.

    The gate for the LLM in semantic mode (measured 2026-12-13: rewrite plus
    embedding in a row came to ~2 s on their own). A capitalised word past the
    first one reads as a name; a lower-case name is missed and the query is
    searched as it stands, which still finds the author's books by meaning.
    """
    cleaned = query.strip()
    lowered = cleaned.lower()
    if any(cue in lowered for cue in _STRUCTURE_CUES):
        return True
    if _YEAR.search(lowered) or _DECADE.search(lowered):
        return True
    return any(_CAPITALISED.match(word) for word in cleaned.split()[1:])


class RewriteAwareSearch:
    """Search that first tries to interpret a natural-language query."""

    def __init__(
        self,
        *,
        read_repo: object,  # PostgresCatalogReadRepository (loose, as in HybridSearch)
        embedder: Embedder | None,
        rewriter: QueryRewriter,
    ) -> None:
        self._read_repo = read_repo
        self._embedder = embedder
        self._rewriter = rewriter

    async def execute(
        self,
        *,
        query: str,
        mode: str = "keyword",
        limit: int = 20,
        offset: int = 0,
        scope: SearchScope = SearchScope.LITERARY,
        library_branch_codes: list[str] | None = None,
    ) -> tuple[SearchPage, RewrittenQuery | None]:
        rewritten: RewrittenQuery | None = None
        worth_it = should_rewrite(query) and (mode != "semantic" or asks_for_structure(query))
        # The literal query is embedded while the LLM rewrites it (~1 s each in
        # a row otherwise). A rewrite that is slow, fails or only tidies the
        # query then costs nothing; a structured one just ignores the vector.
        early: asyncio.Task[list[float] | None] | None = None
        if worth_it and mode == "semantic" and self._embedder is not None and query.strip():
            early = asyncio.create_task(self._embed_early(query.strip()))
        if worth_it:
            try:
                rewritten = await self._rewriter.rewrite(query)
            except BaseException:
                if early is not None:
                    early.cancel()
                raise

        if rewritten is not None and rewritten.is_structured:
            page = await self._browse_as_search(
                rewritten, limit=limit, offset=offset, library_branch_codes=library_branch_codes
            )
            if page.total > 0:
                return page, rewritten
            # Mis-parse (e.g. wrong author) → don't strand on an empty page.
            rewritten = None

        # Free-text path: use the cleaned query when the rewrite produced one,
        # else the original. A cleaned-only rewrite is applied silently (no
        # structured chip to show), so we report None as the applied intent.
        text = rewritten.cleaned_query if rewritten and rewritten.cleaned_query else query
        query_vector: list[float] | None = None
        if early is not None:
            if text.strip() == query.strip():
                query_vector = await early
                if query_vector is None:
                    # The provider just failed (or timed out) on this very text:
                    # asking again doubles the wait. Degrade to keyword at once.
                    mode = "keyword"
            else:
                early.cancel()  # a different text: its vector is embedded on the spot
        page = await self._free_text_search(
            text,
            query_vector=query_vector,
            mode=mode,
            limit=limit,
            offset=offset,
            scope=scope,
            library_branch_codes=library_branch_codes,
        )
        return page, None

    async def _embed_early(self, text: str) -> list[float] | None:
        """Embed the literal query off the loop; None when the provider fails
        (the semantic search then embeds again and degrades to keyword itself)."""
        assert self._embedder is not None
        try:
            return await asyncio.to_thread(self._embedder.embed_query, text)
        except Exception as exc:
            structlog.get_logger().warning(
                "rewrite_aware_search.early_embedding_failed", error_type=type(exc).__name__
            )
            return None

    async def _browse_as_search(
        self,
        rewritten: RewrittenQuery,
        *,
        limit: int,
        offset: int,
        library_branch_codes: list[str] | None,
    ) -> SearchPage:
        """Run the structured intent as a faceted browse, shaped as a SearchPage."""
        from bibliohack.catalog.application.dto import SearchPage

        browse_page = await self._read_repo.browse(  # type: ignore[attr-defined]
            author=rewritten.author,
            year_from=rewritten.year_from,
            year_to=rewritten.year_to,
            sort=rewritten.sort or "relevance",
            limit=limit,
            offset=offset,
            library_branch_codes=library_branch_codes,
        )
        return SearchPage(
            query=rewritten.author or "",
            items=browse_page.items,
            total=browse_page.total,
            limit=browse_page.limit,
            offset=browse_page.offset,
        )

    async def _free_text_search(
        self,
        text: str,
        *,
        mode: str,
        limit: int,
        offset: int,
        scope: SearchScope,
        library_branch_codes: list[str] | None,
        query_vector: list[float] | None = None,
    ) -> SearchPage:
        """The ordinary keyword / semantic / hybrid search (embedder-gated)."""
        if mode == "hybrid" and self._embedder is not None:
            return await HybridSearch(read_repo=self._read_repo, embedder=self._embedder).execute(
                query=text,
                limit=limit,
                offset=offset,
                scope=scope,
                library_branch_codes=library_branch_codes,
            )
        if mode == "semantic" and self._embedder is not None:
            return await SemanticSearch(read_repo=self._read_repo, embedder=self._embedder).execute(
                query=text,
                query_vector=query_vector,
                limit=limit,
                offset=offset,
                scope=scope,
                library_branch_codes=library_branch_codes,
            )
        # Assign to a typed local (not a bare return) so the Any from the
        # loosely-typed read_repo lands in SearchPage rather than tripping
        # no-any-return — same pattern as HybridSearch.
        page: SearchPage = await self._read_repo.search(  # type: ignore[attr-defined]
            query=text,
            limit=limit,
            offset=offset,
            scope=scope,
            library_branch_codes=library_branch_codes,
        )
        return page
