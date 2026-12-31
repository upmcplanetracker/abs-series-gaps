"""New books by authors you have, also outside the series you collect (NEW_BY_AUTHORS)."""

import datetime
import json
import re

from .http import ApiError
from .text import normalize, series_key, title_key

# Not older than this many days; announced books always count.
RECENT_DAYS = 180
# Authors per query. A reply that is full is asked for again in halves.
BATCH = 25
# Not a person. "Full Cast" and the like are in the author field of many audiobooks.
NOBODY = {"anonymous", "author unknown", "full cast", "unknown", "unknown author", "various", "various authors",
          "various narrators"}


class Followed:
    """The authors to look for, and what you have by each of them."""

    def __init__(self, titles, at_least, ignored=frozenset()):
        """`titles`: [(title, [author, ...])] of the whole library."""
        self.names, self._owned = {}, {}
        for title, authors in titles:
            for name in authors:
                key = normalize(name)
                if key and key not in NOBODY and key not in ignored:
                    self.names.setdefault(key, name)
                    self._owned.setdefault(key, set()).add(title_key(title))
        # The same book as audiobook and as ebook is one title.
        self.names = {key: name for key, name in self.names.items() if len(self._owned[key]) >= at_least}

    def owns(self, author, title):
        return title_key(title) in self._owned[author]


def spellings(name):
    """ "J.K. Rowling" and "J. K. Rowling": Hardcover only finds the exact name."""
    return sorted({name, re.sub(r"\.\s+(?=\w\.)", ".", name), re.sub(r"\.(?=\w)", ". ", name)})


def _batches(followed, client, store, since):
    """(books, error text or None) of every query, from the cache where it is fresh."""
    names = sorted(followed.names.values(), key=str.casefold)
    for start in range(0, len(names), BATCH):
        batch = [spelling for name in names[start:start + BATCH] for spelling in spellings(name)]
        key = json.dumps(["authors", batch])
        try:
            yield store.cached(key, lambda batch=batch: client.author_books(batch, since)), None
        except ApiError as err:
            last, _ = store.last_good(key) or ([], 0)
            yield last, str(err)


def find(followed, config, client, store, today, series_list, reported):
    """([book dict], problem or None): new and announced books you don't have, oldest first.

    Left out: books the run already `reported`, and books of any series in the library or on the
    ignore list. The series part of the report covers those, or you didn't want them.
    """
    day = datetime.date.fromisoformat(today)
    since = (day - datetime.timedelta(days=RECENT_DAYS)).isoformat()
    covered = {series_key(name) for s in series_list for name in (s.name, *s.raw_names)}
    covered |= {series_key(name) for name in config.ignore_series}
    found, problem = {}, None
    for books, error in _batches(followed, client, store, since):
        problem = problem or error
        for book in books:
            by = next((followed.names[key] for key in map(normalize, book["authors"]) if key in followed.names), None)
            if by is None or not since <= book["release_date"]:
                continue
            if book["release_date"] > today and not config.include_upcoming:
                continue
            if book["id"] in reported or book["id"] in config.ignore_books:
                continue
            if any(series_key(name) in covered for name, _ in book["series"]):
                continue
            if any(followed.owns(key, book["title"]) for key in map(normalize, book["authors"])
                   if key in followed.names):
                continue
            found.setdefault(book["id"], {**book, "author": by})
    return sorted(found.values(), key=lambda b: (b["release_date"], b["title"])), problem
