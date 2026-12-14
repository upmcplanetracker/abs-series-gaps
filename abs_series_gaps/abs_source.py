"""Read series and owned books from Audiobookshelf (read-only)."""

import re

from .http import request_json
from .models import OwnedBook, Series
from .text import normalize

PAGE_SIZE = 100


def sequence_from(series_name_field, series_name):
    """Extract this series' sequence from ABS's "A #1, B #2" seriesName string."""
    match = re.search(rf"(?:^|, ){re.escape(series_name)} #([^,]+)", series_name_field or "")
    return match.group(1).strip() if match else ""


def to_owned(item, series_name):
    """Convert a minified ABS library item into an OwnedBook."""
    meta = item.get("media", {}).get("metadata", {})
    return OwnedBook(
        title=meta.get("title") or "",
        sequence=sequence_from(meta.get("seriesName"), series_name),
        asin=(meta.get("asin") or "").strip().upper(),
        isbn=re.sub(r"[^0-9Xx]", "", meta.get("isbn") or "").upper(),
        author=meta.get("authorName") or "",
    )


def fetch_series(base_url, token, libraries=(), get=request_json):
    """Return all series in book libraries, merged by name across libraries.

    `libraries` optionally restricts the run to these library names.
    """
    wanted = {name.casefold() for name in libraries}
    found = get(f"{base_url}/api/libraries", token)["libraries"]
    books = [lib for lib in found if lib.get("mediaType") == "book"]
    if wanted:
        missing = wanted - {lib["name"].casefold() for lib in books}
        if missing:
            raise ValueError(f"no such book library: {', '.join(sorted(missing))}")
        books = [lib for lib in books if lib["name"].casefold() in wanted]

    merged = {}
    for lib in books:
        page = 0
        while True:
            data = get(
                f"{base_url}/api/libraries/{lib['id']}/series?limit={PAGE_SIZE}&page={page}", token
            )
            for raw in data["results"]:
                series = merged.setdefault(normalize(raw["name"]), Series(raw["name"]))
                series.books.extend(to_owned(item, raw["name"]) for item in raw.get("books", []))
            page += 1
            if not data["results"] or page * PAGE_SIZE >= data.get("total", 0):
                break
    return sorted(merged.values(), key=lambda s: s.name.casefold())
