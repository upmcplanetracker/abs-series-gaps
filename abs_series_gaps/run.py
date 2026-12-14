"""One pass over every series, producing report lines."""

import dataclasses
import json

from .hardcover import book_url, series_url
from .http import ApiError
from .match import Match, collection_book, find_missing, resolve
from .models import CatalogBook
from .text import normalize

# Errors that are about the credentials or quota, not the series: stop the run.
FATAL_STATUS = (401, 403, 429)
# This many failed lookups in a row means the service is down or has changed:
# stop instead of spending quota on every remaining series.
MAX_FAILURES_IN_A_ROW = 5
# Bad data for one series must not abort the run, or every retry stops there.
DATA_ERRORS = (KeyError, TypeError, ValueError, AttributeError, IndexError)
# Owned titles listed per series; the rest are counted.
SHOWN_TITLES = 4

LEGEND = ("Tags: [MISSING] released, not in your library ([MISSING] ... NEW = first seen this run); "
          "[SOON] announced; [CHECK] needs a decision from you; [ERROR] lookup failed")


@dataclasses.dataclass
class Found:
    """What Hardcover says about one series."""

    match: Match
    name: str
    slug: str
    author: str
    books: list


def _setting(table, series):
    """Value for this series in a name-keyed setting (PINS), by cleaned or ABS name."""
    for name in (series.name, *sorted(series.abs_names)):
        if normalize(name) in table:
            return table[normalize(name)]
    return None


def _ignored(config, series):
    return any(normalize(n) in config.ignore_series for n in (series.name, *series.abs_names))


def _lookup(series, config, client, store):
    """Cached resolve + catalog fetch, or None. The key covers everything matching depends on."""
    pin = _setting(config.pins, series)
    key = json.dumps([series.name, pin, sorted([b.asin, b.isbn, b.author] for b in series.books)])

    def produce():
        match = resolve(series, client, pin)
        if match is None:
            return None
        found = client.series_books(match.series_id)
        if found is None:
            return None
        return {
            "id": match.series_id, "confident": match.confident, "how": match.how,
            "owned_ids": sorted(match.owned_ids), "name": found["name"], "slug": found["slug"],
            "author": found["author"], "books": [dataclasses.asdict(b) for b in found["books"]],
        }

    def decode(data):
        """Cached dict -> Found; raises on an unexpected shape."""
        if data is None:
            return None
        match = Match(data["id"], data["confident"], data["how"], frozenset(data["owned_ids"]))
        return Found(match, data["name"], data["slug"], data["author"],
                     [CatalogBook(**b) for b in data["books"]])

    return store.cached(key, produce, decode)


def _have(series):
    """ "have: #1 Title, #2 Title, … (+N more)" in series order."""
    def order(book):
        try:
            return (0, float(book.sequence), book.title)
        except ValueError:
            return (1, 0.0, book.title)

    books = sorted(series.books, key=order)
    shown = [f"#{b.sequence} {b.title}" if b.sequence else b.title for b in books[:SHOWN_TITLES]]
    more = f" (+{len(books) - SHOWN_TITLES} more)" if len(books) > SHOWN_TITLES else ""
    return f"   have: {', '.join(shown)}{more}" if shown else "   have: nothing listed"


def _book_line(tag, book, suffix=""):
    date = f" ({book.release_date})" if book.release_date else ""
    link = book_url(book.slug)
    # The [id] is what IGNORE_BOOKS takes.
    return f"   {tag:<9} #{book.position:g} {book.title}{date} [{book.id}]{suffix}{'  ' + link if link else ''}"


class Report:
    """Collects one block per series that needs attention."""

    def __init__(self, emit):
        self.emit = emit

    def block(self, series, lines, found=None):
        author = series.author or (found.author if found else "")
        self.emit("")
        self.emit(f"== {series.name}{' · ' + author if author else ''}")
        other = sorted(n for n in series.abs_names if n != series.name)
        if other:
            self.emit(f"   in ABS as: {'; '.join(other)}")
        self.emit(_have(series))
        if found and found.match.confident and series_url(found.slug):
            self.emit(f"   Hardcover: {found.name}  {series_url(found.slug)}")
        for line in lines:
            self.emit(line)


def run(series_list, config, client, store, today, emit):
    """Check every series and emit results. Returns the number of failed series.

    Raises ApiError when the run cannot be trusted: bad credentials, exhausted
    quota, too many failures in a row, or no lookup succeeding at all. The
    caller then keeps the previous report and records nothing.
    """
    report = Report(emit)
    emit(LEGEND)
    checked = complete = with_missing = missing = soon = review = failed = in_a_row = 0
    for series in series_list:
        if _ignored(config, series):
            continue
        checked += 1
        try:
            found = _lookup(series, config, client, store)
        except ApiError as err:
            if err.status in FATAL_STATUS:
                raise
            problem = str(err)
        except DATA_ERRORS as err:
            problem = f"unexpected data ({type(err).__name__}: {err})"
        else:
            problem = None
        if problem:
            failed += 1
            in_a_row += 1
            report.block(series, [f"   [ERROR]   lookup failed: {problem}"])
            if in_a_row >= MAX_FAILURES_IN_A_ROW:
                raise ApiError(f"stopping: {in_a_row} lookups in a row failed")
            continue
        in_a_row = 0

        if found is None or not found.books:
            review += 1
            report.block(series, [
                "   [CHECK]   not found on Hardcover",
                f"             to hide it, add to IGNORE_SERIES: {series.name}",
            ])
            continue
        if not found.match.confident:
            review += 1
            by = f" by {found.author}" if found.author else ""
            link = series_url(found.slug)
            report.block(series, [
                f"   [CHECK]   unsure match: Hardcover \"{found.name}\"{by}{'  ' + link if link else ''}",
                f"             if right, add to PINS: {series.name}={found.match.series_id}",
                f"             if not, add to IGNORE_SERIES: {series.name}",
            ], found)
            continue

        released, upcoming = find_missing(
            series, found.books, found.match.owned_ids, today, config.include_fractional
        )
        released = [b for b in released if b.id not in config.ignore_books]
        upcoming = [b for b in upcoming if b.id not in config.ignore_books]
        if not config.include_upcoming:
            upcoming = []

        omnibus = collection_book(series, found.books) if released else None
        if omnibus:
            review += 1
            report.block(series, [
                f"   [CHECK]   you have \"{omnibus.title}\" itself; Hardcover splits it into "
                f"{len(found.books)} books, so it is probably a collection",
                f"             to hide it, add to IGNORE_SERIES: {series.name}",
            ], found)
            continue
        if not released and not upcoming:
            complete += 1
            continue

        lines = []
        for book in released:
            new = store.mark_gap(book.id)
            lines.append(_book_line("[MISSING]", book, "  NEW" if new else ""))
        lines += [_book_line("[SOON]", book) for book in upcoming]
        with_missing += bool(released)
        missing += len(released)
        soon += len(upcoming)
        report.block(series, lines, found)

    emit("")
    emit(
        f"Summary: {checked} series, {complete} complete, {missing} missing books in "
        f"{with_missing} series, {soon} coming soon, {review} need review, {failed} failed, "
        f"{client.requests} Hardcover requests"
    )
    if checked and failed == checked:
        raise ApiError("every lookup failed")
    return failed
