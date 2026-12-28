"""Titles whose part before the colon names a franchise, not a book."""

import unittest

from abs_series_gaps.match import find_format_gaps, find_missing, owned_by_title
from abs_series_gaps.models import CatalogBook, OwnedBook, Series
from abs_series_gaps.run import _split_book

TODAY = "2026-12-28"


def owned(title, sequence="", kind="audio"):
    return OwnedBook(title=title, sequence=sequence, asin="", isbn="", author="Timothy Zahn",
                     formats=frozenset({kind}), source="ABS")


def catalog(*titles):
    return [CatalogBook(id=n, title=title, position=float(n), release_date="1991-01-01", slug="x")
            for n, title in enumerate(titles, 1)]


THRAWN = catalog("Star Wars: Heir to the Empire", "Star Wars: Dark Force Rising", "Star Wars: The Last Command")


class FranchiseTitles(unittest.TestCase):
    def missing(self, name, books, listed):
        return [b.id for b in find_missing(Series(name, books), listed, frozenset(), TODAY)[0]]

    def test_one_book_does_not_stand_for_the_whole_franchise(self):
        for sequence in ("1", ""):
            with self.subTest(sequence=sequence):
                books = [owned("Star Wars: Heir to the Empire", sequence)]
                self.assertEqual(self.missing("Thrawn Trilogy", books, THRAWN), [2, 3])

    def test_only_one_catalog_title_has_the_prefix(self):
        listed = catalog("Heir to the Empire", "Star Wars: Dark Force Rising")
        self.assertEqual(self.missing("Thrawn", [owned("Star Wars: Heir to the Empire", "1")], listed), [2])

    def test_series_named_like_the_franchise(self):
        listed = catalog("Halo: The Fall of Reach", "Halo: The Flood")
        self.assertEqual(self.missing("Halo", [owned("Halo: The Flood")], listed), [1])

    def test_title_that_is_the_series_name(self):
        listed = catalog("Saga: Volume One", "Saga: Volume Two")
        self.assertEqual(self.missing("Saga", [owned("Saga", "1")], listed), [2])
        self.assertEqual(self.missing("Saga", [owned("Saga: Book One", "1")], listed), [2])
        self.assertEqual(self.missing("Saga", [owned("Saga (Unabridged)")], catalog("Saga", "Other")), [2])

    def test_other_subtitles_still_match(self):
        for mine, theirs in (("Idoru", "Idoru: A Novel"), ("Idoru: A Novel", "Idoru"),
                             ("Idoru: A Novel", "Idoru: Bridge Trilogy, Book 2"), ("Idoru [Unabridged]", "Idoru")):
            with self.subTest(mine=mine, theirs=theirs):
                self.assertEqual(self.missing("Bridge", [owned(mine)], catalog("Virtual Light", theirs)), [1])

    def test_formats(self):
        series = Series("Thrawn", [owned("Star Wars: Heir to the Empire", "1", "ebook"),
                                   owned("Star Wars: Dark Force Rising", "2")])
        gaps = find_format_gaps(series, THRAWN, frozenset(), {"audio"})
        self.assertEqual([(b.id, set(have)) for b, have, _ in gaps], [(1, {"ebook"})])

    def test_no_titles(self):
        self.assertEqual(owned_by_title(Series("X", [owned("")]), catalog("", "A")), set())


class SplitBooks(unittest.TestCase):
    def test_parts_and_books(self):
        for titles, split in (
            (("Dune: Part 1", "Dune: Part 2"), True), (("Dune: Disc One", "Dune"), True), (("It", "It"), True),
            (("Dune: 1", "Dune: 2"), True), (("The Stand", "The Stand: Complete and Uncut"), True),
            (("Star Wars: Heir to the Empire", "Star Wars: Dark Force Rising"), False),
            (("Minecraft: The Island", "Minecraft: The Crash"), False), (("A", "B"), False), (("A",), False),
        ):
            with self.subTest(titles=titles):
                self.assertEqual(_split_book(Series("S", [owned(t) for t in titles])) is not None, split)


if __name__ == "__main__":
    unittest.main()
