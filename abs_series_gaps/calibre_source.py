"""Read series and owned books from a Calibre library's metadata.db (read-only)."""

import os
import re
import sqlite3
import urllib.parse
from pathlib import Path

from .models import OwnedBook, Series
from .store import is_busy
from .text import as_text, clean_series_name, clean_title

# File formats Calibre may hold that are audiobooks; everything else counts as an ebook.
# What Audiobookshelf plays, then Audible's own and a few older or rarer ones.
AUDIO = frozenset(
    "M4B MP3 M4A FLAC OPUS OGG OGA MP4 AAC WMA AIFF AIF WAV WEBM WEBMA MKA AWB CAF MPG MPEG "
    "AA AAX AAXC AMR APE M4P WEBA WV".split())
ASIN_TYPES = ("amazon", "asin", "mobi-asin")
BUSY_MS = 10_000


class LibraryMissing(ValueError):
    """No metadata.db at the configured path: a configuration error."""


def database(path):
    """CALIBRE_LIBRARY entry -> path of metadata.db (the folder or the file itself)."""
    path = Path(path)
    return path / "metadata.db" if path.is_dir() else path


def _connect(path, immutable=False):
    # fsencode: a path need not be valid UTF-8.
    uri = f"file:{urllib.parse.quote(os.fsencode(path))}?mode=ro{'&immutable=1' if immutable else ''}"
    db = sqlite3.connect(uri, uri=True, timeout=BUSY_MS / 1000)
    db.execute("PRAGMA query_only = 1")
    # One damaged title must not make the whole library unreadable.
    db.text_factory = lambda raw: raw.decode("utf-8", "replace")
    return db


def _unfinished_write(db_path):
    """Name of a journal or WAL file holding changes not yet in metadata.db, or None.

    Its first bytes are zero when it was only reset after a finished write.
    """
    for suffix in ("-journal", "-wal"):
        extra = db_path.with_name(db_path.name + suffix)
        try:
            with extra.open("rb") as handle:
                if any(handle.read(8)):
                    return extra.name
        except FileNotFoundError:
            continue
    return None


def open_library(path):
    """Read-only connection to metadata.db; raises LibraryMissing or sqlite3.Error.

    A library mounted read-only can stop SQLite from checking for a journal
    left by Calibre; then the file is opened as immutable, which reads it as-is.
    Immutable ignores locks and journals, so it is never used while Calibre is
    writing or after a write that did not finish: that would be a half-saved library.
    """
    db_path = database(path)
    if not db_path.is_file():
        raise LibraryMissing(f"CALIBRE_LIBRARY: no metadata.db at {db_path}")
    db = _connect(db_path)
    try:
        db.execute("SELECT 1 FROM books LIMIT 1").fetchall()
    except sqlite3.OperationalError as err:
        db.close()
        if "no such table" in str(err):
            raise LibraryMissing(f"CALIBRE_LIBRARY: {db_path} is not a Calibre library") from None
        if is_busy(err):
            raise
        if leftover := _unfinished_write(db_path):
            raise sqlite3.OperationalError(
                f"unfinished write ({leftover}); open the library in Calibre once to repair it") from None
        db = _connect(db_path, immutable=True)
        db.execute("SELECT 1 FROM books LIMIT 1").fetchall()
    return db


def _sequence(index):
    """series_index 1.0 -> "1", 2.5 -> "2.5"; "" if missing or not a number (SQLite stores any type)."""
    if isinstance(index, bool) or not isinstance(index, (int, float)):
        return ""
    return f"{index:g}"


def _formats(names):
    return frozenset("audio" if name.upper() in AUDIO else "ebook" for name in names)


def read(path):
    """Every series in one library: [Series], one OwnedBook per Calibre book with a file.

    Books without any file are skipped: such records are often a wishlist.
    """
    db = open_library(path)
    try:
        # One read transaction, so Calibre writing meanwhile cannot give a mixed view.
        db.execute("BEGIN")
        rows = db.execute("""
            SELECT b.id, b.title, b.series_index, s.name
            FROM books b
            JOIN books_series_link l ON l.book = b.id
            JOIN series s ON s.id = l.series
        """).fetchall()
        authors, files, isbns, asins = {}, {}, {}, {}
        for book, name in db.execute("""
            SELECT l.book, a.name FROM books_authors_link l JOIN authors a ON a.id = l.author ORDER BY l.id
        """):
            authors.setdefault(book, []).append(as_text(name).replace("|", ","))
        for book, fmt in db.execute("SELECT book, format FROM data"):
            files.setdefault(book, []).append(fmt or "")
        for book, kind, value in db.execute("SELECT book, type, val FROM identifiers"):
            kind, value = (kind or "").lower(), (value or "").strip()
            if kind == "isbn":
                isbns.setdefault(book, re.sub(r"[^0-9Xx]", "", value).upper())
            elif kind in ASIN_TYPES and re.fullmatch(r"[A-Za-z0-9]{10}", value):
                asins.setdefault(book, value.upper())
        db.execute("COMMIT")
    finally:
        db.close()

    series = {}
    for book_id, title, index, name in rows:
        if not files.get(book_id):
            continue
        name = as_text(name)
        author = ", ".join(authors.get(book_id, []))
        clean, number = clean_title(as_text(title), author.split(",")[0].strip())
        book = OwnedBook(
            title=clean,
            sequence=_sequence(index) or number,
            asin=asins.get(book_id, ""),
            isbn=isbns.get(book_id, ""),
            author=author,
            formats=_formats(files[book_id]),
            source="Calibre",
        )
        entry = series.setdefault(name, Series(name))
        entry.books.append(book)
    result = []
    for name, entry in series.items():
        cleaned = Series(clean_series_name(name, entry.author), entry.books)
        cleaned.raw_names.add(name)
        result.append(cleaned)
    return result


def fetch_titles(path):
    """[(title, [author, ...])] of every book with a file, in a series or not."""
    db = open_library(path)
    try:
        books = {}
        for book, title, author in db.execute("""
            SELECT b.id, b.title, a.name FROM books b
            JOIN books_authors_link l ON l.book = b.id JOIN authors a ON a.id = l.author
            WHERE EXISTS (SELECT 1 FROM data d WHERE d.book = b.id) ORDER BY l.id
        """):
            books.setdefault(book, (as_text(title), []))[1].append(as_text(author).replace("|", ","))
    finally:
        db.close()
    return [(clean_title(title, authors[0])[0], authors) for title, authors in books.values()]


def count_books(path):
    """Books with at least one file, in a series or not: the library's size."""
    db = open_library(path)
    try:
        return db.execute("SELECT count(DISTINCT book) FROM data").fetchone()[0]
    finally:
        db.close()


def summary(path):
    """(books with a file, of those in a series, series) for the startup check."""
    found = read(path)
    return count_books(path), sum(len(s.books) for s in found), len(found)


def fetch_series(paths):
    """All series of these libraries (merged by the caller); raises LibraryMissing if one is gone.

    The caller passes only libraries that were there a moment ago. Skipping one
    here would report every book in it as missing.
    """
    return [series for path in paths for series in read(path)]
