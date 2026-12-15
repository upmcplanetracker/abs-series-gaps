"""Read series and owned books from Audiobookshelf (read-only)."""

import re
import sys
from typing import NamedTuple

from .http import expect, request_json
from .models import OwnedBook, Series
from .text import clean_series_name, clean_title, series_key

PAGE_SIZE = 100


def _warn(message):
    print(f"warning: {message}", file=sys.stderr, flush=True)


def sequence_from(series_name_field, series_name):
    """Extract this series' sequence from ABS's "A #1, B #2" seriesName string."""
    match = re.search(rf"(?:^|, ){re.escape(series_name)} #([^,]+)", series_name_field or "")
    return match.group(1).strip() if match else ""


def to_owned(item, series_name):
    """Convert a minified ABS library item into an OwnedBook."""
    meta = (item.get("media") or {}).get("metadata") or {}
    author = meta.get("authorName") or ""
    # Folder-style titles ("Bridge, Book 2 - Idoru") lose their prefix; its number
    # is used when ABS has no sequence.
    title, number = clean_title(meta.get("title") or "", author.split(",")[0].strip())
    return OwnedBook(
        title=title,
        sequence=sequence_from(meta.get("seriesName"), series_name) or number,
        asin=(meta.get("asin") or "").strip().upper(),
        isbn=re.sub(r"[^0-9Xx]", "", meta.get("isbn") or "").upper(),
        author=author,
        formats=formats(item.get("media") or {}),
        source="ABS",
    )


def formats(media):
    """{"audio", "ebook"} present in a minified ABS book (ABS can hold either or both)."""
    found = set()
    if any(isinstance(media.get(k), int) and media[k] > 0 for k in ("numAudioFiles", "numTracks")):
        found.add("audio")
    if media.get("ebookFormat") or media.get("ebookFile"):
        found.add("ebook")
    return frozenset(found)


def _library_series(base_url, token, lib, get, warn):
    """Every series in one library, each once.

    Without `sort`, ABS pages with LIMIT/OFFSET and no ORDER BY, so pages can
    overlap or skip series. `addedAt` gives a stable order that only grows at
    the end; IDs still guard against a series being returned twice.
    """
    seen, total, page = {}, None, 0
    while True:
        data = expect(get(
            f"{base_url}/api/libraries/{lib['id']}/series"
            f"?limit={PAGE_SIZE}&page={page}&sort=addedAt", token
        ), dict, "ABS series page")
        results = expect(data.get("results"), list, "ABS series results")
        if isinstance(data.get("total"), int):
            total = data["total"]
        before = len(seen)
        for raw in results:
            if isinstance(raw, dict) and raw.get("name"):
                seen.setdefault(raw.get("id") or raw["name"], raw)
        page += 1
        # A short page is the last; a page with nothing new means paging is ignored.
        if len(results) < PAGE_SIZE or len(seen) == before:
            break
        if total is not None and page * PAGE_SIZE >= total:
            break
    if total is not None and len(seen) != total:
        warn(f"library '{lib['name']}' reported {total} series but returned {len(seen)};"
             " it may have changed during the run")
    return seen.values()


class Library(NamedTuple):
    """One ABS library for the startup totals; `items` is None when ABS gave no count."""

    name: str
    media_type: str
    items: int
    checked: bool


def library_inventory(base_url, token, libraries=(), get=request_json):
    """Every ABS library (books and podcasts) with its item count.

    `checked` is False for podcast libraries and book libraries left out by
    LIBRARIES. Counts come from the items endpoint's `total`; limit=1 because
    limit=0 means "no limit" to ABS.
    """
    wanted = {name.casefold() for name in libraries}
    found = expect(expect(get(f"{base_url}/api/libraries", token), dict, "ABS libraries")
                   .get("libraries"), list, "ABS library list")
    out = []
    for lib in found:
        if not (isinstance(lib, dict) and lib.get("id") and lib.get("name")):
            continue
        reply = get(f"{base_url}/api/libraries/{lib['id']}/items?limit=1&page=0&minified=1", token)
        total = reply.get("total") if isinstance(reply, dict) else None
        media = lib.get("mediaType") or "?"
        checked = media == "book" and (not wanted or lib["name"].casefold() in wanted)
        out.append(Library(lib["name"], media, total if isinstance(total, int) else None, checked))
    return out


def fetch_series(base_url, token, libraries=(), get=request_json, warn=_warn):
    """Return all series in book libraries, merged by name across libraries.

    `libraries` optionally restricts the run to these library names.
    """
    wanted = {name.casefold() for name in libraries}
    found = expect(expect(get(f"{base_url}/api/libraries", token), dict, "ABS libraries")
                   .get("libraries"), list, "ABS library list")
    books = [lib for lib in found if isinstance(lib, dict) and lib.get("mediaType") == "book"
             and lib.get("id") and lib.get("name")]
    if wanted:
        missing = wanted - {lib["name"].casefold() for lib in books}
        if missing:
            raise ValueError(f"no such book library: {', '.join(sorted(missing))}")
        books = [lib for lib in books if lib["name"].casefold() in wanted]

    merged, item_ids = {}, {}
    for lib in books:
        for raw in _library_series(base_url, token, lib, get, warn):
            items = [i for i in raw.get("books") or [] if isinstance(i, dict)]
            # Sequences are parsed against the raw name; matching uses the cleaned one,
            # so "William Gibson-Sprawl[1-3]" and "Sprawl" become one series.
            owned = [to_owned(item, raw["name"]) for item in items]
            author = Series(raw["name"], owned).author
            name = clean_series_name(raw["name"], author)
            # series_key, so "Sprawl" and "Sprawl Trilogy Series" become one series.
            key = series_key(name)
            series = merged.setdefault(key, Series(name))
            series.raw_names.add(raw["name"])
            seen_items = item_ids.setdefault(key, set())
            for item, book in zip(items, owned, strict=True):
                # The same library item listed twice would only add noise.
                item_id = item.get("id")
                if item_id:
                    if item_id in seen_items:
                        continue
                    seen_items.add(item_id)
                series.books.append(book)
    return sorted(merged.values(), key=lambda s: s.name.casefold())
