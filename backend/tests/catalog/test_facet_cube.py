"""The facet cube: counts per combination of the four browse facets.

/catalog/browse used to scan the 1.7M-row catalogue five times per request
(one total + one per facet). The cube is one GROUP BY over the four facet
columns; the total and every facet's counts are then sums over its cells, under
the faceted-navigation rule that a facet's counts ignore that facet's own
filter.
"""

from __future__ import annotations

import pytest

from bibliohack.catalog.domain.facet_cube import (
    FACET_DIMENSIONS,
    FacetCell,
    FacetCube,
    FacetSelection,
    FacetValueCount,
)


def _cell(
    genre: str | None, language: str | None, audience: str | None, form: str | None, n: int
) -> FacetCell:
    return FacetCell(
        genre=genre, language=language, audience=audience, literary_form=form, records=n
    )


# Six combinations, 100 records. NULL is "not classified yet".
_CUBE = FacetCube(
    [
        _cell("narrative", "spa", "adult", "fiction", 40),
        _cell("narrative", "eng", "adult", "fiction", 10),
        _cell("poetry", "spa", "adult", "fiction", 20),
        _cell("narrative", "spa", "children", "fiction", 15),
        _cell(None, "spa", "adult", "non_fiction", 10),
        _cell("drama", None, None, None, 5),
    ]
)


def test_the_four_dimensions_are_the_browse_facets() -> None:
    assert FACET_DIMENSIONS == ("genre", "language", "audience", "literary_form")


def test_total_without_selection_is_every_record() -> None:
    assert _CUBE.total(FacetSelection()) == 100


def test_total_applies_every_selected_value() -> None:
    selection = FacetSelection(genre="narrative", language="spa")
    assert _CUBE.total(selection) == 55


def test_unselected_cells_with_null_values_still_count_toward_the_total() -> None:
    assert _CUBE.total(FacetSelection(language="spa")) == 85


def test_counts_skip_records_without_a_value_for_that_dimension() -> None:
    genre = {c.value: c.records for c in _CUBE.counts("genre", FacetSelection())}
    assert genre == {"narrative": 65, "poetry": 20, "drama": 5}


def test_a_facet_ignores_its_own_filter_so_siblings_stay_visible() -> None:
    selection = FacetSelection(genre="narrative", language="spa")
    genre = {c.value: c.records for c in _CUBE.counts("genre", selection)}
    # Scoped to spa (the other active filter), not to narrative.
    assert genre == {"narrative": 55, "poetry": 20}
    language = {c.value: c.records for c in _CUBE.counts("language", selection)}
    # Scoped to narrative, not to spa.
    assert language == {"spa": 55, "eng": 10}


def test_counts_order_by_records_desc_then_value_and_keep_the_top() -> None:
    cube = FacetCube(
        [
            _cell("b", None, None, None, 3),
            _cell("a", None, None, None, 3),
            _cell("c", None, None, None, 9),
        ]
    )
    assert cube.counts("genre", FacetSelection()) == (
        FacetValueCount(value="c", records=9),
        FacetValueCount(value="a", records=3),
        FacetValueCount(value="b", records=3),
    )
    assert cube.counts("genre", FacetSelection(), top=2) == (
        FacetValueCount(value="c", records=9),
        FacetValueCount(value="a", records=3),
    )


def test_cells_with_the_same_value_add_up() -> None:
    audience = {c.value: c.records for c in _CUBE.counts("audience", FacetSelection())}
    assert audience == {"adult": 80, "children": 15}


def test_an_empty_cube_counts_nothing() -> None:
    empty = FacetCube([])
    assert empty.total(FacetSelection(genre="poetry")) == 0
    assert empty.counts("genre", FacetSelection()) == ()


def test_unknown_dimension_is_rejected() -> None:
    with pytest.raises(ValueError, match="publisher"):
        _CUBE.counts("publisher", FacetSelection())


def test_a_cell_cannot_hold_a_negative_count() -> None:
    with pytest.raises(ValueError, match="records"):
        _cell("poetry", None, None, None, -1)


def test_selection_knows_whether_it_selects_anything() -> None:
    assert FacetSelection().is_empty
    assert not FacetSelection(audience="adult").is_empty
