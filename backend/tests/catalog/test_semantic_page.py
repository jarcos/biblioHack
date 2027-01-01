"""Which neighbours a semantic page has to ask for, and which it has to read.

Every neighbour asked for costs about two random disk reads when the data is
cold, and a page shows 20. Relevance only breaks exact distance ties, so nothing
beyond the page and its ties can change it.
"""

from __future__ import annotations

from bibliohack.catalog.infrastructure.postgres.semantic_page import (
    neighbours_to_ask,
    rows_deciding_page,
    tie_crosses_the_cut,
)


def test_only_the_page_is_read_when_no_distance_is_tied() -> None:
    pool = [(n, n / 100) for n in range(200)]

    rows, offset = rows_deciding_page(pool, offset=20, limit=20)

    assert [row_id for row_id, _ in rows] == list(range(20, 40))
    assert offset == 0


def test_a_tie_across_either_edge_brings_its_whole_group() -> None:
    pool = [("a", 0.1), ("b", 0.2), ("c", 0.2), ("d", 0.3), ("e", 0.4), ("f", 0.4), ("g", 0.5)]

    rows, offset = rows_deciding_page(pool, offset=2, limit=3)

    assert [row_id for row_id, _ in rows] == ["b", "c", "d", "e", "f"]
    assert offset == 1


def test_the_relaxed_order_of_the_index_walk_is_put_right() -> None:
    rows, _ = rows_deciding_page([("far", 0.3), ("near", 0.1), ("mid", 0.2)], offset=0, limit=2)

    assert [row_id for row_id, _ in rows] == ["near", "mid"]


def test_a_page_past_the_pool_reads_nothing() -> None:
    assert rows_deciding_page([("a", 0.1)], offset=20, limit=20) == ([], 0)


def test_a_page_asks_for_its_rows_and_one_more() -> None:
    """The extra one tells whether there is a next page."""
    assert neighbours_to_ask(offset=0, limit=20, pool=200) == 21
    assert neighbours_to_ask(offset=80, limit=20, pool=200) == 101


def test_no_page_asks_for_more_than_the_pool() -> None:
    assert neighbours_to_ask(offset=180, limit=20, pool=200) == 200


def test_a_tie_between_the_page_and_the_last_row_asked_may_go_on_beyond_it() -> None:
    assert tie_crosses_the_cut([("a", 0.1), ("b", 0.2), ("c", 0.2)], offset=0, limit=2, asked=3)


def test_a_tie_that_ends_before_the_cut_is_complete() -> None:
    rows = [("a", 0.1), ("b", 0.2), ("c", 0.2), ("d", 0.3)]

    assert not tie_crosses_the_cut(rows, offset=0, limit=2, asked=4)


def test_when_the_walk_ran_out_there_is_nothing_beyond_the_cut() -> None:
    assert not tie_crosses_the_cut([("a", 0.2), ("b", 0.2)], offset=0, limit=1, asked=3)


def test_the_tie_is_found_in_the_relaxed_order_of_the_index_walk() -> None:
    assert tie_crosses_the_cut([("c", 0.2), ("a", 0.1), ("b", 0.2)], offset=0, limit=2, asked=3)
