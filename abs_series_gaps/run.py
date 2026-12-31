"""One pass over every series, producing report lines."""

import dataclasses
import datetime
import json
import re
import time

from . import authors as authors_module
from .config import list_line
from .hardcover import book_url, series_url
from .http import ApiError
from .match import Match, collection_book, confirm, find_format_gaps, find_missing, resolve
from .models import CatalogBook
from .text import as_text, normalize, series_key, title_parts

# Errors that are about the credentials or quota, not the series: stop the run.
FATAL_STATUS = (401, 403, 429)
# This many failed lookups in a row means the service is down or has changed:
# stop instead of spending quota on every remaining series.
MAX_FAILURES_IN_A_ROW = 5
# Bad data for one series must not abort the run, or every retry stops there.
DATA_ERRORS = (KeyError, TypeError, ValueError, AttributeError, IndexError, OverflowError)
# Owned titles listed per series; the rest are counted.
SHOWN_TITLES = 4
# Unmatched list entries named per list; the rest are counted.
SHOWN_UNMATCHED = 10
# A progress line every this many series when nothing else was printed.
PROGRESS_EVERY = 10


def _duration(seconds):
    """0:41, 12:05, 1:02:05."""
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    return f"{hours}:{rest // 60:02}:{rest % 60:02}" if hours else f"{rest // 60}:{rest % 60:02}"


def _left(seconds):
    minutes = round(seconds / 60)
    if minutes < 1:
        return "under a minute left"
    if minutes < 60:
        return f"{minutes} min left"
    return f"{minutes // 60} h {minutes % 60} min left"


class Progress:
    """Position, elapsed time and ETA ("12/287 · 0:41 elapsed · ETA 15:31, 9 min left").

    The ETA assumes the remaining series take as long on average as those so
    far; cached series are fast, so it settles once the uncached ones start.
    """

    def __init__(self, total, clock=time.monotonic, now=time.time):
        self.total, self._clock, self._now = total, clock, now
        self._start = clock()

    def at(self, done):
        elapsed = self._clock() - self._start
        text = f"{done}/{self.total} · {_duration(elapsed)} elapsed"
        if 0 < done < self.total:
            remaining = elapsed / done * (self.total - done)
            finish = datetime.datetime.fromtimestamp(self._now() + remaining).strftime("%H:%M")
            text += f" · ETA {finish}, {_left(remaining)}"
        return text

LEGEND = ("Tags: [MISSING] released, not in your library ([MISSING] ... NEW = first seen this run); "
          "[SOON] announced; [FORMAT] owned, but not in a format you want; "
          "[CHECK] needs a decision from you; [ERROR] lookup failed; [AUTHOR] new, by an author you have. "
          "Lists: ignore-series.txt, ignore-books.txt, pins.txt in the config folder")


@dataclasses.dataclass
class Outcome:
    """What a run found, for notifications: book dicts and the summary numbers."""

    books: list = dataclasses.field(default_factory=list)
    summary: str = ""
    counts: dict = dataclasses.field(default_factory=dict)

    def add(self, series, book, kind, new=False, **extra):
        self.books.append({
            "kind": kind, "new": new, "series": series.name, "author": series.author,
            "position": book.position, "title": book.title, "release_date": book.release_date or "",
            "hardcover_id": book.id, "url": book_url(book.slug) or "", **extra,
        })

    def add_by_author(self, book, new):
        """A book from authors.find; its series is one you don't have."""
        series, position = book["series"][0] if book["series"] else ("", None)
        self.books.append({
            "kind": "author", "new": new, "series": series, "author": book["author"],
            "position": position, "title": book["title"], "release_date": book["release_date"],
            "hardcover_id": book["id"], "url": book_url(book["slug"]) or "",
        })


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
    for name in (series.name, *sorted(series.raw_names)):
        if normalize(name) in table:
            return table[normalize(name)]
    return None


def _ignored(config, series):
    return any(normalize(n) in config.ignore_series for n in (series.name, *series.raw_names))


def _unmatched(config, series_list):
    """Warning lines for list entries that name no series of this run: a typo has no effect otherwise."""
    present = {normalize(name) for series in series_list for name in (series.name, *series.raw_names)}
    lines = []
    for source, names in config.typed.items():
        unused = [typed for name, typed in names.items() if name not in present]
        if unused:
            shown = ", ".join(f'"{name}"' for name in unused[:SHOWN_UNMATCHED])
            more = f" (+{len(unused) - SHOWN_UNMATCHED} more)" if len(unused) > SHOWN_UNMATCHED else ""
            lines.append(f"warning: {source}: no such series in your library: {shown}{more}")
    return lines


def _cache_key(series, config):
    """Covers everything matching depends on."""
    pin = _setting(config.pins, series)
    return json.dumps([series.name, pin, sorted([b.asin, b.isbn, b.author] for b in series.books)])


def _decode(data):
    """Cached dict -> Found; raises on an unexpected shape."""
    if data is None:
        return None
    match = Match(data["id"], data["confident"], data["how"], frozenset(data["owned_ids"]))
    # as_text: entries cached before 0.6.3 hold the text as it came.
    books = [CatalogBook(**{**b, "title": as_text(b["title"]), "slug": as_text(b["slug"])}) for b in data["books"]]
    return Found(match, as_text(data["name"]), as_text(data["slug"]), as_text(data["author"]), books)


def _lookup(series, config, client, store):
    """Cached resolve + catalog fetch, or None."""
    pin = _setting(config.pins, series)

    def produce():
        match = resolve(series, client, pin)
        if match is None:
            return None
        found = client.series_books(match.series_id)
        if found is None:
            return None
        # A name match that holds none of your identified books is a coincidence: review it.
        checked = confirm(match, [b.id for b in found["books"]])
        if checked.series_id != match.series_id:
            found = client.series_books(checked.series_id)
            if found is None:
                return None
        match = checked
        return {
            "id": match.series_id, "confident": match.confident, "how": match.how,
            "owned_ids": sorted(match.owned_ids), "name": found["name"], "slug": found["slug"],
            "author": found["author"], "books": [dataclasses.asdict(b) for b in found["books"]],
        }

    return store.cached(_cache_key(series, config), produce, _decode)


def _where_label(where, show_formats, show_sources):
    """ "(ABS audio + Calibre ebook)", "(audio+ebook)" or "" for one title's copies."""
    if not show_sources:
        # One source shown: the formats of every copy together.
        where = {"": set().union(*where.values())}
    parts = []
    for source in sorted(where):
        bits = [source] if show_sources and source else []
        if show_formats and where[source]:
            bits.append("+".join(sorted(where[source])))
        if bits and " ".join(bits) not in parts:
            parts.append(" ".join(bits))
    return f" ({' + '.join(parts)})" if parts else ""


def _have(series, show_formats=False, show_sources=False):
    """ "have: #1 Title, #2 Title, … (+N more)" in series order.

    When the run mixes formats or sources, the line says what you have and where:
    once as "have (ABS audio): ..." when every title is the same, otherwise after
    each title, e.g. "(audio+ebook)" or "(ABS audio + Calibre ebook)".
    """
    def order(book):
        try:
            return (0, float(book.sequence), book.title)
        except ValueError:
            return (1, 0.0, book.title)

    # Items with the same number and title (a book split into parts) are shown once, ×N.
    # The audiobook in ABS and the ebook in Calibre are one title; parts are counted per copy kind.
    counts, wheres = {}, {}
    for book in sorted(series.books, key=order):
        label = f"#{book.sequence} {book.title}" if book.sequence else book.title
        per_kind = counts.setdefault(label, {})
        for kind in book.formats or {""}:
            per_kind[(book.source, kind)] = per_kind.get((book.source, kind), 0) + 1
        wheres.setdefault(label, {}).setdefault(book.source, set()).update(book.formats)
    tags = {label: _where_label(wheres[label], show_formats, show_sources) for label in counts}
    # Every title the same kind: say it once, "have (ABS audio): ...", not after each title.
    shared = next(iter(tags.values())) if len(set(tags.values())) == 1 else ""
    labels = []
    for label, per_kind in counts.items():
        n = max(per_kind.values())
        tag = "" if shared else tags[label]
        labels.append(f"{label}{tag} ×{n}" if n > 1 else f"{label}{tag}")
    shown = labels[:SHOWN_TITLES]
    more = f" (+{len(labels) - SHOWN_TITLES} more)" if len(labels) > SHOWN_TITLES else ""
    return f"   have{shared}: {', '.join(shown)}{more}" if shown else "   have: nothing listed"


# "Part 2", "Disc One", "3": a subtitle that numbers a piece of a book instead of naming a book.
_PIECE = re.compile(r"(part|pt|disc|disk|cd|vol|volume|side|tape|section|chapters?)\b|\d+$")


def _split_book(series):
    """The one title shared by all of several items, or None.

    That is one book split into parts in ABS (or a title field holding a
    narrator), not a series; looking it up would only produce noise. Subtitles
    that name different books ("Star Wars: Heir to the Empire", "Star Wars:
    Dark Force Rising") make it a series again.
    """
    titles = [title_parts(b.title) for b in series.books]
    names = {subtitle for _, subtitle in titles if subtitle and not _PIECE.match(subtitle)}
    one = len(series.books) > 1 and len({title for title, _ in titles}) == 1 and len(names) < 2
    return series.books[0].title if one else None


def _book_line(tag, book, suffix=""):
    date = f" ({book.release_date})" if book.release_date else ""
    link = book_url(book.slug)
    # The [id] is what IGNORE_BOOKS takes.
    return f"   {tag:<9} #{book.position:g} {book.title}{date} [{book.id}]{suffix}{'  ' + link if link else ''}"


def _author_line(book, new):
    series, position = book["series"][0] if book["series"] else ("", None)
    number = f" #{position:g}" if position is not None else ""
    where = f" ({series}{number})" if series else ""
    link = book_url(book["slug"])
    return (f"   {'[AUTHOR]':<9} {book['title']}{where} · {book['author']} ({book['release_date']}) [{book['id']}]"
            f"{'  NEW' if new else ''}{'  ' + link if link else ''}")


def _by_authors(followed, config, client, store, today, series_list, reported, emit, outcome):
    """The [AUTHOR] part of the report; returns the number of books.

    An extra: a failed lookup is said in the report and never costs the run.
    """
    try:
        books, problem = authors_module.find(followed, config, client, store, today, series_list, reported)
    except DATA_ERRORS as err:
        books, problem = [], f"unexpected data ({type(err).__name__}: {err})"
    if not books and not problem:
        store.mark_author_books([])
        return 0
    least = config.new_by_authors
    emit("")
    emit(f"== New by authors you have   ({len(followed.names)} with at least {least} "
         f"title{'s' * (least != 1)}; last {authors_module.RECENT_DAYS} days and announced)")
    if problem:
        emit(f"   [ERROR]   lookup failed: {problem}")
        if books:
            emit("             below: what is known from before")
        # Not recorded: books that this run could not see would never be NEW.
        new = set()
    else:
        new = store.mark_author_books([book["id"] for book in books])
    for book in books:
        emit(_author_line(book, book["id"] in new))
        if outcome is not None:
            outcome.add_by_author(book, book["id"] in new)
    return len(books)


def _hide(series):
    return f"add this line to ignore-series.txt: {list_line(series.name)}"


def _pin_hint(series, series_id):
    return f"add this line to pins.txt: {list_line(series.name)} = {series_id}"


@dataclasses.dataclass
class Check:
    """A [CHECK] block, kept for --review: what was shown and the suggested pin, if any."""

    series: str
    lines: list
    suggest: int = None


class Report:
    """Collects one block per series that needs attention."""

    def __init__(self, emit, checks=None):
        self.emit = emit
        self.checks = checks
        self.position = None  # callable set by run() for each series
        self.blocks = 0
        self.show_formats = False  # set by run() when the library mixes audio and ebooks
        self.show_sources = False  # set by run() when both ABS and Calibre are read

    def block(self, series, lines, found=None):
        """Emit one series block; returns its lines."""
        author = series.author or (found.author if found else "")
        where = f"   [{self.position()}]" if self.position else ""
        out = ["", f"== {series.name}{' · ' + author if author else ''}{where}"]
        self.blocks += 1
        other = sorted(n for n in series.raw_names if n != series.name)
        if other:
            out.append(f"   in your library as: {'; '.join(other)}")
        out.append(_have(series, self.show_formats, self.show_sources))
        if found and found.match.confident and series_url(found.slug):
            out.append(f"   Hardcover: {found.name}  {series_url(found.slug)}")
        out += lines
        for line in out:
            self.emit(line)
        return out

    def check(self, series, lines, found=None, suggest=None):
        """A [CHECK] block; also queued for --review when a list was given."""
        out = self.block(series, lines, found)
        if self.checks is not None:
            # The hint lines ("add this line to ...") are what review does for you;
            # the run position means nothing during review.
            out[1] = out[1].split("   [", 1)[0]
            shown = [line for line in out[1:] if not line.startswith("             ")]
            self.checks.append(Check(series.name, shown, suggest))


def run(series_list, config, client, store, today, emit, checks=None, progress=None, beat=None,
        clock=time.monotonic, outcome=None, followed=None):
    """Check every series and emit results. Returns the number of failed series.

    Raises ApiError when the run cannot be trusted: bad credentials, exhausted
    quota, too many failures in a row, or no lookup succeeding at all. The
    caller then keeps the previous report and records nothing.

    `progress` gets a log-only line every PROGRESS_EVERY series that printed
    nothing; series blocks carry the same position in their header. `beat` runs
    before each series (the health file). `outcome` (an Outcome) collects the
    missing and upcoming books and the summary for notifications. `followed`
    (an authors.Followed) adds new books by those authors.
    """
    report = Report(emit, checks)
    reported = set()
    emit(LEGEND)
    todo = [s for s in series_list if not _ignored(config, s)]
    report.show_formats = len({f for s in todo for b in s.books for f in b.formats}) > 1
    report.show_sources = len({b.source for s in todo for b in s.books if b.source}) > 1
    tracker = Progress(len(todo), clock)
    checked = complete = with_missing = missing = soon = formats = review = failed = in_a_row = 0
    # Failures since Hardcover last answered; in_a_row starts over at every cached series.
    unanswered = 0
    for series in todo:
        if beat:
            beat()
        checked += 1
        blocks = report.blocks
        # Evaluated when a block is printed, so elapsed includes this series' lookup.
        report.position = lambda n=checked: tracker.at(n)
        try:
            shared = _split_book(series)
            if shared:
                review += 1
                report.check(series, [
                    f"   [CHECK]   all {len(series.books)} items are titled \"{shared}\": one book in parts, "
                    "or a wrong title in ABS, not a series",
                    f"             fix the series or titles in ABS, or {_hide(series)}",
                ])
                continue
            requests = client.requests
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
            # Leads the block of a series whose lookup failed but whose last result is still there.
            note = []
            if problem:
                failed += 1
                in_a_row += 1
                unanswered += 1
                # Without it, the missing books of this series would drop out of the report.
                last, at = store.last_good(_cache_key(series, config), _decode) or (None, 0)
                error = f"   [ERROR]   lookup failed: {problem}"
                if last is None:
                    store.lookup_failed(series_key(series.name))
                if last is None or in_a_row >= MAX_FAILURES_IN_A_ROW:
                    report.block(series, [error])
                if in_a_row >= MAX_FAILURES_IN_A_ROW:
                    raise ApiError(f"stopping: {in_a_row} lookups in a row failed")
                if unanswered >= MAX_FAILURES_IN_A_ROW:
                    # Cached series in between: an outage, or a few series that always fail?
                    # The second must not stop every run.
                    try:
                        client.ping()
                    except ApiError as err:
                        raise ApiError(f"stopping: {unanswered} lookups in a row failed; {err}", err.status) from None
                    unanswered = 0
                if last is None:
                    continue
                found = last
                note = [error, f"             below: the last result, from {datetime.date.fromtimestamp(at)}"]
            else:
                in_a_row = 0
                if client.requests > requests:
                    unanswered = 0
            known = store.lookup_worked(series_key(series.name))

            if found is None:
                review += 1
                report.check(series, [
                    "   [CHECK]   no series by this name and author on Hardcover (a standalone book?)",
                    f"             to hide it, {_hide(series)}",
                ])
                continue
            if not found.books:
                review += 1
                link = series_url(found.slug)
                report.check(series, note + [
                    f"   [CHECK]   Hardcover series \"{found.name or found.match.series_id}\" numbers none of "
                    f"its books, so gaps can't be checked{'  ' + link if link else ''}",
                    f"             to hide it, {_hide(series)}",
                    f"             if it is the wrong series, find the right one and {_pin_hint(series, 'ID')}",
                ], found)
                continue
            if not found.match.confident:
                review += 1
                by = f" by {found.author}" if found.author else ""
                link = series_url(found.slug)
                report.check(series, note + [
                    f"   [CHECK]   unsure match: Hardcover \"{found.name}\"{by}{'  ' + link if link else ''}",
                    f"             if right, {_pin_hint(series, found.match.series_id)}",
                    f"             if not, {_hide(series)}",
                ], found, suggest=found.match.series_id)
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
                report.check(series, note + [
                    f"   [CHECK]   you have \"{omnibus.title}\" itself; Hardcover splits it into "
                    f"{len(found.books)} books, so it is probably a collection",
                    f"             to hide it, {_hide(series)}",
                ], found)
                continue
            other_format = [gap for gap in find_format_gaps(
                series, found.books, found.match.owned_ids, config.want_formats, config.include_fractional)
                if gap[0].id not in config.ignore_books] if config.want_formats else []
            # A series with every book in some format is complete, whatever formats are lacking.
            complete += not released and not upcoming and not note
            if not released and not upcoming and not other_format:
                if note:
                    report.block(series, [error, f"             nothing missing in the last result, from "
                                                 f"{datetime.date.fromtimestamp(at)}"], found)
                continue

            lines = note
            reported |= {book.id for book in released + upcoming}
            for book in released:
                new = store.mark_gap(book.id) and not known
                lines.append(_book_line("[MISSING]", book, "  NEW" if new else ""))
                if outcome is not None:
                    outcome.add(series, book, "missing", new)
            lines += [_book_line("[SOON]", book) for book in upcoming]
            if outcome is not None:
                for book in upcoming:
                    outcome.add(series, book, "soon")
            for book, have, lacking in other_format:
                have, lacking = sorted(have), sorted(lacking)
                lines.append(_book_line("[FORMAT]", book, f"  no {' or '.join(lacking)}, have {' and '.join(have)}"))
                if outcome is not None:
                    outcome.add(series, book, "format", have=have, lacking=lacking)
            formats += len(other_format)
            with_missing += bool(released)
            missing += len(released)
            soon += len(upcoming)
            report.block(series, lines, found)

        finally:
            # Nothing printed for this series: a log-only progress line every PROGRESS_EVERY.
            if progress and checked % PROGRESS_EVERY == 0 and report.blocks == blocks:
                progress(f"-- {tracker.at(checked)}")

    by_authors = 0
    if followed and not (checked and failed == checked):
        if beat:
            beat()
        by_authors = _by_authors(followed, config, client, store, today, series_list, reported, emit, outcome)
    emit("")
    for line in _unmatched(config, series_list):
        emit(line)
    summary = (
        f"Summary: {checked} series, {complete} complete, {missing} missing books in "
        f"{with_missing} series, {soon} coming soon, "
        + (f"{formats} lacking a format, " if config.want_formats else "")
        + (f"{by_authors} new by your authors, " if followed else "") +
        f"{review} need review, {failed} failed, "
        f"{client.requests} Hardcover requests"
    )
    emit(summary)
    if outcome is not None:
        outcome.summary = summary
        outcome.counts = {"series": checked, "complete": complete, "missing": missing,
                          "series_with_missing": with_missing, "soon": soon, "lacking_format": formats,
                          "review": review, "failed": failed, "by_authors": by_authors}
    if checked and failed == checked:
        raise ApiError("every lookup failed")
    return failed
