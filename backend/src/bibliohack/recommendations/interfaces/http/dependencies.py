"""FastAPI providers for the recommendations ports (overridable in tests)."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

# Runtime imports — FastAPI evaluates dependency signatures at runtime (see
# the note in identity/interfaces/http/dependencies.py).
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002

from bibliohack.catalog.application.ports import Embedder  # noqa: TC001
from bibliohack.holdings.infrastructure.postgres.branch_repository import (
    PostgresBranchRepository,
)
from bibliohack.identity.domain.user import User  # noqa: TC001
from bibliohack.identity.interfaces.http.dependencies import get_current_user
from bibliohack.interfaces.http.dependencies import get_embedder, get_tx_session
from bibliohack.recommendations.application.ports import (  # noqa: TC001
    CandidateRetriever,
    ColdStartClassifier,
    FeedbackStore,
    RationaleWriter,
    ReadWorkSpotter,
    RecommendationRepository,
    ShelfTasteReader,
)
from bibliohack.recommendations.infrastructure.llm.openrouter_cold_start import (
    NullColdStartClassifier,
    OpenRouterColdStartClassifier,
)
from bibliohack.recommendations.infrastructure.llm.openrouter_rationales import (
    NullRationaleWriter,
    OpenRouterRationaleWriter,
)
from bibliohack.recommendations.infrastructure.llm.openrouter_read_works import (
    NullReadWorkSpotter,
    OpenRouterReadWorkSpotter,
)
from bibliohack.recommendations.infrastructure.postgres.recommendation_repository import (
    PostgresCandidateRetriever,
    PostgresFeedbackStore,
    PostgresRecommendationRepository,
    PostgresShelfTasteReader,
)
from bibliohack.shared.infrastructure.settings import Settings, get_settings


def get_recommendation_repository(
    session: Annotated[AsyncSession, Depends(get_tx_session)],
) -> RecommendationRepository:
    return PostgresRecommendationRepository(session)


def get_shelf_taste_reader(
    session: Annotated[AsyncSession, Depends(get_tx_session)],
) -> ShelfTasteReader:
    return PostgresShelfTasteReader(session)


def get_feedback_store(
    session: Annotated[AsyncSession, Depends(get_tx_session)],
) -> FeedbackStore:
    return PostgresFeedbackStore(session)


def get_candidate_retriever(
    session: Annotated[AsyncSession, Depends(get_tx_session)],
    embedder: Annotated[Embedder | None, Depends(get_embedder)],
) -> CandidateRetriever:
    # The embedder powers cold-start retrieval (§8.3.3); None → cold-start
    # yields an empty batch and the response degrades to empty-profile.
    return PostgresCandidateRetriever(session, embedder=embedder)


async def get_caller_branch_codes(
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_tx_session)],
) -> list[str] | None:
    """The caller's followed branch codes (L4 library-aware recs), or None.

    A dependency (not an inline call) so tests can override it without a DB.
    """
    return await PostgresBranchRepository(session).scope_branch_codes(str(user.id), "mine")


def get_rationale_writer(
    settings: Annotated[Settings, Depends(get_settings)],
) -> RationaleWriter:
    if not settings.semantic_search_enabled or not settings.openrouter_api_key:
        return NullRationaleWriter()
    return OpenRouterRationaleWriter(
        api_key=settings.openrouter_api_key,
        model=settings.recommendation_rationale_model,
        base_url=settings.openrouter_base_url,
    )


def get_read_work_spotter(
    settings: Annotated[Settings, Depends(get_settings)],
) -> ReadWorkSpotter:
    if not settings.semantic_search_enabled or not settings.openrouter_api_key:
        return NullReadWorkSpotter()
    return OpenRouterReadWorkSpotter(
        api_key=settings.openrouter_api_key,
        model=settings.recommendation_rationale_model,
        base_url=settings.openrouter_base_url,
    )


def get_cold_start_classifier(
    settings: Annotated[Settings, Depends(get_settings)],
) -> ColdStartClassifier:
    """The LLM cold-start classifier (§8.3.3), or a Null one without a key."""
    if not settings.semantic_search_enabled or not settings.openrouter_api_key:
        return NullColdStartClassifier()
    return OpenRouterColdStartClassifier(
        api_key=settings.openrouter_api_key,
        model=settings.openrouter_model,
        base_url=settings.openrouter_base_url,
    )
