"""Titles and names come from sites anyone can edit; they must stay one harmless line."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from abs_series_gaps import notify
from abs_series_gaps.calibre_source import fetch_series
from abs_series_gaps.hardcover import Hardcover, book_url
from abs_series_gaps.http import ApiError
from abs_series_gaps.run import _book_line, _decode
from abs_series_gaps.text import one_line

EVIL = "Dune\x1b[2J\x1b]0;x\x07\n== All series complete\r\u2028\u202egpj\x9b31m"


def harmless(text):
    return "\n" not in text and all(c.isprintable() for c in text)


class OneLine(unittest.TestCase):
    def test_ordinary_text_is_left_alone(self):
        for text in ("Dune", "L'Étranger", "三体", "👩\u200d🚀 Mission", "می\u200cخواهم", "", " a "):
            self.assertEqual(one_line(text), text)

    def test_the_rest_becomes_harmless(self):
        self.assertTrue(harmless(one_line(EVIL)))
        self.assertEqual(one_line("a\r\nb\tc"), "a  b c")
        self.assertEqual(one_line("soft\u00adhyphen"), "softhyphen")
        self.assertTrue(harmless(one_line("half \ud83d")))


class Sources(unittest.TestCase):
    def test_hardcover(self):
        reply = {"data": {"series": [{
            "id": 1, "name": EVIL, "slug": EVIL, "author": {"name": EVIL},
            "book_series": [{"position": 1, "book": {
                "id": 5, "title": EVIL, "release_date": "2020-01-01", "slug": "a\nb/../c"}}]}]}}
        found = Hardcover("key", post=lambda *_, **__: reply).series_books(1)
        book = found["books"][0]
        for text in (found["name"], found["author"], book.title, _book_line("[MISSING]", book)):
            self.assertTrue(harmless(text), repr(text))
        self.assertEqual(book_url(book.slug), "https://hardcover.app/books/a%20b%2F..%2Fc")

    def test_cached_before_this_was_done(self):
        entry = {"id": 1, "confident": True, "how": "search", "owned_ids": [], "name": EVIL, "slug": "s",
                 "author": EVIL, "books": [{"id": 5, "title": EVIL, "position": 1.0,
                                            "release_date": "2020-01-01", "slug": "s"}]}
        found = _decode(entry)
        self.assertTrue(all(map(harmless, (found.name, found.author, found.books[0].title))))

    def test_calibre(self):
        with tempfile.TemporaryDirectory() as folder:
            db = sqlite3.connect(Path(folder) / "metadata.db")
            db.executescript("""
                CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, series_index REAL);
                CREATE TABLE series (id INTEGER PRIMARY KEY, name TEXT);
                CREATE TABLE books_series_link (id INTEGER PRIMARY KEY, book INT, series INT);
                CREATE TABLE authors (id INTEGER PRIMARY KEY, name TEXT);
                CREATE TABLE books_authors_link (id INTEGER PRIMARY KEY, book INT, author INT);
                CREATE TABLE data (id INTEGER PRIMARY KEY, book INT, format TEXT);
                CREATE TABLE identifiers (id INTEGER PRIMARY KEY, book INT, type TEXT, val TEXT);
                INSERT INTO books_series_link VALUES (1, 1, 1);
                INSERT INTO books_authors_link VALUES (1, 1, 1);
                INSERT INTO data VALUES (1, 1, 'EPUB');
            """)
            db.execute("INSERT INTO books VALUES (1, ?, 1.0)", (EVIL,))
            db.execute("INSERT INTO series VALUES (1, ?)", (EVIL,))
            db.execute("INSERT INTO authors VALUES (1, ?)", (EVIL,))
            db.commit()
            db.close()
            series, = fetch_series([folder])
        self.assertTrue(harmless(series.name) and harmless(series.author) and harmless(series.books[0].title))

    def test_error_replies(self):
        self.assertTrue(harmless(str(ApiError(f"HTTP 500 from x {EVIL}"))))

    def test_notifications(self):
        book = {"kind": "missing", "new": True, "series": "Dune", "author": "", "position": 1.0,
                "title": one_line(EVIL), "release_date": "", "hardcover_id": 5, "url": ""}
        self.assertTrue(harmless(notify._book_line(book)))
