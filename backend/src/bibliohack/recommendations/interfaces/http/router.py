"""FastAPI router for recommendations (/api/recommendations).

Auth-required by design: a recommendation is derived from one user's shelf
and is served only to that user. Under /api/* per the tunnel-routing rule.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status

# Runtime imports — FastAPI evaluates endpoint signatures at runtime (see
# the note in identity/interfaces/http/dependencies.py).
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002

from bibliohack.catalog.interfaces.http.schemas import CatalogRecordSummarySchema, CoverSchema
from bibliohack.identity.domain.user import User  # noqa: TC001
from bibliohack.identity.interfaces.http.dependencies import get_current_user
from bibliohack.interfaces.http.dependencies import get_tx_session
from bibliohack.recommendations.application.ports import (  # noqa: TC001
    CandidateRetriever,
    ColdStartClassifier,
    FeedbackStore,
    RationaleWriter,
    ReadWorkSpotter,
    RecommendationRepository,
    ShelfTasteReader,
)
from bibliohack.recommendations.application.use_cases.get_recommendations import (
    GetRecommendations,
)
from bibliohack.recommendations.application.use_cases.record_feedback import RecordFeedback
from bibliohack.recommendations.domain.feedback import FeedbackSignal
from bibliohack.recommendations.interfaces.http.dependencies import (
    get_caller_branch_codes,
    get_candidate_retriever,
    get_cold_start_classifier,
    get_feedback_store,
    get_rationale_writer,
    get_read_work_spotter,
    get_recommendation_repository,
    get_shelf_taste_reader,
)
from bibliohack.recommendations.interfaces.http.schemas import (
    FeedbackRequestSchema,
    FeedbackResponseSchema,
    RecommendationItemSchema,
    RecommendationsResponseSchema,
)
from bibliohack.shared.application.result import Err
from bibliohack.shared.infrastructure.settings import Settings, get_settings

if TYPE_CHECKING:
    from bibliohack.catalog.application.dto import CatalogRecordSummary
    from bibliohack.recommendations.domain.recommendation import Recommendation

router = APIRouter(prefix="/api/recommendations", tags=["recommendations"])


@router.get("", response_model=RecommendationsResponseSchema)
async def get_recommendations(
    user: Annotated[User, Depends(get_current_user)],
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_tx_session)],
    shelf: Annotated[ShelfTasteReader, Depends(get_shelf_taste_reader)],
    retriever: Annotated[CandidateRetriever, Depends(get_candidate_retriever)],
    read_works: Annotated[ReadWorkSpotter, Depends(get_read_work_spotter)],
    rationales: Annotated[RationaleWriter, Depends(get_rationale_writer)],
    repository: Annotated[RecommendationRepository, Depends(get_recommendation_repository)],
    classifier: Annotated[ColdStartClassifier, Depends(get_cold_start_classifier)],
    feedback: Annotated[FeedbackStore, Depends(get_feedback_store)],
    library_codes: Annotated[list[str] | None, Depends(get_caller_branch_codes)],
    nearby: Annotated[
        bool,
        Query(description="Only recommend titles borrowable in your followed branches."),
    ] = False,
) -> RecommendationsResponseSchema:
    """The caller's current recommendation batch (cached per shelf state).

    Library-aware (L4): titles borrowable in the user's followed branches are
    boosted up the ranking; `nearby=true` hard-filters to only those. Users who
    follow no branches get the plain taste-based batch.
    """
    result = await GetRecommendations(
        shelf=shelf,
        retriever=retriever,
        read_works=read_works,
        rationales=rationales,
        repository=repository,
        classifier=classifier,
        feedback=feedback,
        limit=settings.recommendations_limit,
    ).execute(str(user.id), library_codes=library_codes, nearby_only=nearby)

    if isinstance(result, Err):
        return RecommendationsResponseSchema(reason=result.error.value, items=[])
    outcome = result.value
    return RecommendationsResponseSchema(
        reason="ok",
        cold_start=outcome.cold_start,
        inferred_tastes=list(outcome.inferred_tastes),
        items=await _enrich(session, outcome.recommendations),
    )


@router.post("/feedback", response_model=FeedbackResponseSchema)
async def record_feedback(
    body: FeedbackRequestSchema,
    user: Annotated[User, Depends(get_current_user)],
    feedback: Annotated[FeedbackStore, Depends(get_feedback_store)],
) -> FeedbackResponseSchema:
    """Record one like/dislike/«más como esto»/«no me interesa» on a record.

    Writing the signal busts the caller's recommendations cache (§D4), so the
    next `GET /api/recommendations` regenerates against the new taste weights.
    The signal's `Literal` type already bars `read_rating` (P2), so the use
    case's guard is a belt-and-braces 422.
    """
    result = await RecordFeedback(feedback=feedback).execute(
        str(user.id), str(body.record_id), FeedbackSignal(body.signal)
    )
    if isinstance(result, Err):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=result.error.value
        )
    return FeedbackResponseSchema(ok=True)


async def _enrich(
    session: AsyncSession, recommendations: tuple[Recommendation, ...]
) -> list[RecommendationItemSchema]:
    """Join the catalogue projection (cover + availability) onto each item."""
    if not recommendations:
        return []
    from bibliohack.catalog.infrastructure.postgres.catalog_read_repository import (
        PostgresCatalogReadRepository,
    )

    summaries = await PostgresCatalogReadRepository(session).summaries_by_record_ids(
        [UUID(r.record_id) for r in recommendations]
    )
    items: list[RecommendationItemSchema] = []
    for recommendation in recommendations:
        summary = summaries.get(UUID(recommendation.record_id))
        if summary is None:
            continue  # record pruned since generation — just skip it
        items.append(
            RecommendationItemSchema(
                record_id=UUID(recommendation.record_id),
                record=_summary_to_schema(summary),
                score=recommendation.score,
                rationale=recommendation.rationale,
            )
        )
    return items


def _summary_to_schema(summary: CatalogRecordSummary) -> CatalogRecordSummarySchema:
    cover = (
        CoverSchema(status=summary.cover.status, source=summary.cover.source, url=summary.cover.url)
        if summary.cover is not None
        else None
    )
    return CatalogRecordSummarySchema(
        titn=summary.titn,
        title=summary.title,
        authors=list(summary.authors),
        publisher=summary.publisher,
        pub_year=summary.pub_year,
        copies_count=summary.copies_count,
        audience=summary.audience,
        literary_form=summary.literary_form,
        available_count=summary.available_count,
        available_branch_codes=list(summary.available_branch_codes),
        available_at_primary=summary.available_at_primary,
        cover=cover,
    )
