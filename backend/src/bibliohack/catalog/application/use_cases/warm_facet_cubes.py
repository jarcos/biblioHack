"""WarmFacetCubes — build the browse facet counts before the first reader asks.

Each API process caches its facet cubes and builds them on first use. The
whole-catalogue cube takes seconds and the network-wide «solo disponibles» one
20-38 s (measured 2026-12-12 and 13), so after every deploy the first reader to
tick "available" waited that long. The API runs this at startup, behind the
reader, so the first request finds the cube built (or joins the build already
under way, since the caches share an in-flight first load).

Best-effort: a cube that fails to build is reported and the next read builds it
as it always did. Per-reader scopes (their libraries) aren't known up front;
only scopes every anonymous reader can ask for are warmed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import structlog

from bibliohack.catalog.domain.facet_cube import CubeScope

if TYPE_CHECKING:
    from collections.abc import Sequence

    from bibliohack.catalog.application.ports import FacetCubeSource, ScopedFacetCubes

DEFAULT_WARM_SCOPES: tuple[CubeScope, ...] = (CubeScope.of(available_only=True),)


@dataclass(frozen=True, slots=True)
class WarmReport:
    failed: tuple[str, ...]


def _label(scope: CubeScope) -> str:
    parts = ["scope"]
    if scope.library_branch_codes is not None:
        parts.append("libraries=" + ",".join(sorted(scope.library_branch_codes)))
    if scope.available_only:
        parts.append("available_only")
    if scope.available_at is not None:
        parts.append(f"at={scope.available_at}")
    return " ".join(parts)


class WarmFacetCubes:
    def __init__(
        self,
        catalogue: FacetCubeSource,
        scoped: ScopedFacetCubes,
        *,
        scopes: Sequence[CubeScope] = DEFAULT_WARM_SCOPES,
    ) -> None:
        self._catalogue = catalogue
        self._scoped = scoped
        self._scopes = tuple(scopes)

    async def execute(self) -> WarmReport:
        log = structlog.get_logger()
        failed: list[str] = []
        try:
            await self._catalogue.load()
        except Exception as exc:  # best-effort: the next read builds it
            failed.append("catalogue")
            log.warning("facet_cubes.warm_failed", cube="catalogue", error=str(exc))
        for scope in self._scopes:
            try:
                await self._scoped.load(scope)
            except Exception as exc:  # best-effort, as above
                failed.append(_label(scope))
                log.warning("facet_cubes.warm_failed", cube=_label(scope), error=str(exc))
        log.info("facet_cubes.warmed", failed=failed)
        return WarmReport(failed=tuple(failed))
