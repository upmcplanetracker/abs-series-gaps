"""Read series and owned books from Audiobookshelf (read-only)."""

import re
import sys
from typing import NamedTuple

from .http import expect, request_json
from .models import OwnedBook, Series, split_authors
from .text import as_text, clean_series_name, clean_title, series_key

PAGE_SIZE = 100


def _warn(message):
    print(f"warning: {message}", file=sys.stderr, flush=True)


def sequence_from(series_name_field, series_name):
    """Extract this series' sequence from ABS's "A #1, B #2" seriesName string."""
    match = re.search(rf"(?:^|, ){re.escape(series_name)} #([^,]+)", series_name_field or "")
    return match.group(1).strip() if match else ""


def to_owned(item, series_name):
    """Convert a minified ABS library item into an OwnedBook."""
    media = item.get("media") if isinstance(item.get("media"), dict) else {}
    meta = media.get("metadata") if isinstance(media.get("metadata"), dict) else {}
    author = as_text(meta.get("authorName"))
    # Folder-style titles ("Bridge, Book 2 - Idoru") lose their prefix; its number
    # is used when ABS has no sequence.
    title, number = clean_title(as_text(meta.get("title")), author.split(",")[0].strip())
    return OwnedBook(
        title=title,
        sequence=sequence_from(as_text(meta.get("seriesName")), series_name) or number,
        asin=as_text(meta.get("asin")).strip().upper(),
        isbn=re.sub(r"[^0-9Xx]", "", as_text(meta.get("isbn"))).upper(),
        author=author,
        formats=formats(media),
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
            if isinstance(raw, dict) and (name := as_text(raw.get("name"))):
                books = raw.get("books") if isinstance(raw.get("books"), list) else []
                seen.setdefault(as_text(raw.get("id")) or name, {"name": name, "books": books})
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


def fetch_titles(base_url, token, libraries=(), get=request_json):
    """[(title, [author, ...])] of every book, in a series or not."""
    wanted = {name.casefold() for name in libraries}
    found = []
    for lib, name in _libraries(base_url, token, get):
        if lib.get("mediaType") != "book" or (wanted and name.casefold() not in wanted):
            continue
        # limit=0 is "no limit" to ABS: one request, so nothing can shift between pages.
        reply = expect(get(f"{base_url}/api/libraries/{lib['id']}/items?limit=0&minified=1", token),
                       dict, "ABS library items")
        for item in expect(reply.get("results"), list, "ABS library items"):
            if isinstance(item, dict):
                book = to_owned(item, "")
                found.append((book.title, split_authors(book.author)))
    return found


class Library(NamedTuple):
    """One ABS library for the startup totals; `items` is None when ABS gave no count."""

    name: str
    media_type: str
    items: int
    checked: bool


def _libraries(base_url, token, get):
    """[(library dict, name)] for every usable entry of the library list."""
    found = expect(expect(get(f"{base_url}/api/libraries", token), dict, "ABS libraries")
                   .get("libraries"), list, "ABS library list")
    return [(lib, as_text(lib.get("name"))) for lib in found
            if isinstance(lib, dict) and lib.get("id") and as_text(lib.get("name"))]


def library_inventory(base_url, token, libraries=(), get=request_json):
    """Every ABS library (books and podcasts) with its item count.

    `checked` is False for podcast libraries and book libraries left out by
    LIBRARIES. Counts come from the items endpoint's `total`; limit=1 because
    limit=0 means "no limit" to ABS.
    """
    wanted = {name.casefold() for name in libraries}
    out = []
    for lib, name in _libraries(base_url, token, get):
        reply = get(f"{base_url}/api/libraries/{lib['id']}/items?limit=1&page=0&minified=1", token)
        total = reply.get("total") if isinstance(reply, dict) else None
        media = lib.get("mediaType") or "?"
        checked = media == "book" and (not wanted or name.casefold() in wanted)
        out.append(Library(name, media, total if isinstance(total, int) else None, checked))
    return out


def fetch_series(base_url, token, libraries=(), get=request_json, warn=_warn):
    """Return all series in book libraries, merged by name across libraries.

    `libraries` optionally restricts the run to these library names.
    """
    wanted = {name.casefold() for name in libraries}
    books = [{"id": lib["id"], "name": name} for lib, name in _libraries(base_url, token, get)
             if lib.get("mediaType") == "book"]
    if wanted:
        missing = wanted - {lib["name"].casefold() for lib in books}
        if missing:
            raise ValueError(f"no such book library: {', '.join(sorted(missing))}")
        books = [lib for lib in books if lib["name"].casefold() in wanted]

    merged, item_ids = {}, {}
    for lib in books:
        for raw in _library_series(base_url, token, lib, get, warn):
            items = [i for i in raw["books"] if isinstance(i, dict)]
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
                item_id = as_text(item.get("id"))
                if item_id:
                    if item_id in seen_items:
                        continue
                    seen_items.add(item_id)
                series.books.append(book)
    return sorted(merged.values(), key=lambda s: s.name.casefold())
