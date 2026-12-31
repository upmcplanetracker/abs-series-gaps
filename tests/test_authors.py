"""0.7.0: new books by authors you have (NEW_BY_AUTHORS)."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_app as base
from abs_series_gaps import __main__ as cli
from abs_series_gaps import abs_source, authors, calibre_source, notify
from abs_series_gaps.authors import Followed
from abs_series_gaps.http import ApiError
from abs_series_gaps.run import Outcome, run
from abs_series_gaps.store import Store

TODAY = "2026-12-30"


def book(number, title, date="2026-11-01", by="Ann Author", role=None, series=(), **extra):
    return {"id": number, "title": title, "slug": f"b{number}", "release_date": date, "is_partial_book": None,
            "contributions": [{"contribution": role, "author": {"name": by}}],
            "book_series": [{"position": p, "series": {"name": n}} for n, p in series], **extra}


class Post:
    """fake_post, plus an answer for the author query."""

    def __init__(self, *books):
        self.books, self.asked, self.error = list(books), [], None

    def __call__(self, url, token, body):
        if "query AuthorBooks" not in body["query"]:
            return base.fake_post(url, token, body)
        self.asked.append(body["variables"])
        if self.error:
            raise self.error
        return {"data": {"books": self.books}}


class AuthorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 1_000_000.0
        self.followed = Followed([("Old One", ["Ann Author"]), ("Old Two", ["Ann Author", "Bob Coauthor"])], 1)

    def once(self, post, finish=True, days=0, **env):
        """One run; returns the report lines, the outcome and the store's answer."""
        self.now += days * 86400
        store = Store(Path(self.tmp.name) / "cache.db", 7, clock=lambda: self.now)
        lines, outcome = [], Outcome()
        config = base.settings(NEW_BY_AUTHORS="1", CONFIG_DIR=self.tmp.name, **env)
        run([base.owned(asin="B1")], config, base.client(post), store, TODAY, lines.append, outcome=outcome,
            followed=self.followed)
        store.finish({"abs"}) if finish else store.close()
        return [line for line in lines if "[AUTHOR]" in line and "Tags:" not in line], outcome, lines

    def titles(self, *books, **env):
        return [b["title"] for b in self.once(Post(*books), **env)[1].books if b["kind"] == "author"]

    def test_report(self):
        post = Post(book(1, "Later", "2027-03-01", series=[("Other Saga", 2.0)]), book(2, "Now"))
        found, outcome, lines = self.once(post)
        self.assertEqual(found, [
            "   [AUTHOR]  Now · Ann Author (2026-11-01) [2]  https://hardcover.app/books/b2",
            "   [AUTHOR]  Later (Other Saga #2) · Ann Author (2027-03-01) [1]  https://hardcover.app/books/b1",
        ])
        self.assertIn("== New by authors you have   (2 with at least 1 title; last 180 days and announced)", lines)
        self.assertIn(", 2 new by your authors, ", lines[-1])
        self.assertEqual(outcome.counts["by_authors"], 2)
        self.assertEqual(outcome.books[-1], {
            "kind": "author", "new": False, "series": "Other Saga", "author": "Ann Author", "position": 2.0,
            "title": "Later", "release_date": "2027-03-01", "hardcover_id": 1, "url": "https://hardcover.app/books/b1"})
        self.assertEqual(post.asked, [{"names": ["Ann Author", "Bob Coauthor"], "since": "2026-07-03"}])

    def test_what_is_left_out(self):
        self.assertEqual(self.titles(
            book(1, "Old Two: A Novel"),                              # yours
            book(2, "Read Aloud", role="Narrator"),
            book(3, "By Someone Else", by="Carl Other"),
            book(4, "Too Old", "2026-07-02"),
            book(5, "No Date", None),
            book(6, "Half", is_partial_book=True),
            book(7, "In Your Series", series=[("The Saga of Tests", 9.0)]),
            book(8, "In An Ignored One", series=[("Dull Trilogy", 1.0)]),
            book(9, "Ignored"),
            book(20, "Two"),                                          # already [MISSING]
            {"id": "10"}, None, {**book(11, "Odd"), "contributions": None},
            book(12, "Kept", role="Author"),
            IGNORE_SERIES="Dull", IGNORE_BOOKS="9"), ["Kept"])

    def test_upcoming_can_be_off(self):
        self.assertEqual(self.titles(book(1, "Later", "2027-03-01"), book(2, "Now"), INCLUDE_UPCOMING="false"), ["Now"])

    def test_new_only_after_the_first_look(self):
        self.once(Post(book(1, "First")))
        found, outcome, _ = self.once(Post(book(1, "First"), book(2, "Second")), days=8)
        self.assertEqual([(b["title"], b["new"]) for b in outcome.books if b["kind"] == "author"],
                         [("First", False), ("Second", True)])
        self.assertIn("[2]  NEW  https://", found[1])
        self.assertNotIn("NEW", found[0])
        _, outcome, _ = self.once(Post(book(1, "First"), book(2, "Second")), days=8)
        self.assertFalse(any(b["new"] for b in outcome.books))

    def test_the_first_look_may_find_nothing(self):
        self.once(Post())
        _, outcome, _ = self.once(Post(book(1, "First")), days=8)
        self.assertTrue(outcome.books[-1]["new"])

    def test_an_aborted_run_records_nothing(self):
        self.once(Post())
        self.once(Post(book(1, "First")), finish=False, days=8)
        self.assertTrue(self.once(Post(book(1, "First")), days=8)[1].books[-1]["new"])

    def test_seen_here_is_still_new_as_a_gap(self):
        self.once(Post(book(20, "Two")))
        store = Store(Path(self.tmp.name) / "cache.db", 7, clock=lambda: self.now)
        self.addCleanup(store.close)
        # Reported as [MISSING] in that run, so not as a book by an author; the two are kept apart.
        self.assertEqual(store.mark_author_books([20, 21]), {20, 21})
        self.assertFalse(store.mark_gap(20))
        self.assertTrue(store.mark_gap(21))

    def test_cached_between_runs(self):
        post = Post(book(1, "First"))
        self.once(post)
        self.once(post, days=1)
        self.assertEqual(len(post.asked), 1)

    def test_a_failed_lookup_costs_nothing_but_itself(self):
        self.once(Post(book(1, "First")))
        broken = Post()
        broken.error = ApiError("HTTP 429 from Hardcover", 429)
        found, outcome, lines = self.once(broken, days=8)
        self.assertEqual(len(found), 1)
        self.assertIn("   [ERROR]   lookup failed: HTTP 429 from Hardcover", lines)
        self.assertEqual(outcome.counts["failed"], 0)
        # A book that came while the lookups failed is still news afterwards.
        _, outcome, _ = self.once(Post(book(1, "First"), book(2, "Second")), days=8)
        self.assertEqual([b["new"] for b in outcome.books if b["kind"] == "author"], [False, True])

    def test_a_reply_that_makes_no_sense(self):
        _, _, lines = self.once(lambda url, token, body: {"data": {"books": None}}
                                if "query AuthorBooks" in body["query"] else base.fake_post(url, token, body))
        self.assertTrue(any("lookup failed: unexpected response" in line for line in lines))

    def test_full_replies_are_split(self):
        asked = []

        def post(url, token, body):
            names = body["variables"]["names"]
            asked.append(len(names))
            return {"data": {"books": [book(i, f"T{i}") for i in range(100 if len(names) > 2 else 1)]}}
        base.client(post).author_books(["a", "b", "c", "d", "e"], "2026-01-01")
        self.assertEqual(asked, [5, 2, 3, 1, 2])


class FollowedTests(unittest.TestCase):
    def test_who_is_followed(self):
        titles = [("Idoru", ["William Gibson"]), ("Idoru: A Novel", ["William Gibson"]),
                  ("Good Omens", ["Terry Pratchett", "Neil Someone"]), ("Mort", ["Terry Pratchett"]),
                  ("X", ["Full Cast"]), ("Y", ["Full Cast"]), ("Z", ["Muted Person"]), ("W", ["Muted Person"])]
        # The two copies of Idoru are one title.
        self.assertEqual(set(Followed(titles, 2, {"muted person"}).names), {"terry pratchett"})
        self.assertEqual(len(Followed(titles, 1).names), 4)
        self.assertEqual(Followed([], 1).names, {})

    def test_spellings(self):
        for name in ("J.K. Rowling", "J. K. Rowling"):
            self.assertEqual(set(authors.spellings(name)), {"J.K. Rowling", "J. K. Rowling"})
        self.assertEqual(authors.spellings("Ann Author"), ["Ann Author"])
        self.assertIn("George R.R. Martin", authors.spellings("George R. R. Martin"))

    def test_ignore_list_and_setting(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "ignore-authors.txt").write_text("# no\nJames P. Atterson\n", encoding="utf-8")
            config = base.settings(CONFIG_DIR=tmp, IGNORE_AUTHORS="Ann Author;B. C", NEW_BY_AUTHORS="3")
            self.assertEqual(config.ignore_authors, {"james p atterson", "ann author", "b c"})
            self.assertEqual(config.new_by_authors, 3)
        self.assertEqual(base.settings().new_by_authors, 0)
        with self.assertRaisesRegex(ValueError, "NEW_BY_AUTHORS"):
            base.settings(NEW_BY_AUTHORS="yes")


class LibraryTests(unittest.TestCase):
    def test_audiobookshelf(self):
        asked = []

        def get(url, token):
            asked.append(url)
            if url.endswith("/api/libraries"):
                return {"libraries": [{"id": "a", "name": "Books", "mediaType": "book"},
                                      {"id": "p", "name": "Pods", "mediaType": "podcast"},
                                      {"id": "e", "name": "Ebooks", "mediaType": "book"}]}
            meta = {"title": "Good Omens", "authorName": "Terry Pratchett, Neil Someone"}
            return {"results": [{"media": {"metadata": meta}}, {"media": None}, None]}
        self.assertEqual(abs_source.fetch_titles("http://abs", "k", ["books"], get),
                         [("Good Omens", ["Terry Pratchett", "Neil Someone"]), ("", [])])
        self.assertEqual(asked[1:], ["http://abs/api/libraries/a/items?limit=0&minified=1"])

    def test_calibre(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = sqlite3.connect(Path(tmp) / "metadata.db")
            db.executescript("""
                CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT);
                CREATE TABLE authors (id INTEGER PRIMARY KEY, name TEXT);
                CREATE TABLE books_authors_link (id INTEGER PRIMARY KEY, book INT, author INT);
                CREATE TABLE data (book INT, format TEXT);
                INSERT INTO books VALUES (1, 'Mort'), (2, 'Only Wished For');
                INSERT INTO authors VALUES (1, 'Terry Pratchett'), (2, 'Doe| Jr.');
                INSERT INTO books_authors_link VALUES (1, 1, 1), (2, 1, 2), (3, 2, 1);
                INSERT INTO data VALUES (1, 'EPUB'), (1, 'PDF');
            """)
            db.close()
            self.assertEqual(calibre_source.fetch_titles(Path(tmp)), [("Mort", ["Terry Pratchett", "Doe, Jr."])])

    def test_a_library_that_cannot_be_read_is_a_warning(self):
        config = base.settings(NEW_BY_AUTHORS="1")
        with mock.patch.object(abs_source, "fetch_titles", side_effect=ApiError("HTTP 500")), \
                mock.patch.object(cli, "_warn") as warn:
            self.assertIsNone(cli._followed_authors(config, {"abs"}))
        self.assertIn("HTTP 500", warn.call_args[0][0])
        self.assertIsNone(cli._followed_authors(base.settings(), {"abs"}))


class MessageTests(unittest.TestCase):
    @staticmethod
    def entry(kind, new=True, **more):
        return {"kind": kind, "new": new, "series": "S", "author": "Ann Author", "position": 1.0, "title": "T",
                "release_date": "2026-11-01", "url": "https://u", **more}

    def message(self, *books, on="new"):
        return notify.for_run(notify.Settings([], on, True), list(books), "Summary", {})

    def test_titles(self):
        by = self.entry("author")
        self.assertEqual(self.message(by).title, "abs-series-gaps: 1 new book by authors you have")
        self.assertEqual(self.message(by).body, "Ann Author · T (2026-11-01)\nhttps://u\n\nSummary")
        both = self.message(self.entry("missing"), self.entry("missing", series="Z"), by)
        self.assertEqual(both.title,
                         "abs-series-gaps: 2 new missing books in 2 series and 1 new book by authors you have")
        self.assertEqual(both.event, "new")
        self.assertIsNone(self.message(self.entry("author", new=False)))
        self.assertEqual(json.loads(json.dumps(notify.to_dict(both)))["data"]["books"][2]["kind"], "author")


if __name__ == "__main__":
    unittest.main()
