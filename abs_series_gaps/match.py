"""Resolve an ABS series to a Hardcover series and diff the two."""

import re
from collections import Counter
from dataclasses import dataclass

from .text import normalize, series_key, title_key


@dataclass
class Match:
    """Outcome of resolving a series. `confident` gates gap reporting."""

    series_id: int
    confident: bool
    how: str
    owned_ids: frozenset = frozenset()


def _identifier_match(series, client):
    """Vote for a series using the ASIN/ISBN of owned books.

    Returns (series_id or None, confident, owned Hardcover book IDs).
    """
    asins = sorted({b.asin for b in series.books if b.asin})
    isbns = sorted({b.isbn for b in series.books if b.isbn})
    editions = client.editions(asins, isbns)

    owned_ids, names, voters = set(), {}, {}
    for edition in editions:
        book = edition["book"]
        if not isinstance(book.get("id"), int):
            continue
        owned_ids.add(book["id"])
        for entry in book.get("book_series") or []:
            found = entry.get("series") if isinstance(entry, dict) else None
            series_id = isinstance(found, dict) and (found.get("canonical_id") or found.get("id"))
            if not isinstance(series_id, int):
                continue
            names.setdefault(series_id, found.get("name") or "")
            voters.setdefault(series_id, set()).add(book["id"])
    if not voters:
        return None, False, frozenset(owned_ids)

    wanted = series_key(series.name)
    votes = Counter({sid: len(ids) for sid, ids in voters.items()})
    # Prefer a matching name, then the most owned books.
    best = max(votes, key=lambda sid: (series_key(names[sid]) == wanted, votes[sid], -sid))
    confident = series_key(names[best]) == wanted
    return best, confident, frozenset(owned_ids)


def _same_author(name, author):
    return bool(name and author) and normalize(name) == normalize(author)


def resolve(series, client, pinned=None):
    """Find the Hardcover series: pin, identifiers, exact name, then search."""
    by_id, confident, owned_ids = _identifier_match(series, client)
    if pinned:
        return Match(pinned, True, "pinned", owned_ids)
    if by_id and confident:
        return Match(by_id, True, "identifier", owned_ids)

    rows = client.series_by_name(series.name)
    for row in rows:
        if _same_author((row.get("author") or {}).get("name"), series.author):
            return Match(row["id"], True, "name+author", owned_ids)

    docs = client.search_series(series.name)
    for doc in docs:
        if series_key(doc.get("name")) == series_key(series.name) and _same_author(
            doc.get("author_name"), series.author
        ):
            return Match(int(doc["id"]), True, "search", owned_ids)

    # Everything below is a guess and is only reported for manual review.
    guess = by_id or (rows[0]["id"] if rows else None) or (int(docs[0]["id"]) if docs else None)
    return Match(guess, False, "guess", owned_ids) if guess else None


def owned_positions(series):
    """Numbers covered by owned sequences; "1-3" covers 1, 2 and 3."""
    positions = set()
    for book in series.books:
        text = book.sequence.strip()
        span = re.fullmatch(r"(\d+)\s*-\s*(\d+)", text)
        if span and 0 <= int(span[2]) - int(span[1]) <= 100:
            positions.update(float(n) for n in range(int(span[1]), int(span[2]) + 1))
        else:
            try:
                positions.add(float(text))
            except ValueError:
                pass
    return positions


def find_missing(series, catalog, owned_ids, today, include_fractional=False):
    """Split unowned catalog entries into (released, upcoming)."""
    positions = owned_positions(series)
    # A key equal to the series name ("Series: Subtitle") would hide every such title.
    titles = {title_key(b.title) for b in series.books} - {"", series_key(series.name)}
    released, upcoming = [], []
    for book in catalog:
        if not include_fractional and (book.position < 1 or book.position != int(book.position)):
            continue
        if book.id in owned_ids or book.position in positions or title_key(book.title) in titles:
            continue
        if book.release_date and book.release_date <= today:
            released.append(book)
        elif book.release_date:
            upcoming.append(book)
        # No release date usually means a placeholder or announced title: skip.
    return released, upcoming
