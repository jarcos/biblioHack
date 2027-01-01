"""Which of the nearest neighbours a page of semantic results needs.

Each neighbour the index walk returns costs about two random disk reads when the
data is cold: Postgres takes the distance it returns from the full vector, which
lives in TOAST, not from the index (2027-01-01: 200 neighbours, some 390 reads,
5 s). So a page asks for its own rows and one more, which tells whether there is
a next page.

The order is the distance, and relevance only breaks exact ties (D16), so the
records to read are known before reading any: the page's slice, plus whoever is
tied with its first or last row. Editions with the same text have the same
vector, so ties do happen; one that reaches the last row asked for may go on
beyond it, and the caller has to ask for more.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence


def rows_deciding_page[T](
    pool: Sequence[tuple[T, float]], *, offset: int, limit: int
) -> tuple[list[tuple[T, float]], int]:
    """The pool rows that can appear in the page, and the page's offset in them."""
    ranked = sorted(pool, key=lambda row: row[1])
    page = ranked[offset : offset + limit]
    if not page:
        return [], 0
    distances = [distance for _, distance in ranked]
    start = bisect_left(distances, page[0][1])
    end = bisect_right(distances, page[-1][1])
    return ranked[start:end], offset - start


def neighbours_to_ask(*, offset: int, limit: int, pool: int) -> int:
    """The page's last row and one more, never beyond the pool."""
    return min(pool, offset + limit + 1)


def tie_crosses_the_cut[T](
    rows: Sequence[tuple[T, float]], *, offset: int, limit: int, asked: int
) -> bool:
    """Whether the page's last row is tied with the last of the `asked` ones."""
    if len(rows) < asked:
        return False  # the walk ran out: there is nothing beyond
    distances = sorted(distance for _, distance in rows)
    return distances[min(offset + limit, len(distances)) - 1] == distances[-1]
