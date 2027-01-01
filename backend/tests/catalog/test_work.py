"""Which records are the same work. Titles and authors as the OPAC prints them."""

from __future__ import annotations

import pytest

from bibliohack.catalog.domain.work import Work, WorkSet

SHADOW = Work.of(
    "La sombra del miedo / Ragnar Jonasson ; traducción del islandés por Kristinn R. Ólafsson.",
    "Jónasson, Ragnar.",
)


@pytest.mark.parametrize(
    ("title", "author"),
    [
        ("La sombra del miedo.", "Jónasson, Ragnar (1976-)aut"),
        ("La sombra del miedo [Texto impreso] / Ragnar Jónasson.", "Jónasson, Ragnar. XX1074807"),
        ("La sombra del miedo (Dark Iceland, #1)", "Ragnar Jónasson"),
        ("La Sombra del Miedo: Islandia negra", "Ragnar Jonasson"),
        ("La sombra del miedo / Ragnar Jonasson ; traducción de otra persona.", None),
        ("La sombra del miedo", None),
    ],
)
def test_editions_and_shelf_entries_of_a_work_match(title: str, author: str | None) -> None:
    other = Work.of(title, author)
    assert SHADOW.is_same_as(other)
    assert other.is_same_as(SHADOW)


@pytest.mark.parametrize(
    ("title", "author"),
    [
        ("La sombra del viento / Carlos Ruiz Zafón.", "Ruiz Zafón, Carlos (1964-2020)"),
        ("La sombra del miedo / Ana Pérez.", "Pérez, Ana"),
        ("La sombra del miedo", "Ragnar Pérez"),
        ("La sombra del miedo 2", "Jónasson, Ragnar."),
    ],
)
def test_other_titles_and_other_authors_do_not(title: str, author: str) -> None:
    assert not SHADOW.is_same_as(Work.of(title, author))


def test_letters_without_a_decomposition_match_their_plain_form() -> None:
    assert Work.of("La oscuridad lo sabe", "Arnaldur Indriðason (1961-)").is_same_as(
        Work.of("La oscuridad lo sabe", "Arnaldur Indridason")
    )


def test_volumes_told_apart_by_the_subtitle_are_different_works() -> None:
    first = Work.of("El señor de los anillos : La comunidad del anillo", "Tolkien, J. R. R.")
    second = Work.of("El señor de los anillos", "Tolkien, J. R. R.", subtitle="Las dos torres")
    assert not first.is_same_as(second)


def test_a_volume_in_brackets_is_part_of_the_title() -> None:
    first, second = Work.of("Relatos fantásticos."), Work.of("Relatos fantásticos [2] / Varios.")
    assert not first.is_same_as(second)


def test_a_slash_joined_to_the_author_still_ends_the_title() -> None:
    assert Work.of("Berlinguer y el profesor /Anónimo.").title == "berlinguer y el profesor"


def test_a_title_in_brackets_or_parentheses_is_still_a_title() -> None:
    assert Work.of("[Novelas clásicas chinas].").title == "novelas clasicas chinas"
    assert Work.of("(Des)encuentros").title == "des encuentros"
    assert Work.of("(Sin título)").title == "sin titulo"


def test_a_title_without_words_matches_nothing() -> None:
    assert not Work.of("...").is_same_as(Work.of("…"))


def test_a_set_recognises_any_edition_of_what_it_holds() -> None:
    seen = WorkSet([SHADOW])
    assert Work.of("La sombra del miedo", "Ragnar Jónasson") in seen
    assert Work.of("La isla", "Ragnar Jónasson") not in seen
