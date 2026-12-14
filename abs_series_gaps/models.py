"""Records shared between the sources, the matcher and the report."""

import re
from dataclasses import dataclass, field


@dataclass
class OwnedBook:
    """One library item that belongs to a series."""

    title: str
    sequence: str = ""
    asin: str = ""
    isbn: str = ""
    author: str = ""


@dataclass
class Series:
    """A series as it exists in Audiobookshelf."""

    name: str
    books: list = field(default_factory=list)
    # The names ABS uses for it, before cleaning; shown when they differ.
    abs_names: set = field(default_factory=set)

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


@dataclass
class CatalogBook:
    """A numbered entry in a Hardcover series."""

    id: int
    title: str
    position: float
    release_date: str = ""
    slug: str = ""
