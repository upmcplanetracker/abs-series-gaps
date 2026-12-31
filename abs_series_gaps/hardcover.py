"""Hardcover GraphQL client: rate limited, one top-level field per request."""

import datetime
import math
import re
import time
import urllib.parse

from .http import ApiError, expect, request_json
from .models import CatalogBook
from .text import as_text

URL = "https://api.hardcover.app/v1/graphql"
SITE = "https://hardcover.app"
# Free plan is 60 requests/minute; stay just under it.
MIN_INTERVAL = 1.1
# Identifiers per editions query; each usually matches one edition, far under the row limit.
BATCH = 50
# "limit" in the editions query: a reply this long may have been cut.
ROW_LIMIT = 100
# Hasura answers a bad, expired or under-scoped key with HTTP 200 and one of these codes.
AUTH_CODES = {"invalid-jwt", "invalid-headers", "access-denied"}

# The cheapest query: tells whether the service and the key work.
ME = "query Me { me { username } }"

EDITIONS = """
query Editions($where: editions_bool_exp!) {
  editions(where: $where, limit: 100) {
    asin isbn_10 isbn_13
    book { id book_series { series { id name canonical_id } } }
  }
}"""

SERIES_BY_NAME = """
query SeriesByName($name: String!) {
  series(where: {name: {_eq: $name}, books_count: {_gt: 0}, canonical_id: {_is_null: true}},
         limit: 10) { id name author { name } }
}"""

SEARCH = """
query SearchSeries($query: String!) {
  search(query: $query, query_type: "Series", per_page: 5) { results }
}"""

SERIES_BOOKS = """
query SeriesBooks($id: Int!) {
  series(where: {id: {_eq: $id}}) {
    id name slug author { name }
    book_series(
      distinct_on: position
      order_by: [{position: asc}, {book: {users_count: desc}}]
      where: {compilation: {_eq: false},
              book: {canonical_id: {_is_null: true}, is_partial_book: {_eq: false}}}
    ) { position book { id title release_date slug } }
  }
}"""

# Books, not editions; without duplicates and collections. A book nobody has on a shelf is mostly a wrong entry.
AUTHOR_BOOKS = """
query AuthorBooks($names: [String!]!, $since: date!) {
  books(
    where: {contributions: {author: {name: {_in: $names}}}, release_date: {_gte: $since},
            canonical_id: {_is_null: true}, compilation: {_eq: false}, users_count: {_gt: 0}}
    order_by: [{release_date: desc}, {id: asc}]
    limit: 100
  ) {
    id title slug release_date is_partial_book
    contributions { contribution author { name } }
    book_series { position series { name } }
  }
}"""


def _integer(value):
    """True for an int that is not a bool."""
    return isinstance(value, int) and not isinstance(value, bool)


def _date(value):
    """ "YYYY-MM-DD" from a release date, or "" (no date: not reported).

    Only the date part: a time suffix would sort after "today". Anything else
    would compare wrongly against today as text.
    """
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value[:10]):
        return ""
    try:
        return datetime.date.fromisoformat(value[:10]).isoformat()
    except ValueError:  # 0000-00-00, 2001-02-31
        return ""


def _position(value):
    """Series position as a finite float, or None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


class Hardcover:
    """Thin client over the few queries the matcher needs."""

    def __init__(self, token, post=request_json, clock=time.monotonic, sleep=time.sleep):
        self.token = token.removeprefix("Bearer ").strip()
        self._post, self._clock, self._sleep = post, clock, sleep
        self._last = None
        self.requests = 0

    def query(self, query, variables):
        """Run one query, pacing requests; raise ApiError on GraphQL errors."""
        if self._last is not None:
            delay = MIN_INTERVAL - (self._clock() - self._last)
            if delay > 0:
                self._sleep(delay)
        self._last = self._clock()
        self.requests += 1
        reply = expect(self._post(URL, self.token, {"query": query, "variables": variables}),
                       dict, "Hardcover reply")
        errors = reply.get("errors")
        if errors or not isinstance(reply.get("data"), dict):
            codes = {(e.get("extensions") or {}).get("code") for e in errors or []
                     if isinstance(e, dict)}
            # 401 makes the run stop instead of failing every series one by one.
            status = 401 if codes & AUTH_CODES else None
            raise ApiError(f"Hardcover query failed: {errors or reply}", status)
        return reply["data"]

    def ping(self):
        """Raise ApiError if Hardcover does not answer or rejects the key."""
        self.query(ME, {})

    def _rows(self, query, variables, field):
        """The list in `field` of the reply.

        A missing or null list is a broken reply, not "no results": taken as
        empty, it would be cached as "no such series" for CACHE_DAYS.
        """
        return expect(self.query(query, variables).get(field), list, f"Hardcover '{field}'")

    def editions(self, asins, isbns):
        """Editions matching any of the given ASINs or ISBNs.

        Sent in batches so a long series cannot hit the query's row limit and
        lose matches silently.
        """
        pairs = [("asin", a) for a in asins]
        for length, column in ((10, "isbn_10"), (13, "isbn_13")):
            pairs += [(column, i) for i in isbns if len(i) == length]
        found = []
        for start in range(0, len(pairs), BATCH):
            found += self._editions(pairs[start:start + BATCH])
        return found

    def _editions(self, pairs):
        """One batch of (column, identifier); halved and asked again if the reply was full."""
        columns = {}
        for column, value in pairs:
            columns.setdefault(column, []).append(value)
        clauses = [{column: {"_in": values}} for column, values in columns.items()]
        rows = self._rows(EDITIONS, {"where": {"_or": clauses}}, "editions")
        if len(rows) >= ROW_LIMIT and len(pairs) > 1:
            half = len(pairs) // 2
            return self._editions(pairs[:half]) + self._editions(pairs[half:])
        return [r for r in rows if isinstance(r, dict) and isinstance(r.get("book"), dict)]

    def series_by_name(self, name):
        """Series whose name matches exactly."""
        rows = self._rows(SERIES_BY_NAME, {"name": name}, "series")
        return [r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), int)]

    def search_series(self, text):
        """Fuzzy series search; returns hit documents that carry a numeric id."""
        search = expect(self.query(SEARCH, {"query": text}).get("search"), dict, "Hardcover 'search'")
        results = expect(search.get("results"), dict, "Hardcover search results")
        # The search engine always sends "hits", empty when nothing matched; an error reply has none.
        hits = expect(results.get("hits"), list, "Hardcover search hits")
        docs = [h.get("document") for h in hits if isinstance(h, dict)]
        # Search ranks empty duplicates ("Bridge Trilogy", 0 books) as high as the real series.
        return [d for d in docs if isinstance(d, dict) and str(d.get("id", "")).isdecimal()
                and d.get("books_count") != 0]

    def series_books(self, series_id):
        """{name, slug, author, books} for one series, or None if unknown."""
        rows = self._rows(SERIES_BOOKS, {"id": series_id}, "series")
        if not rows:
            return None
        books = []
        # Missing or null is a broken reply too: as "numbers none of its books" it would be cached.
        for row in expect(rows[0].get("book_series"), list, "Hardcover 'book_series'"):
            book = row.get("book") if isinstance(row, dict) else None
            # Deleted books come back as null; unnumbered ones have no position. Without an
            # integer ID a book can't be matched, ignored or remembered as seen (a NULL
            # would get an arbitrary row ID in the gaps table).
            position = _position(row.get("position")) if isinstance(book, dict) else None
            if position is None or not _integer(book.get("id")):
                continue
            books.append(CatalogBook(
                id=book["id"],
                title=as_text(book.get("title")),
                position=position,
                release_date=_date(book.get("release_date")),
                slug=as_text(book.get("slug")),
            ))
        series = rows[0]
        return {
            "name": as_text(series.get("name")),
            "slug": as_text(series.get("slug")),
            "author": as_text((series.get("author") or {}).get("name")),
            "books": books,
        }

    def author_books(self, names, since):
        """Books by any of these authors, released on or after `since` or announced.

        [{id, title, slug, release_date, authors, series: [(name, position or None)]}]. A full reply
        may have been cut, so then each half of the names is asked for on its own.
        """
        rows = self._rows(AUTHOR_BOOKS, {"names": names, "since": since}, "books")
        if len(rows) >= ROW_LIMIT and len(names) > 1:
            half = len(names) // 2
            return self.author_books(names[:half], since) + self.author_books(names[half:], since)
        found = []
        for row in rows:
            if not isinstance(row, dict) or not _integer(row.get("id")) or row.get("is_partial_book"):
                continue
            found.append({
                "id": row["id"], "title": as_text(row.get("title")), "slug": as_text(row.get("slug")),
                "release_date": _date(row.get("release_date")),
                "authors": [as_text(c["author"].get("name")) for c in _dicts(row.get("contributions"))
                            if isinstance(c.get("author"), dict) and _writes(c.get("contribution"))],
                "series": [(as_text(s["series"].get("name")), _position(s.get("position")))
                           for s in _dicts(row.get("book_series")) if isinstance(s.get("series"), dict)],
            })
        return found


def _dicts(value):
    """The dicts of a list that comes from Hardcover; [] for anything else."""
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _writes(role):
    """True for an author's contribution. The role is often empty; narrators and translators have one."""
    role = as_text(role).casefold()
    return not role or "author" in role or "writer" in role


def book_url(slug):
    """Hardcover page for a book, or "" without a slug."""
    return f"{SITE}/books/{urllib.parse.quote(slug, safe='')}" if slug else ""


def series_url(slug):
    """Hardcover page for a series, or "" without a slug."""
    return f"{SITE}/series/{urllib.parse.quote(slug, safe='')}" if slug else ""
