"""Records shared between the sources, the matcher and the report."""

import re
from dataclasses import dataclass, field

from .text import series_key


@dataclass
class OwnedBook:
    """One library item that belongs to a series."""

    title: str
    sequence: str = ""
    asin: str = ""
    isbn: str = ""
    author: str = ""
    # "audio" and/or "ebook"; display only, matching ignores it.
    formats: frozenset = frozenset()
    # "ABS" or "Calibre": where the copy is; display only.
    source: str = ""


@dataclass
class Series:
    """A series as it exists in the library (Audiobookshelf and/or Calibre)."""

    name: str
    books: list = field(default_factory=list)
    # The names the library uses for it, before cleaning; shown when they differ.
    raw_names: set = field(default_factory=set)

    @property
    def author(self):
        """First listed author of the first book that has one (for display)."""
        for book in self.books:
            if book.author:
                return book.author.split(",")[0].strip()
        return ""

    @property
    def authors(self):
        """Every author of every book; co-authors count ("Brian Herbert, Kevin J. Anderson")."""
        names = set()
        for book in self.books:
            for name in re.split(r",|&|\band\b", book.author or ""):
                if name.strip():
                    names.add(name.strip())
        return names


def merge(*series_lists):
    """One list of series from several sources, merged by cleaned name (series_key)."""
    merged = {}
    for series_list in series_lists:
        for series in series_list:
            target = merged.setdefault(series_key(series.name), Series(series.name))
            target.books.extend(series.books)
            target.raw_names |= series.raw_names
    return sorted(merged.values(), key=lambda s: s.name.casefold())


@dataclass
class CatalogBook:
    """A numbered entry in a Hardcover series."""

    id: int
    title: str
    position: float
    release_date: str = ""
    slug: str = ""
