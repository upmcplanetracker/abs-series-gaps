"""Resolve an ABS series to a Hardcover series and diff the two."""

import re
from collections import Counter
from dataclasses import dataclass

from .models import Series
from .text import normalize, series_key, title_key, title_parts, words_within


@dataclass
class Match:
    """Outcome of resolving a series. `confident` gates gap reporting."""

    series_id: int
    confident: bool
    how: str
    owned_ids: frozenset = frozenset()
    # The series your identified books are in, when the match came from elsewhere.
    voted: int = None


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


def _same_author(name, series):
    """True if `name` is one of the series' authors (any book, any co-author)."""
    return bool(name) and any(normalize(name) == normalize(a) for a in series.authors)


def _without_suffix(name):
    """ "Bridge Trilogy" -> "Bridge", keeping the original spelling; "" if nothing to strip."""
    short = re.sub(r"(\s+(series|saga|trilogy|sequence|duology|quartet|cycle|novels|books))+\s*$", "",
                   name or "", flags=re.IGNORECASE).strip()
    return short if short and short != (name or "").strip() else ""


def resolve(series, client, pinned=None):
    """Find the Hardcover series: pin, identifiers, exact name, then search.

    Confident: the same name (ignoring words like "Trilogy"), or, with the same
    author, a name whose words contain or are contained in it ("Juveniles" and
    "Heinlein's Juveniles"). A guess is never offered when its author is known
    and differs from the books' author.
    """
    by_id, confident, owned_ids = _identifier_match(series, client)
    if pinned:
        return Match(pinned, True, "pinned", owned_ids)
    if by_id and confident:
        return Match(by_id, True, "identifier", owned_ids)

    rows, docs = [], []
    # The name as given, then without "Trilogy"/"Series" etc. if that differs
    # (Hardcover often has "Bridge" where ABS has "Bridge Trilogy").
    for name in filter(None, (series.name, _without_suffix(series.name))):
        rows += [(row["id"], row.get("name"), (row.get("author") or {}).get("name"))
                 for row in client.series_by_name(name)]
        for series_id, _, author in rows:
            if _same_author(author, series):
                return Match(series_id, True, "name+author", owned_ids, by_id)

        docs += [(int(doc["id"]), doc.get("name"), doc.get("author_name"))
                 for doc in client.search_series(name)]
        for series_id, found, author in docs:
            if series_key(found) == series_key(series.name) and _same_author(author, series):
                return Match(series_id, True, "search", owned_ids, by_id)
        for series_id, found, author in rows + docs:
            if words_within(found, series.name) and _same_author(author, series):
                return Match(series_id, True, "near name+author", owned_ids, by_id)

    # Everything below is a guess and is only reported for manual review.
    def plausible(author):
        return not (author and series.authors) or _same_author(author, series)

    candidates = [sid for sid, _, author in rows + docs if plausible(author)]
    guess = by_id or (candidates[0] if candidates else None)
    return Match(guess, False, "guess", owned_ids) if guess else None


def confirm(match, catalog_ids):
    """Downgrade a name-based match that contains none of your identified books.

    If Hardcover knows some of your books (by ASIN/ISBN) and the series found
    by name has none of them, the name is a coincidence ("The Dune Sequence"):
    report it for review, suggesting the series those books are actually in.
    """
    if not match.confident or match.how in ("pinned", "identifier") or not match.owned_ids:
        return match
    if match.owned_ids & set(catalog_ids):
        return match
    return Match(match.voted or match.series_id, False, "name, none of your books", match.owned_ids)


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


def owned_by_title(series, catalog):
    """IDs of the catalog books whose title an owned book has.

    A subtitle on one side only doesn't count ("Idoru" is "Idoru: A Novel").
    With two different ones, what is before the colon can be the name of a
    franchise ("Star Wars: Heir to the Empire", "Star Wars: Dark Force Rising"),
    and one book would stand for all of them. Such a pair only counts if no
    other book on either side has the name, it isn't the series' own ("Saga:
    Book One"), and the owned book's number doesn't say it is another one.
    """
    name = series_key(series.name)
    owned = [(book, *title_parts(book.title)) for book in series.books]
    listed = [(book, *title_parts(book.title)) for book in catalog]
    found = set()
    for book, title, subtitle in owned:
        if not title:
            continue
        same = [(b.id, s) for b, t, s in listed if t == title]
        if subtitle and (exact := {i for i, s in same if s == subtitle}):
            found |= exact
            continue
        if subtitle and series_key(title) == name:
            continue
        close = {i for i, s in same if not s or not subtitle}
        if len(close) > 1 and series_key(title) == name:
            # "Saga" is not every "Saga: Volume N".
            close = {i for i, s in same if not s}
        if close or not subtitle:
            found |= close
            continue
        shared = len({s for _, t, s in owned if t == title}) > 1
        if len(same) != 1 or shared:
            continue
        numbers = owned_positions(Series(series.name, [book]))
        if not any(b.position in numbers and b.id != same[0][0] for b in catalog):
            found.add(same[0][0])
    return found


def collection_book(series, catalog):
    """An owned book named like the series that no catalog entry matches, or None.

    That is usually the omnibus itself ("Four Past Midnight"), so every entry
    of the series would otherwise be reported as missing.
    """
    name = series_key(series.name)
    listed = {title_key(b.title) for b in catalog}
    for book in series.books:
        if series_key(title_key(book.title)) == name and title_key(book.title) not in listed:
            return book
    return None


def _counts(book, include_fractional):
    """False for prequels (#0) and novellas (#1.5) unless they are included."""
    return include_fractional or (book.position >= 1 and book.position == int(book.position))


def find_missing(series, catalog, owned_ids, today, include_fractional=False):
    """Split unowned catalog entries into (released, upcoming)."""
    positions = owned_positions(series)
    titled = owned_by_title(series, catalog)
    released, upcoming = [], []
    for book in catalog:
        if not _counts(book, include_fractional):
            continue
        if book.id in owned_ids or book.position in positions or book.id in titled:
            continue
        if book.release_date and book.release_date <= today:
            released.append(book)
        elif book.release_date:
            upcoming.append(book)
        # No release date usually means a placeholder or announced title: skip.
    return released, upcoming


def find_format_gaps(series, catalog, owned_ids, wanted, include_fractional=False):
    """[(catalog book, formats owned, formats lacking)] for books owned, but not in every `wanted` format.

    A copy is recognized by its number or title. If the catalog book is owned by
    ID and some copy in the lacking format fits no number or title, that copy
    may be the one, so nothing is reported.
    """
    owned, unplaced = {}, set()
    for kind in sorted({f for b in series.books for f in b.formats} | wanted):
        copies = [b for b in series.books if kind in b.formats]
        found = set()
        for copy in copies:
            alone = Series(series.name, [copy])
            positions = owned_positions(alone)
            hits = {b.id for b in catalog if b.position in positions} | owned_by_title(alone, catalog)
            found |= hits
            if not hits:
                unplaced.add(kind)
        owned[kind] = found
    gaps = []
    for book in catalog:
        have = {kind for kind, ids in owned.items() if book.id in ids}
        lacking = {kind for kind in wanted - have if not (book.id in owned_ids and kind in unplaced)}
        if have and lacking and _counts(book, include_fractional):
            gaps.append((book, have, lacking))
    return gaps
