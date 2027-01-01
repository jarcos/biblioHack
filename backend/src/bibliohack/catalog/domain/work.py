"""Which catalogue records are the same work.

The OPAC has a record per edition and no identifier that joins them, so two
records are told to be one work by comparing what they print: the title,
without the statement of responsibility, and the author. Reader shelves
(Goodreads) write both differently, and compare with the same rules:

    La sombra del miedo / Ragnar Jonasson ; traducción…   Jónasson, Ragnar.
    La sombra del miedo (Dark Iceland, #1)                Ragnar Jónasson
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

# Letters that NFKD doesn't split into a plain letter and a mark.
_LETTERS = str.maketrans({"ð": "d", "ø": "o", "ł": "l", "đ": "d", "þ": "th", "æ": "ae", "œ": "oe"})
_BRACKETED = re.compile(r"\[[^\]\d]*\]")  # [Texto impreso], but not the volume in [2]
_TRAILING_PARENTHESIS = re.compile(r"\s*\([^()]*\)\s*$")  # (Dark Iceland, #1)
_RESPONSIBILITY = re.compile(r"\s/")
_SUBTITLE = re.compile(r"\s*:\s+")
_AFTER_NAME = re.compile(r"[(\[\d]")  # dates and codes: (1964-2020)aut
_PARTICLES = frozenset({"de", "del", "la", "las", "los", "el", "y", "e", "van", "von", "da", "di"})


@dataclass(frozen=True, slots=True)
class Work:
    """A title and an author, reduced to what tells one work from another."""

    title: str
    subtitle: str
    surname: frozenset[str]
    names: frozenset[str]

    @classmethod
    def of(cls, title: str, author: str | None = None, *, subtitle: str | None = None) -> Work:
        printed, *responsibility = _RESPONSIBILITY.split(title, maxsplit=1)
        printed = _BRACKETED.sub(" ", printed).strip(" .") or printed
        printed = _TRAILING_PARENTHESIS.sub("", printed) or printed
        head, *rest = _SUBTITLE.split(printed, maxsplit=1)
        if not author and responsibility:
            author = responsibility[0].split(";")[0]
        name = _AFTER_NAME.split(author or "", maxsplit=1)[0]
        surname = name.split(",")[0]  # the whole name when it isn't inverted
        return cls(
            title=" ".join(_words(head)),
            subtitle=" ".join(_words(rest[0] if rest else subtitle or "")),
            surname=frozenset(_words(surname)) - _PARTICLES,
            names=frozenset(_words(name)) - _PARTICLES,
        )

    def is_same_as(self, other: Work) -> bool:
        """Same title and a surname in common.

        A missing author or subtitle matches any. Two different subtitles don't:
        they are volumes («El señor de los anillos : Las dos torres»).
        """
        if not self.title or self.title != other.title:
            return False
        if self.subtitle and other.subtitle and self.subtitle != other.subtitle:
            return False
        if not self.names or not other.names:
            return True
        return self.shares_author_with(other)

    def shares_author_with(self, other: Work) -> bool:
        return bool(self.surname & other.names) and bool(other.surname & self.names)


class WorkSet:
    """Works already seen, looked up by title."""

    def __init__(self, works: Iterable[Work] = ()) -> None:
        self._by_title: dict[str, list[Work]] = {}
        for work in works:
            self.add(work)

    def add(self, work: Work) -> None:
        self._by_title.setdefault(work.title, []).append(work)

    def __contains__(self, work: Work) -> bool:
        return any(work.is_same_as(seen) for seen in self._by_title.get(work.title, ()))


def _words(text: str) -> list[str]:
    decomposed = unicodedata.normalize("NFKD", text.lower().translate(_LETTERS))
    return re.findall(r"\w+", "".join(c for c in decomposed if not unicodedata.combining(c)))
