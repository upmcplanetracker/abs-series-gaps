"""Records shared between the sources, the matcher and the report."""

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

    @property
    def author(self):
        """First listed author of the first book that has one."""
        for book in self.books:
            if book.author:
                return book.author.split(",")[0].strip()
        return ""


@dataclass
class CatalogBook:
    """A numbered entry in a Hardcover series."""

    id: int
    title: str
    position: float
    release_date: str = ""
