"""Health and version endpoints.

Kept deliberately minimal: a real readiness check (DB / Redis pings) lands in
M1 when those dependencies actually exist at runtime.
"""

from __future__ import annotations

from datetime import date  # noqa: TC003 - pydantic resolves the annotation at runtime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from bibliohack import __version__
from bibliohack.shared.infrastructure.settings import Settings, get_settings

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    """Minimal liveness response."""

    status: Literal["ok"]
    version: str


@router.get("/healthz", response_model=HealthResponse)
async def healthz() -> HealthResponse:
    """Liveness probe. Always returns 200 if the process is up."""
    return HealthResponse(status="ok", version=__version__)


@router.get("/version", response_model=HealthResponse)
async def version() -> HealthResponse:
    """Version endpoint — same payload as /healthz, separate URL for clarity."""
    return HealthResponse(status="ok", version=__version__)


class StatusResponse(BaseModel):
    """What the web needs to know about the system's operating mode."""

    frozen_since: date | None
    semantic_search: bool


@router.get("/api/status", response_model=StatusResponse)
async def status(settings: Annotated[Settings, Depends(get_settings)]) -> StatusResponse:
    """Operating mode: `frozen_since` is set while the crawler is hibernated."""
    return StatusResponse(
        frozen_since=settings.frozen_since, semantic_search=settings.semantic_search_enabled
    )
