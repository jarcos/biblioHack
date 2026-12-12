"""The browse facet cube — record counts per combination of the four facets.

The catalogue navigator shows a total and four facets (genre, language,
audience, literary form). Computing each one with its own query meant five
scans of the whole catalogue per page view. The cube is the same information
folded once: how many records carry each combination of the four values. The
total and every facet's counts are sums over its cells.

Faceted-navigation rule (the reason this lives in the domain): a facet's counts
honour every active filter *except its own*, so choosing a value never hides
its siblings. `None` means "not classified yet" — such records count toward
totals but never appear as a facet value.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

FACET_DIMENSIONS: tuple[str, ...] = ("genre", "language", "audience", "literary_form")

_DEFAULT_TOP = 30


@dataclass(frozen=True, slots=True)
class FacetSelection:
    """The facet values a reader has picked; `None` leaves a facet open."""

    genre: str | None = None
    language: str | None = None
    audience: str | None = None
    literary_form: str | None = None

    @property
    def is_empty(self) -> bool:
        return all(getattr(self, f.name) is None for f in fields(self))

    def admits(self, cell: FacetCell, *, ignoring: str | None = None) -> bool:
        """Whether `cell` matches every picked value, optionally ignoring one facet."""
        for dimension in FACET_DIMENSIONS:
            wanted = getattr(self, dimension)
            if dimension == ignoring or wanted is None:
                continue
            if getattr(cell, dimension) != wanted:
                return False
        return True


@dataclass(frozen=True, slots=True)
class CubeScope:
    """A set of records whose cube is worth keeping: the reader's libraries
    and/or what is on the shelf now («solo disponibles»).

    Author and year filters are not part of it; they narrow to sets too varied
    to cache, and are counted live. `available_at` is the reader's library when
    «disponible» means "at my library"; `None` means anywhere in the network.
    """

    library_branch_codes: frozenset[str] | None = None
    available_only: bool = False
    available_at: str | None = None

    def __post_init__(self) -> None:
        if self.available_at is not None and not self.available_only:
            msg = "available_at only applies with available_only"
            raise ValueError(msg)
        if self.library_branch_codes is not None and not self.library_branch_codes:
            msg = "an empty library list matches nothing; use None for the whole catalogue"
            raise ValueError(msg)

    @classmethod
    def of(
        cls,
        *,
        library_branch_codes: Iterable[str] | None = None,
        available_only: bool = False,
        available_at: str | None = None,
    ) -> CubeScope:
        codes = None if library_branch_codes is None else frozenset(library_branch_codes)
        return cls(codes, available_only, available_at)

    @property
    def is_whole_catalogue(self) -> bool:
        return self.library_branch_codes is None and not self.available_only


@dataclass(frozen=True, slots=True)
class FacetCell:
    """One combination of facet values and how many records carry it."""

    genre: str | None
    language: str | None
    audience: str | None
    literary_form: str | None
    records: int

    def __post_init__(self) -> None:
        if self.records < 0:
            msg = f"a facet cell cannot hold negative records ({self.records})"
            raise ValueError(msg)


@dataclass(frozen=True, slots=True)
class FacetValueCount:
    """One value of a facet with the number of records that carry it."""

    value: str
    records: int


class FacetCube:
    """Record counts per combination of the four browse facets."""

    __slots__ = ("_cells",)

    def __init__(self, cells: Iterable[FacetCell]) -> None:
        self._cells = tuple(cells)

    def total(self, selection: FacetSelection) -> int:
        """Records matching every picked value."""
        return sum(cell.records for cell in self._cells if selection.admits(cell))

    def counts(
        self, dimension: str, selection: FacetSelection, *, top: int = _DEFAULT_TOP
    ) -> tuple[FacetValueCount, ...]:
        """The `top` values of `dimension`, most records first, ties by value.

        Counted over the other facets' picks only — this facet's own pick is
        ignored, so its siblings keep their counts.
        """
        if dimension not in FACET_DIMENSIONS:
            msg = f"unknown facet dimension {dimension!r}; expected one of {FACET_DIMENSIONS}"
            raise ValueError(msg)
        by_value: dict[str, int] = {}
        for cell in self._cells:
            value = getattr(cell, dimension)
            if value is None or not selection.admits(cell, ignoring=dimension):
                continue
            by_value[value] = by_value.get(value, 0) + cell.records
        ranked = sorted(by_value.items(), key=lambda item: (-item[1], item[0]))
        return tuple(FacetValueCount(value=v, records=n) for v, n in ranked[:top])

    def minus(self, other: FacetCube) -> FacetCube:
        """This cube with `other`'s records taken out, combination by combination.

        For a subset that is cheap to count from its complement: the records
        available now are the catalogue minus the few with no copy on the
        shelf. `other` must be a sub-cube of this one (counted over the same
        snapshot of the data); a combination it empties disappears.
        """
        remaining = {_combination(cell): cell.records for cell in self._cells}
        for cell in other._cells:
            key = _combination(cell)
            held = remaining.get(key, 0)
            if cell.records > held:
                msg = f"cannot remove {cell.records} records from {key}, which holds {held}"
                raise ValueError(msg)
            remaining[key] = held - cell.records
        return FacetCube(
            FacetCell(genre=g, language=lang, audience=a, literary_form=f, records=n)
            for (g, lang, a, f), n in remaining.items()
            if n > 0
        )


def _combination(cell: FacetCell) -> tuple[str | None, str | None, str | None, str | None]:
    return (cell.genre, cell.language, cell.audience, cell.literary_form)
