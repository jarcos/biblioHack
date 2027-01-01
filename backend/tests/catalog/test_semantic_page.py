"""Which neighbours the semantic page query has to read.

The pool holds 200 neighbours and a page shows 20. Relevance only breaks exact
distance ties, so the other 180 can't change the page, and reading them costs a
random disk read each when the data is cold.
"""

from __future__ import annotations

from bibliohack.catalog.infrastructure.postgres.semantic_page import rows_deciding_page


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
