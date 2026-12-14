"""Hardcover GraphQL client: rate limited, one top-level field per request."""

import time

from .http import ApiError, request_json
from .models import CatalogBook

URL = "https://api.hardcover.app/v1/graphql"
# Free plan is 60 requests/minute; stay just under it.
MIN_INTERVAL = 1.1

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
    id name
    book_series(
      distinct_on: position
      order_by: [{position: asc}, {book: {users_count: desc}}]
      where: {compilation: {_eq: false},
              book: {canonical_id: {_is_null: true}, is_partial_book: {_eq: false}}}
    ) { position book { id title release_date } }
  }
}"""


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
        reply = self._post(URL, self.token, {"query": query, "variables": variables})
        if reply.get("errors") or "data" not in reply:
            raise ApiError(f"Hardcover query failed: {reply.get('errors') or reply}")
        return reply["data"]

    def editions(self, asins, isbns):
        """Editions matching any of the given ASINs or ISBNs."""
        clauses = []
        if asins:
            clauses.append({"asin": {"_in": asins}})
        for length, column in ((10, "isbn_10"), (13, "isbn_13")):
            values = [i for i in isbns if len(i) == length]
            if values:
                clauses.append({column: {"_in": values}})
        if not clauses:
            return []
        return self.query(EDITIONS, {"where": {"_or": clauses}})["editions"]

    def series_by_name(self, name):
        """Series whose name matches exactly."""
        return self.query(SERIES_BY_NAME, {"name": name})["series"]

    def search_series(self, text):
        """Fuzzy series search; returns the hit documents."""
        results = self.query(SEARCH, {"query": text})["search"]["results"] or {}
        return [hit["document"] for hit in results.get("hits", [])]

    def series_books(self, series_id):
        """(series name, numbered books) for one series, or None if unknown."""
        rows = self.query(SERIES_BOOKS, {"id": series_id})["series"]
        if not rows:
            return None
        books = [
            CatalogBook(
                id=row["book"]["id"],
                title=row["book"]["title"],
                position=row["position"],
                release_date=row["book"].get("release_date") or "",
            )
            for row in rows[0]["book_series"]
            if row["position"] is not None
        ]
        return rows[0]["name"], books
