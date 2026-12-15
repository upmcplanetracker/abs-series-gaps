"""Hardcover GraphQL client: rate limited, one top-level field per request."""

import re
import time

from .http import ApiError, expect, request_json
from .models import CatalogBook

URL = "https://api.hardcover.app/v1/graphql"
SITE = "https://hardcover.app"
# Free plan is 60 requests/minute; stay just under it.
MIN_INTERVAL = 1.1
# Identifiers per editions query; each usually matches one edition, far under the row limit.
BATCH = 50
# Hasura answers a bad, expired or under-scoped key with HTTP 200 and one of these codes.
AUTH_CODES = {"invalid-jwt", "invalid-headers", "access-denied"}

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
    return value[:10]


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
            columns = {}
            for column, value in pairs[start:start + BATCH]:
                columns.setdefault(column, []).append(value)
            clauses = [{column: {"_in": values}} for column, values in columns.items()]
            rows = self.query(EDITIONS, {"where": {"_or": clauses}}).get("editions") or []
            found += [r for r in rows if isinstance(r, dict) and isinstance(r.get("book"), dict)]
        return found

    def series_by_name(self, name):
        """Series whose name matches exactly."""
        rows = self.query(SERIES_BY_NAME, {"name": name}).get("series") or []
        return [r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), int)]

    def search_series(self, text):
        """Fuzzy series search; returns hit documents that carry a numeric id."""
        results = (self.query(SEARCH, {"query": text}).get("search") or {}).get("results")
        hits = results.get("hits") if isinstance(results, dict) else None
        docs = [h.get("document") for h in hits or [] if isinstance(h, dict)]
        # Search ranks empty duplicates ("Bridge Trilogy", 0 books) as high as the real series.
        return [d for d in docs if isinstance(d, dict) and str(d.get("id", "")).isdecimal()
                and d.get("books_count") != 0]

    def series_books(self, series_id):
        """{name, slug, author, books} for one series, or None if unknown."""
        rows = self.query(SERIES_BOOKS, {"id": series_id}).get("series")
        if not rows:
            return None
        books = []
        for row in rows[0].get("book_series") or []:
            book = row.get("book") if isinstance(row, dict) else None
            # Deleted books come back as null; unnumbered ones have no position. Without an
            # integer ID a book can't be matched, ignored or remembered as seen (a NULL
            # would get an arbitrary row ID in the gaps table).
            if (not isinstance(book, dict) or not _integer(book.get("id"))
                    or not isinstance(row.get("position"), (int, float))):
                continue
            books.append(CatalogBook(
                id=book["id"],
                title=book.get("title") or "",
                position=float(row["position"]),
                release_date=_date(book.get("release_date")),
                slug=book.get("slug") or "",
            ))
        series = rows[0]
        return {
            "name": series.get("name") or "",
            "slug": series.get("slug") or "",
            "author": ((series.get("author") or {}).get("name") or ""),
            "books": books,
        }


def book_url(slug):
    """Hardcover page for a book, or "" without a slug."""
    return f"{SITE}/books/{slug}" if slug else ""


def series_url(slug):
    """Hardcover page for a series, or "" without a slug."""
    return f"{SITE}/series/{slug}" if slug else ""
