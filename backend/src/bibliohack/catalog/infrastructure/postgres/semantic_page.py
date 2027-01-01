"""Which of the nearest neighbours a page of semantic results has to read.

The index walk returns 200 (id, distance) pairs and a page shows 20. The order
is the distance, and relevance only breaks exact ties (D16), so the page is
known before reading a single record: its slice of the pool, plus whoever is
tied with its first or last row. Reading all 200 records and their relevance to
sort them cost some 180 needless random reads when the data was not in memory.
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
