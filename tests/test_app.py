import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
import urllib.error
from email.message import Message
from http.client import IncompleteRead
from pathlib import Path
from unittest import mock

from abs_series_gaps import __main__ as cli
from abs_series_gaps import abs_source, calibre_source, config, health, http, preflight as preflight_module
from abs_series_gaps.hardcover import Hardcover
from abs_series_gaps.match import find_missing, owned_positions, resolve
from abs_series_gaps.models import CatalogBook, OwnedBook, Series, merge
from abs_series_gaps.run import _have, run
from abs_series_gaps.store import Store
from abs_series_gaps.text import clean_series_name, series_key

CATALOG = [
    {"position": p, "book": {"id": i, "title": t, "release_date": d, "slug": f"b{i}"}}
    for p, i, t, d in [
        (0, 9, "Prequel", "2000-01-01"), (1, 10, "One", "2001-01-01"),
        (1.5, 15, "Novella", "2001-06-01"), (2, 20, "Two", "2002-01-01"),
        (3, 30, "Three", "2003-01-01"), (4, 40, "Four", "2999-01-01"), (5, 50, "Five", None),
    ]
]


def fake_post(url, token, body):
    query = body["query"]
    if "query Me" in query:
        return {"data": {"me": [{"username": "reader"}]}}
    if "query Editions" in query:
        series = {"id": 7, "name": "The Saga of Tests", "canonical_id": None}
        return {"data": {"editions": [{"book": {"id": 10, "book_series": [{"series": series}]}}]}}
    if "query SeriesBooks" in query:
        return {"data": {"series": [{"id": 7, "name": "Saga of Tests", "slug": "saga-of-tests",
                                     "author": {"name": "A. Writer"}, "book_series": CATALOG}]}}
    if "query SeriesByName" in query:
        return {"data": {"series": []}}
    return {"data": {"search": {"results": {"hits": []}}}}


def client(post=fake_post):
    return Hardcover("Bearer t", post=post, sleep=lambda s: None)


def owned(name="Saga of Tests", **kw):
    return Series(name, [OwnedBook("One", "1", author="A. Writer", **kw)])


def settings(**env):
    base = {"ABS_URL": "http://abs/", "ABS_API_KEY": "k", "HARDCOVER_TOKEN": "h"}
    return config.load({**base, **env})


class MatchTests(unittest.TestCase):
    def test_sequence_parsing(self):
        field = "Other #9, Saga (Core) #2.5"
        self.assertEqual(abs_source.sequence_from(field, "Saga (Core)"), "2.5")
        self.assertEqual(abs_source.sequence_from("Saga", "Saga"), "")

    def test_omnibus_range(self):
        series = Series("S", [OwnedBook("Box", "1-3")])
        self.assertEqual(owned_positions(series), {1.0, 2.0, 3.0})

    def test_missing_filters(self):
        catalog = client().series_books(7)["books"]
        released, upcoming = find_missing(owned(), catalog, frozenset(), "2026-01-01")
        self.assertEqual([b.position for b in released], [2, 3])
        self.assertEqual([b.position for b in upcoming], [4])
        released, _ = find_missing(owned(), catalog, frozenset(), "2026-01-01", True)
        self.assertEqual([b.position for b in released], [0, 1.5, 2, 3])

    def test_series_prefixed_titles_do_not_hide_gaps(self):
        series = Series("Saga", [OwnedBook("Saga: One", "1")])
        catalog = [CatalogBook(2, "Saga: Two", 2, "2000-01-01")]
        self.assertEqual(len(find_missing(series, catalog, frozenset(), "2026-01-01")[0]), 1)

    def test_identifier_match(self):
        match = resolve(owned(asin="B000000001"), client())
        self.assertEqual((match.series_id, match.confident, match.how), (7, True, "identifier"))

    def test_mismatched_name_is_not_confident(self):
        match = resolve(owned("Different", asin="B000000001"), client())
        self.assertFalse(match.confident)

    def test_pin_wins(self):
        self.assertEqual(resolve(owned("Different"), client(), 99).series_id, 99)


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def once(self, series, post=fake_post, **cfg):
        store = Store(Path(self.tmp.name) / "cache.db", 7)
        conf = settings(CONFIG_DIR=self.tmp.name, **cfg)
        lines = []
        hardcover = client(post)
        try:
            run([series], conf, hardcover, store, "2026-01-01", lines.append)
        except BaseException:
            store.close()
            raise
        store.finish()
        return lines, hardcover.requests

    def test_report_and_cache(self):
        lines, requests = self.once(owned(asin="B000000001"))
        self.assertTrue(any(line.startswith("== Saga of Tests · A. Writer   [") for line in lines))
        self.assertIn("   Hardcover: Saga of Tests  https://hardcover.app/series/saga-of-tests", lines)
        self.assertIn("   [MISSING] #2 Two (2002-01-01) [20]  https://hardcover.app/books/b20", lines)
        self.assertIn("   [SOON]    #4 Four (2999-01-01) [40]  https://hardcover.app/books/b40", lines)
        self.assertEqual(requests, 2)
        self.assertEqual(self.once(owned(asin="B000000001"))[1], 0)

    def test_ignored_book_and_series(self):
        lines, _ = self.once(owned(asin="B000000001"), IGNORE_BOOKS="20")
        self.assertFalse(any("[20]" in line for line in lines))
        lines, _ = self.once(owned(), IGNORE_SERIES="Other; saga of tests")
        self.assertTrue(lines[-1].startswith("Summary: 0 series"))

    def test_bad_token_aborts(self):
        def denied(*args):
            raise http.ApiError("no", 401)
        with self.assertRaises(http.ApiError):
            self.once(owned(), post=denied)

    def test_bad_data_for_one_series_does_not_stop_the_run(self):
        def post(url, token, body):
            if "query SeriesBooks" in body["query"] and body["variables"]["id"] == 99:
                return {"data": {"series": [{"id": 99, "name": None, "book_series": "garbage"}]}}
            return fake_post(url, token, body)
        store = Store(Path(self.tmp.name) / "cache.db", 7)
        conf = settings(CONFIG_DIR=self.tmp.name, PINS="Bad=99")
        lines = []
        failed = run([owned("Bad"), owned(asin="B000000001")], conf, client(post), store,
                     "2026-01-01", lines.append)
        store.close()
        self.assertEqual(failed, 1)  # garbage is an error for that series: not cached, not fatal
        self.assertTrue(any(line.startswith("== Bad · A. Writer   [") for line in lines))
        self.assertTrue(any(line.startswith("   [ERROR]   lookup failed") for line in lines))
        self.assertTrue(any(line.startswith("   [MISSING] #2 Two") for line in lines))

    def test_unexpected_exception_is_a_series_error(self):
        store = Store(Path(self.tmp.name) / "cache.db", 7)
        conf = settings(CONFIG_DIR=self.tmp.name)
        lines = []
        with mock.patch("abs_series_gaps.run.resolve", side_effect=[KeyError("id"), mock.DEFAULT]) as res:
            res.return_value = None
            failed = run([owned("A"), owned("B")], conf, client(), store, "2026-01-01", lines.append)
        store.close()
        self.assertEqual(failed, 1)
        self.assertTrue(any(line.startswith("== A · A. Writer   [") for line in lines))
        self.assertTrue(any(line.startswith("   [ERROR]   lookup failed: unexpected data (KeyError")
                            for line in lines))

    def test_failures_in_a_row_stop_the_run(self):
        def down(*args):
            raise http.ApiError("HTTP 502")
        store = Store(Path(self.tmp.name) / "cache.db", 7)
        conf = settings(CONFIG_DIR=self.tmp.name)
        hc = client(down)
        with self.assertRaises(http.ApiError):
            run([owned(f"S{n}") for n in range(20)], conf, hc, store, "2026-01-01", lambda line: None)
        store.close()
        self.assertEqual(hc.requests, 5)

    def test_all_failed_is_not_a_complete_run(self):
        def down(*args):
            raise http.ApiError("HTTP 502")
        with self.assertRaises(http.ApiError):
            self.once(owned(), post=down)

    def test_env_parsing(self):
        conf = settings(PINS="The Saga, Part = Two=12; Other=3", IGNORE_BOOKS="1, 2;3",
                        LIBRARIES="Audio; Ebooks", INCLUDE_UPCOMING="False")
        self.assertEqual(sorted(conf.pins.values()), [3, 12])
        self.assertEqual(conf.ignore_books, {1, 2, 3})
        self.assertEqual(conf.libraries, ["Audio", "Ebooks"])
        self.assertFalse(conf.include_upcoming)
        self.assertEqual(settings(CACHE_DAYS="").cache_days, 7)

    def test_list_files(self):
        d = Path(self.tmp.name)
        (d / "ignore-series.txt").write_text(
            "\ufeff# comment\nA Series, With Commas\n\n  \"Quoted\" Name  \n", encoding="utf-8")
        (d / "ignore-books.txt").write_text("430559  # A Court of Splintered Harmony\n# 1\n2472931\n")
        (d / "pins.txt").write_text("DUNE: The Schools of Dune Trilogy = 50902\nOther=1  # was 2\n")
        conf = settings(CONFIG_DIR=self.tmp.name, IGNORE_BOOKS="5", PINS="Other=2;Env Only=3")
        self.assertEqual(conf.ignore_series, {"series with commas", "quoted name"})
        self.assertEqual(conf.ignore_books, {5, 430559, 2472931})
        self.assertEqual(conf.pins, {"dune the schools of dune trilogy": 50902, "other": 1, "env only": 3})
        (d / "pins.txt").write_text("No id here\n")
        with self.assertRaises(ValueError):
            settings(CONFIG_DIR=self.tmp.name)

    def test_bad_values_are_rejected(self):
        for bad in ({"PINS": "NoId"}, {"IGNORE_BOOKS": "x"}, {"INCLUDE_UPCOMING": "maybe"},
                    {"CACHE_DAYS": "-1"}, {"CACHE_DAYS": "²"}, {"ABS_URL": "192.168.1.10:13378"},
                    {"ABS_URL": "ftp://abs"}):
            with self.subTest(bad), self.assertRaises(ValueError):
                settings(**bad)


class SourceTests(unittest.TestCase):
    LIBS = {"libraries": [
        {"id": "a", "name": "Audio", "mediaType": "book"},
        {"id": "e", "name": "Ebooks", "mediaType": "book"},
        {"id": "p", "name": "Pods", "mediaType": "podcast"}]}

    @staticmethod
    def series_page(lib, start, count, total):
        """`count` series from `start`; series 0 is "Saga" with one book per library."""
        results = []
        for n in range(start, start + count):
            name = "Saga" if n == 0 else f"S{n}"
            item = {"id": f"{lib}{n}", "media": {"metadata": {"title": lib, "seriesName": f"{name} #1"}}}
            results.append({"id": f"{lib}-{n}", "name": name, "books": [item]})
        return {"total": total, "results": results}

    def test_merges_libraries_and_paginates(self):
        urls = []

        def get(url, token):
            urls.append(url)
            if url.endswith("/api/libraries"):
                return self.LIBS
            lib, page = url.split("/")[-2], int(url.split("page=")[1].split("&")[0])
            self.assertIn(lib, "ae")
            return self.series_page(lib, page * 100, 100 if page == 0 else 1, 101)

        series = abs_source.fetch_series("http://abs", "k", get=get)
        self.assertEqual(len(series), 101)
        saga = next(s for s in series if s.name == "Saga")
        self.assertEqual(len(saga.books), 2)
        self.assertTrue(all("sort=addedAt" in u for u in urls[1:]))
        with self.assertRaises(ValueError):
            abs_source.fetch_series("http://abs", "k", ["Nope"], get=get)

    def test_overlapping_pages_are_deduplicated_and_reported(self):
        warnings = []

        def get(url, token):
            if url.endswith("/api/libraries"):
                return {"libraries": self.LIBS["libraries"][:1]}
            page = int(url.split("page=")[1].split("&")[0])
            # Page 1 repeats 50 series of page 0: ABS without ORDER BY can do this.
            return self.series_page("a", page * 50, 100, 200) if page < 2 else {"results": []}

        series = abs_source.fetch_series("http://abs", "k", get=get, warn=warnings.append)
        self.assertEqual(len(series), 150)
        self.assertEqual(len(next(s for s in series if s.name == "S60").books), 1)
        self.assertIn("reported 200 series but returned 150", warnings[0])

    def test_missing_total_pages_until_short_page(self):
        def get(url, token):
            if url.endswith("/api/libraries"):
                return {"libraries": self.LIBS["libraries"][:1]}
            page = int(url.split("page=")[1].split("&")[0])
            data = self.series_page("a", page * 100, 100 if page < 2 else 7, 0)
            del data["total"]
            return data

        self.assertEqual(len(abs_source.fetch_series("http://abs", "k", get=get)), 207)

    def test_wrong_shape_is_an_api_error(self):
        for reply in ({"error": "nope"}, ["x"], {"libraries": None}):
            with self.subTest(reply), self.assertRaises(http.ApiError):
                abs_source.fetch_series("http://abs", "k", get=lambda url, token, reply=reply: reply)

    def test_null_media_is_tolerated(self):
        self.assertEqual(abs_source.to_owned({"media": None}, "S").title, "")


class HttpTests(unittest.TestCase):
    def fail_with(self, retry_after):
        headers = Message()
        headers["Retry-After"] = retry_after
        error = urllib.error.HTTPError("u", 429, "slow", headers, None)
        waits = []
        with mock.patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaises(http.ApiError):
                http.request_json("http://x", "t", sleep=waits.append)
        return waits

    def test_retry_after(self):
        self.assertEqual(self.fail_with("5"), [5, 5, 5])
        self.assertEqual(self.fail_with("40000"), [])

    def test_transport_and_decode_errors_are_retried(self):
        for error in (IncompleteRead(b"{"), ConnectionResetError("reset"),
                      json.JSONDecodeError("bad", "<html>", 0), UnicodeDecodeError("utf-8", b"", 0, 1, "x")):
            waits = []
            with self.subTest(type(error).__name__), \
                    mock.patch("urllib.request.urlopen", side_effect=error), \
                    self.assertRaises(http.ApiError):
                http.request_json("http://x", "t", sleep=waits.append)
            self.assertEqual(waits, [1, 2, 4])

    def test_debug_logs_requests_and_replies_without_token(self):
        class Reply:
            status, length = 200, None
            parts = [b'{"data": {"me": [{"username": "x"}]}}' + b" " * 5000, b""]
            def read1(self, size):
                return self.parts.pop(0)
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False
        logged = []
        with mock.patch.object(http, "DEBUG", True), \
                mock.patch("urllib.request.urlopen", return_value=Reply()), \
                mock.patch("builtins.print", lambda *a, **k: logged.append(" ".join(map(str, a)))):
            http.request_json("https://api.example/graphql", "SECRET-TOKEN", {"query": "{ me { username } }"})
        self.assertTrue(logged[0].startswith("debug: POST https://api.example/graphql {\"query\""))
        self.assertTrue(logged[1].startswith('debug: <- 200 {"data"'))
        self.assertIn("chars)", logged[1])
        self.assertFalse(any("SECRET-TOKEN" in line for line in logged))

    def test_debug_redacts_tokens_in_replies(self):
        reply = '{"id":"u1","username":"jane","token":"eyJhbGciOi.payload.sig","x":{"accessToken": "abc"}}'
        text = http.redact(reply)
        self.assertNotIn("eyJ", text)
        self.assertNotIn("abc", text)
        self.assertIn('"token":"[redacted]"', text)
        self.assertIn('"username":"jane"', text)

    def test_unreadable_error_body(self):
        error = urllib.error.HTTPError("u", 404, "gone", Message(), mock.Mock())
        error.read = mock.Mock(side_effect=ConnectionResetError())
        with mock.patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaises(http.ApiError) as caught:
                http.request_json("http://x", "t", sleep=lambda s: None)
        self.assertEqual(caught.exception.status, 404)


class HardcoverTests(unittest.TestCase):
    def test_expired_key_is_fatal(self):
        def expired(url, token, body):
            return {"errors": [{"message": "JWTExpired", "extensions": {"code": "invalid-jwt"}}]}
        with self.assertRaises(http.ApiError) as caught:
            client(expired).series_by_name("S")
        self.assertEqual(caught.exception.status, 401)

    def test_other_graphql_errors_are_per_series(self):
        def broken(url, token, body):
            return {"errors": [{"message": "field not found", "extensions": {"code": "validation-failed"}}]}
        with self.assertRaises(http.ApiError) as caught:
            client(broken).series_by_name("S")
        self.assertIsNone(caught.exception.status)

    def test_editions_are_batched(self):
        bodies = []

        def post(url, token, body):
            bodies.append(body)
            return {"data": {"editions": [{"book": {"id": len(bodies), "book_series": []}}]}}

        found = client(post).editions([f"B{n:09d}" for n in range(60)], ["1" * 13] * 50)
        self.assertEqual(len(bodies), 3)
        self.assertEqual(len(found), 3)

    def test_malformed_rows_are_skipped(self):
        def post(url, token, body):
            if "query SeriesBooks" in body["query"]:
                rows = [{"position": 1, "book": None}, {"position": None, "book": {"id": 2}},
                        {"position": 3, "book": {"id": 3, "title": "T", "release_date": "2001-01-01T00:00:00"}}]
                return {"data": {"series": [{"id": 7, "name": "S", "book_series": rows}]}}
            return {"data": {"search": {"results": {"hits": [{"document": {"id": "x"}},
                                                             {"document": {"id": "12"}}]}}}}
        hc = client(post)
        books = hc.series_books(7)["books"]
        self.assertEqual([(b.id, b.release_date) for b in books], [(3, "2001-01-01")])
        self.assertEqual([d["id"] for d in hc.search_series("S")], ["12"])
        with self.assertRaises(http.ApiError):
            client(lambda *a: ["not a dict"]).series_by_name("S")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "cache.db"

    def test_corrupt_database_is_moved_aside(self):
        self.path.write_bytes(b"not a database" * 100)
        warnings = []
        store = Store.open(self.path, 7, warnings.append)
        store.close()
        self.assertEqual(len(list(Path(self.tmp.name).glob("cache.db.corrupt-*"))), 1)
        self.assertIn("moved to", warnings[0])

    def test_future_timestamps_are_stale(self):
        now = [1_000_000.0]
        store = Store(self.path, 7, clock=lambda: now[0])
        store.cached("k", lambda: 1)
        now[0] -= 3600  # clock went back an hour
        self.assertEqual(store.cached("k", lambda: 2), 2)
        store.close()

    def test_unreadable_entry_is_refetched(self):
        store = Store(self.path, 7)
        store.cached("k", lambda: {"old": 1})
        self.assertEqual(store.cached("k", lambda: {"new": 2}, lambda v: v["new"]), 2)
        store.close()

    def test_version_change_clears_cache_only(self):
        store = Store(self.path, 7)
        store.cached("k", lambda: 1)
        store.mark_gap(5)
        store.finish()
        db = sqlite3.connect(self.path)
        db.execute("PRAGMA user_version = 1")
        db.close()
        store = Store(self.path, 7)
        self.assertEqual(store.cached("k", lambda: 2), 2)
        self.assertFalse(store.first_run)
        store.close()
        self.assertIsNotNone(Store.last_run(self.path))
        self.assertIsNone(Store.last_run(Path(self.tmp.name) / "missing.db"))


class ReadableReportTests(unittest.TestCase):
    """Cases taken from a real first run (Dec 2026)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def once(self, series_list, post=fake_post, **cfg):
        conf = settings(CONFIG_DIR=self.tmp.name, **cfg)
        store = Store(Path(self.tmp.name) / "cache.db", conf.cache_days)
        lines = []
        try:
            run(series_list, conf, client(post), store, "2026-01-01", lines.append)
        except BaseException:
            store.close()
            raise
        store.finish()
        return lines

    def test_folder_style_names_are_cleaned(self):
        cases = [
            ("William Gibson-Sprawl[1-3]", "William Gibson", "Sprawl"),
            ("William Gibson-Bridge Trilogy[1-3]", "William Gibson", "Bridge Trilogy"),
            ("Robert A. Heinlein-Juveniles-#6-The Rolling Stones", "Robert A. Heinlein", "Juveniles"),
            ("Robert A. Heinlein-Lazarus Long-#2-Time Enough for Love", "Robert A. Heinlein", "Lazarus Long"),
            ("Lazarus Long[1-5]", "Robert A. Heinlein", "Lazarus Long"),
            ("Ben H. Winters - Golden State", "Ben H. Winters", "Golden State"),
            ("Harry Potter (Full-Cast Editions)", "J.K. Rowling", "Harry Potter"),
            ("Spider-Man", "Stan Lee", "Spider-Man"),
            ("Jane Smith-Jones - Spider-Man", "Jane Smith-Jones", "Spider-Man"),
            ("Jane Smith-Jones-Sprawl[1-3]", "Jane Smith-Jones", "Sprawl"),
            ("Jane Smith-Jones", "Jane Smith-Jones", "Jane Smith-Jones"),
            ("Jane - Smith - Tales", "Jane Smith-Jones", "Jane - Smith - Tales"),
            ("Saga (Core)", "A", "Saga (Core)"),
        ]
        for raw, author, expected in cases:
            with self.subTest(raw):
                self.assertEqual(clean_series_name(raw, author), expected)
        self.assertEqual(series_key("Sprawl Trilogy Series"), "sprawl")
        self.assertEqual(series_key("The Dune Sequence"), "dune")

    def test_raw_names_merge_and_show(self):
        def get(url, token):
            if url.endswith("/api/libraries"):
                return {"libraries": [{"id": "a", "name": "Audio", "mediaType": "book"}]}
            def item(i, name, n, title):
                return {"id": i, "media": {"metadata": {"title": title, "seriesName": f"{name} #{n}",
                                                        "authorName": "Robert A. Heinlein"}}}
            a, b = "Lazarus Long[1-5]", "Robert A. Heinlein-Lazarus Long-#2-Time Enough for Love"
            return {"total": 2, "results": [
                {"id": "s1", "name": a, "books": [item("i1", a, 1, "Methuselah's Children")]},
                {"id": "s2", "name": b, "books": [item("i2", b, 2, "Time Enough for Love")]}]}
        series = abs_source.fetch_series("http://abs", "k", get=get)
        self.assertEqual([s.name for s in series], ["Lazarus Long"])
        self.assertEqual([b.sequence for b in series[0].books], ["1", "2"])
        self.assertEqual(len(series[0].raw_names), 2)
        lines = self.once(series)
        self.assertTrue(any(line.startswith("== Lazarus Long · Robert A. Heinlein   [") for line in lines))
        self.assertTrue(any(line.startswith("   in your library as: Lazarus Long[1-5]; Robert A.") for line in lines))
        self.assertIn("   have: #1 Methuselah's Children, #2 Time Enough for Love", lines)

    def test_trilogy_suffix_matches_confidently(self):
        def post(url, token, body):
            if "query Editions" in body["query"]:
                found = [{"series": {"id": 7, "name": "Sprawl", "canonical_id": None}},
                         {"series": {"id": 81771, "name": "William", "canonical_id": None}}]
                return {"data": {"editions": [{"book": {"id": 10, "book_series": found}}]}}
            return fake_post(url, token, body)
        lines = self.once([owned("Sprawl Trilogy Series", asin="B000000001")], post)
        self.assertTrue(any("[MISSING] #2 Two" in line for line in lines))

    def test_unsure_match_says_what_to_pin(self):
        lines = self.once([owned("Different", asin="B000000001")])
        self.assertIn('   [CHECK]   unsure match: Hardcover "Saga of Tests" by A. Writer'
                      "  https://hardcover.app/series/saga-of-tests", lines)
        self.assertIn("             if right, add this line to pins.txt: Different = 7", lines)
        self.assertIn("             if not, add this line to ignore-series.txt: Different", lines)

    def test_pin_and_ignore_accept_abs_name(self):
        series = owned("Different")
        series.raw_names.add("Author-Different[1-2]")
        lines = self.once([series], PINS="Author-Different[1-2]=7")
        self.assertTrue(any(line.startswith("   [MISSING]") for line in lines))
        lines = self.once([series], IGNORE_SERIES="Author-Different[1-2]")
        self.assertTrue(lines[-1].startswith("Summary: 0 series"))

    def test_owning_the_collection_is_a_check_not_missing(self):
        series = Series("Saga of Tests", [OwnedBook("Saga of Tests", "", author="A. Writer", asin="B000000001")])
        lines = self.once([series])
        self.assertFalse(any(line.startswith("   [MISSING]") for line in lines))
        self.assertTrue(any('you have "Saga of Tests" itself' in line for line in lines))

    def test_title_equal_to_series_name_counts_as_owned(self):
        series = Series("Saga", [OwnedBook("Saga", "")])
        catalog = [CatalogBook(1, "Saga", 1, "2000-01-01"), CatalogBook(2, "Saga Two", 2, "2001-01-01")]
        released, _ = find_missing(series, catalog, frozenset(), "2026-01-01")
        self.assertEqual([b.id for b in released], [2])

    def test_new_marker_after_first_run(self):
        self.once([owned("Saga of Tests", asin="B000000001")], CACHE_DAYS="0")
        self.once([Series("Other", [])], CACHE_DAYS="0")
        lines = self.once([owned("Saga of Tests", asin="B000000001")], CACHE_DAYS="0")
        self.assertFalse(any("NEW  http" in line for line in lines))
        extra = {"position": 6, "book": {"id": 60, "title": "Six", "release_date": "2005-01-01", "slug": "b60"}}
        with mock.patch.object(sys.modules[__name__], "CATALOG", CATALOG + [extra]):
            lines = self.once([owned("Saga of Tests", asin="B000000001")], CACHE_DAYS="0")
        self.assertIn("   [MISSING] #6 Six (2005-01-01) [60]  NEW  https://hardcover.app/books/b60", lines)


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_format(self):
        from abs_series_gaps.run import Progress
        now = [100.0]
        tracker = Progress(287, clock=lambda: now[0], now=lambda: 0)
        now[0] += 41
        self.assertRegex(tracker.at(12), r"^12/287 · 0:41 elapsed · ETA \d\d:\d\d, 16 min left$")
        now[0] += 3600
        self.assertRegex(tracker.at(100), r"^100/287 · 1:00:41 elapsed · ETA \d\d:\d\d, 1 h 53 min left$")
        self.assertEqual(tracker.at(287), "287/287 · 1:00:41 elapsed")

    def test_tick_every_ten_quiet_series_log_only(self):
        quiet = [Series(f"S{n}", [OwnedBook("T", "1", author="A")]) for n in range(25)]
        ticks, lines = [], []
        store = Store(Path(self.tmp.name) / "cache.db", 7)
        try:
            with mock.patch("abs_series_gaps.run._lookup", return_value=None), \
                    mock.patch("abs_series_gaps.run.Report.check"):
                run(quiet, settings(CONFIG_DIR=self.tmp.name), client(), store, "2026-01-01",
                    lines.append, progress=ticks.append)
        finally:
            store.close()
        self.assertEqual([t.split(" · ")[0] for t in ticks], ["-- 10/25", "-- 20/25"])
        self.assertFalse(any(line.startswith("--") for line in lines))

    def test_no_tick_when_that_series_printed_a_block(self):
        series = [Series(f"S{n}", [OwnedBook("T", "1", author="A")]) for n in range(10)]
        ticks, lines = [], []
        store = Store(Path(self.tmp.name) / "cache.db", 7)
        try:
            with mock.patch("abs_series_gaps.run._lookup", return_value=None):
                run(series, settings(CONFIG_DIR=self.tmp.name), client(), store, "2026-01-01",
                    lines.append, progress=ticks.append)
        finally:
            store.close()
        self.assertEqual(ticks, [])
        self.assertTrue(any(line.startswith("== S9 · A   [10/10 · ") for line in lines))

    def test_review_shows_header_without_position(self):
        from abs_series_gaps.run import Report
        checks = []
        report = Report(lambda line: None, checks)
        report.position = lambda: "3/9 · 0:05 elapsed"
        report.check(Series("X", [OwnedBook("T", author="A")]), ["   [CHECK]   x"])
        self.assertEqual(checks[0].lines[0], "== X · A")


class SecondRunTests(unittest.TestCase):
    """Cases from the second real run (0.3.1, Dec 2026)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def once(self, series_list, post=fake_post, **cfg):
        conf = settings(CONFIG_DIR=self.tmp.name, **cfg)
        store = Store(Path(self.tmp.name) / "cache.db", conf.cache_days)
        lines = []
        hc = client(post)
        try:
            run(series_list, conf, hc, store, "2026-01-01", lines.append)
        finally:
            store.close()
        return lines, hc.requests

    def test_folder_titles_give_title_and_number(self):
        from abs_series_gaps.text import clean_title
        self.assertEqual(clean_title("Bridge, Book 2 - Idoru"), ("Idoru", "2"))
        self.assertEqual(clean_title("William Gibson - Bridge 1 - Virtual Light"), ("Virtual Light", "1"))
        self.assertEqual(clean_title("2019 - Golden State"), ("Golden State", ""))
        self.assertEqual(clean_title("4| The Breathing Method"), ("The Breathing Method", ""))
        self.assertEqual(clean_title("Time Enough for Love - Part 1"), ("Time Enough for Love - Part 1", ""))
        item = {"media": {"metadata": {"title": "Bridge, Book 2 - Idoru", "seriesName": "Bridge"}}}
        self.assertEqual(abs_source.to_owned(item, "Bridge").sequence, "2")

    def test_suffix_variants_merge_into_one_series(self):
        def get(url, token):
            if url.endswith("/api/libraries"):
                return {"libraries": [{"id": "a", "name": "Audio", "mediaType": "book"}]}
            def item(i, name, title):
                return {"id": i, "media": {"metadata": {"title": title, "seriesName": name,
                                                        "authorName": "William Gibson"}}}
            return {"total": 2, "results": [
                {"id": "s1", "name": "William Gibson-Sprawl[1-3]", "books": [item("i1", "x", "Count Zero")]},
                {"id": "s2", "name": "Sprawl Trilogy Series", "books": [item("i2", "Sprawl Trilogy Series #1",
                                                                             "Neuromancer")]}]}
        series = abs_source.fetch_series("http://abs", "k", get=get)
        self.assertEqual(len(series), 1)
        self.assertEqual(sorted(b.title for b in series[0].books), ["Count Zero", "Neuromancer"])

    def test_one_book_in_parts_needs_no_lookup(self):
        series = Series("The Stand", [OwnedBook("The Stand", str(n), author="Stephen King") for n in (1, 2, 3)])
        lines, requests = self.once([series])
        self.assertEqual(requests, 0)
        self.assertIn("   have: #1 The Stand, #2 The Stand, #3 The Stand", lines)
        self.assertTrue(any('all 3 items are titled "The Stand"' in line for line in lines))
        series = Series("Four Past Midnight", [OwnedBook("Four Past Midnight", author="Stephen King")] * 4)
        lines, _ = self.once([series])
        self.assertIn("   have: Four Past Midnight ×4", lines)

    def test_guess_by_another_author_is_dropped(self):
        def post(url, token, body):
            if "query SearchSeries" in body["query"]:
                hit = {"document": {"id": "160275", "name": "Golden State Treasure", "author_name": "Mary Connealy"}}
                return {"data": {"search": {"results": {"hits": [hit]}}}}
            if "query Editions" in body["query"]:
                return {"data": {"editions": []}}
            return fake_post(url, token, body)
        series = Series("Golden State", [OwnedBook("Golden State", author="Ben H. Winters")])
        lines, _ = self.once([series], post)
        self.assertFalse(any("Mary Connealy" in line for line in lines))
        self.assertTrue(any("no series by this name and author" in line for line in lines))

    def test_near_name_with_same_author_is_confident(self):
        def post(url, token, body):
            if "query SearchSeries" in body["query"]:
                hit = {"document": {"id": "7", "name": "Heinlein's Juveniles", "author_name": "Robert A. Heinlein"}}
                return {"data": {"search": {"results": {"hits": [hit]}}}}
            if "query Editions" in body["query"]:
                return {"data": {"editions": []}}
            return fake_post(url, token, body)
        series = Series("Juveniles", [OwnedBook("One", "1", author="Robert A. Heinlein")])
        self.assertEqual(resolve(series, client(post)).how, "near name+author")
        lines, _ = self.once([series], post)
        self.assertTrue(any(line.startswith("   [MISSING] #2 Two") for line in lines))



class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def checks(self):
        from abs_series_gaps.run import Report
        checks = []
        report = Report(lambda line: None, checks)
        report.check(Series("Juveniles", [OwnedBook("One", "1", author="R")]),
                     ["   [CHECK]   unsure match", "             if right, add this line ..."], suggest=75924)
        report.check(Series("Golden State", [OwnedBook("Golden State", author="B")]), ["   [CHECK]   none"])
        report.check(Series("Dune: Schools", [OwnedBook("Mentats", "2", author="K")]), ["   [CHECK]   unsure"])
        report.check(Series("Other", []), ["   [CHECK]   x"])
        return checks

    def go(self, answers):
        from abs_series_gaps.review import review
        said = []
        feed = iter(answers)
        result = review(self.checks(), self.dir, client(), ask=lambda prompt: next(feed), say=said.append)
        return result, said

    def test_pin_ignore_enter_and_quit(self):
        (self.dir / "pins.txt").write_text("Existing = 1")  # no trailing newline
        result, said = self.go(["p", "i", "e", "7", "y", "q"])
        self.assertEqual(result, (2, 1))
        self.assertEqual((self.dir / "pins.txt").read_text(),
                         "Existing = 1\nJuveniles = 75924\nDune: Schools = 7\n")
        self.assertEqual((self.dir / "ignore-series.txt").read_text(), "Golden State\n")
        self.assertIn('   7 is "Saga of Tests" by A. Writer, 7 numbered books', said)
        self.assertFalse(any("add this line" in line for line in said))
        conf = settings(CONFIG_DIR=self.tmp.name)
        self.assertEqual(conf.pins["juveniles"], 75924)
        self.assertIn("golden state", conf.ignore_series)

    def test_ctrl_c_or_ctrl_d_stops_quietly(self):
        for stop in (KeyboardInterrupt, EOFError):
            said = []
            with self.subTest(stop.__name__), \
                    mock.patch.object(cli.review_module, "review", side_effect=stop), \
                    mock.patch("builtins.print", lambda *a, said=said, **k: said.append(" ".join(map(str, a)))):
                cli._review(self.checks(), self.dir, client())
            self.assertIn("\nReview stopped.", said)

    def test_enter_skips_and_bad_input_asks_again(self):
        result, _ = self.go(["", "x", "p", "", "e", "abc", "s", ""])
        self.assertEqual(result, (0, 0))
        self.assertFalse((self.dir / "pins.txt").exists())



ABS_LIBRARIES = {"libraries": [
    {"id": "a", "name": "Audiobooks", "mediaType": "book"},
    {"id": "e", "name": "Ebooks", "mediaType": "book"},
    {"id": "p", "name": "Podcasts", "mediaType": "podcast"}]}
ABS_ITEMS = {"a": 1234, "e": 56, "p": 7}


def fake_abs(url, token):
    """ABS /status, /api/me and library item totals for the key check."""
    if url.endswith("/status"):
        return {"app": "audiobookshelf", "serverVersion": "2.33.1"}
    if token == "bad":
        raise http.ApiError("HTTP 401", 401)
    if url.endswith("/api/libraries"):
        return ABS_LIBRARIES
    if "/items?" in url:
        assert "limit=1&" in url  # limit=0 would return every item
        return {"results": [], "total": ABS_ITEMS[url.split("/")[-2]]}
    return {"username": "abs-gaps"}


class PreflightTests(unittest.TestCase):
    def conf(self, **env):
        return settings(CONFIG_DIR=tempfile.gettempdir(), **env)

    def test_both_keys_ok(self):
        from abs_series_gaps import preflight
        lines = preflight.check(self.conf(), client(), get=fake_abs)
        self.assertEqual(lines, ["Audiobookshelf 2.33.1 at http://abs: key OK (user abs-gaps)",
                                 "Hardcover: key OK (user reader)",
                                 "Libraries: 1,297 items in Audiobookshelf",
                                 "   Audiobookshelf / Audiobooks: 1,234 items",
                                 "   Audiobookshelf / Ebooks: 56 items",
                                 "   Audiobookshelf / Podcasts: 7 items (podcast library, not checked)"])

    def test_library_filter_marks_unchecked_and_counting_errors_only_warn(self):
        from abs_series_gaps import preflight
        lines = preflight.check(self.conf(LIBRARIES="Audiobooks"), client(), get=fake_abs)
        self.assertIn("   Audiobookshelf / Ebooks: 56 items (not in LIBRARIES, not checked)", lines)

        def no_items(url, token):
            if "/items?" in url:
                raise http.ApiError("HTTP 500", 500)
            return fake_abs(url, token)
        lines = preflight.check(self.conf(), client(), get=no_items)
        self.assertEqual(lines[-1], "warning: could not count Audiobookshelf items: HTTP 500")

        def no_total(url, token):
            return {"results": []} if "/items?" in url else fake_abs(url, token)
        lines = preflight.check(self.conf(), client(), get=no_total)
        self.assertIn("Libraries: 0+ items in Audiobookshelf", lines)
        self.assertIn("   Audiobookshelf / Audiobooks: ? items", lines)

    def test_old_abs_warns(self):
        from abs_series_gaps import preflight
        def old(url, token):
            return {"serverVersion": "2.25.1"} if url.endswith("/status") else {"username": "abs-gaps"}
        self.assertIn("older than 2.26.0", preflight.check(self.conf(), client(), get=old)[1])

    def test_rejected_keys_are_key_problems(self):
        from abs_series_gaps import preflight
        with self.assertRaises(preflight.KeyProblem) as caught:
            preflight.check(self.conf(ABS_API_KEY="bad"), client(), get=fake_abs)
        self.assertIn("ABS_API_KEY", str(caught.exception))

        def expired(url, token, body):
            return {"errors": [{"message": "JWTExpired", "extensions": {"code": "invalid-jwt"}}]}
        with self.assertRaises(preflight.KeyProblem) as caught:
            preflight.check(self.conf(), client(expired), get=fake_abs)
        self.assertIn("HARDCOVER_TOKEN", str(caught.exception))

    def test_unreachable_abs_is_retryable(self):
        from abs_series_gaps import preflight
        def down(url, token):
            raise http.ApiError("URLError: Connection refused")
        with self.assertRaises(http.ApiError) as caught:
            preflight.check(self.conf(), client(), get=down)
        self.assertNotIsInstance(caught.exception, preflight.KeyProblem)
        self.assertIn("check ABS_URL and port", str(caught.exception))



class DebugLogReplayTests(unittest.TestCase):
    """Hardcover replies from a DEBUG run on a real library (Dec 2026), trimmed."""

    @staticmethod
    def hardcover(by_name=None, search=None, editions=None, books=None):
        by_name, search, books = by_name or {}, search or {}, books or {}

        def post(url, token, body):
            q, v = body["query"], body["variables"]
            if "query Editions" in q:
                return {"data": {"editions": editions or []}}
            if "query SeriesByName" in q:
                return {"data": {"series": by_name.get(v["name"], [])}}
            if "query SearchSeries" in q:
                hits = [{"document": d} for d in search.get(v["query"], [])]
                return {"data": {"search": {"results": {"hits": hits}}}}
            sid = v["id"]
            name, author, entries = books[sid]
            rows = [{"position": p, "book": {"id": i, "title": t, "release_date": "2000-01-01", "slug": f"b{i}"}}
                    for p, i, t in entries]
            return {"data": {"series": [{"id": sid, "name": name, "slug": f"s{sid}",
                                         "author": {"name": author} if author else None, "book_series": rows}]}}
        return client(post)

    def test_empty_duplicates_skipped_and_suffix_retried(self):
        gibson = {"author_name": "William Gibson"}
        hc = self.hardcover(
            search={"Bridge Trilogy": [{**gibson, "id": "297827", "name": "Bridge Trilogy", "books_count": 0}],
                    "Bridge": [{**gibson, "id": "5000", "name": "Bridge", "books_count": 3}]},
            books={5000: ("Bridge", "William Gibson", [(1, 1, "Virtual Light"), (2, 2, "Idoru"),
                                                        (3, 3, "All Tomorrow's Parties")])})
        series = Series("Bridge Trilogy", [OwnedBook("Virtual Light", "1", author="William Gibson")])
        match = resolve(series, hc)
        self.assertEqual((match.series_id, match.confident), (5000, True))

    def test_co_author_counts(self):
        hc = self.hardcover(by_name={"DUNE: The Schools of Dune Trilogy": [
            {"id": 322596, "name": "DUNE: The Schools of Dune Trilogy", "author": {"name": "Brian Herbert"}}]})
        series = Series("DUNE: The Schools of Dune Trilogy",
                        [OwnedBook("Mentats of Dune", "2", author="Kevin J. Anderson, Brian Herbert")])
        self.assertEqual(resolve(series, hc).how, "name+author")

    def test_name_match_without_your_books_is_reviewed(self):
        from abs_series_gaps.run import _lookup
        edition = {"book": {"id": 376371, "book_series": [
            {"series": {"id": 50902, "name": "The Great Schools of Dune", "canonical_id": None}}]}}
        hc = self.hardcover(
            editions=[edition],
            by_name={"The Dune Sequence": [{"id": 175091, "name": "The Dune Sequence",
                                            "author": {"name": "Brian Herbert"}}]},
            books={175091: ("The Dune Sequence", "Brian Herbert", [(4, 9, "God Emperor of Dune")]),
                   50902: ("The Great Schools of Dune", None, [(1, 266174, "Sisterhood of Dune"),
                                                                (2, 376371, "Mentats of Dune")])})
        series = Series("The Dune Sequence", [OwnedBook("Mentats of Dune", "5", asin="B00IOTH6UG",
                                                        author="Brian Herbert, Kevin J. Anderson")])
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / "c.db", 7)
            try:
                found = _lookup(series, settings(CONFIG_DIR=d), hc, store)
            finally:
                store.close()
        self.assertEqual((found.match.series_id, found.match.confident), (50902, False))
        self.assertEqual(found.name, "The Great Schools of Dune")



class RedactionTests(unittest.TestCase):
    ABS_KEY = "abs-key-0123456789abcdef"
    HC_KEY = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl"

    def setUp(self):
        from abs_series_gaps import redact
        self.redact = redact
        self.addCleanup(redact._known.clear)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def assertClean(self, text):
        for secret in (self.ABS_KEY, self.HC_KEY, "eyJ", "s3cr3t-value-123"):
            self.assertNotIn(secret, text)

    def test_configured_keys_are_masked_everywhere(self):
        settings(CONFIG_DIR=self.tmp.name, ABS_API_KEY=self.ABS_KEY, HARDCOVER_TOKEN="Bearer " + self.HC_KEY)
        text = f"url?key={self.ABS_KEY} header Bearer {self.HC_KEY} raw {self.HC_KEY}"
        self.assertClean(self.redact.redact(text))

    def test_keys_from_files_are_masked(self):
        key_file = Path(self.tmp.name) / "abs_key"
        key_file.write_text(self.ABS_KEY + "\n")
        settings(CONFIG_DIR=self.tmp.name, ABS_API_KEY="", ABS_API_KEY_FILE=str(key_file))
        self.assertEqual(self.redact.redact(f"x {self.ABS_KEY} y"), "x [redacted] y")

    def test_credential_fields_jwts_and_bearer(self):
        reply = ('{"username":"abs-gaps","token":"abc","accessToken":"def","refresh_token":"ghi",'
                 '"apiKey":"jkl","password":"s3cr3t-value-123","sessionId":"mno","nested":{"x":"'
                 + self.HC_KEY + '"},"note":"Authorization: Bearer opaque-123"}')
        text = self.redact.redact(reply)
        self.assertClean(text)
        for leaked in ('"abc"', '"def"', '"ghi"', '"jkl"', '"mno"', "opaque-123"):
            self.assertNotIn(leaked, text)
        self.assertIn('"username":"abs-gaps"', text)

    def test_ordinary_text_is_untouched(self):
        line = "   [MISSING] #6 A Court of Splintered Harmony (2026-10-27) [430559]  https://hardcover.app/books/x"
        self.assertEqual(self.redact.redact(line), line)

    def test_short_values_are_not_registered(self):
        self.redact.add_secret("k")
        self.assertEqual(self.redact.redact("keep this"), "keep this")

    def test_api_error_messages_are_masked(self):
        self.redact.add_secret(self.ABS_KEY)
        err = http.ApiError(f'HTTP 401 from u {{"token":"x","echo":"{self.ABS_KEY}"}}', 401)
        self.assertClean(str(err))

    def test_stream_masks_prints_and_tracebacks(self):
        import io
        import traceback
        self.redact.add_secret(self.ABS_KEY)
        buffer = io.StringIO()
        stream = self.redact.Stream(buffer)
        print(f"key is {self.ABS_KEY}", file=stream)
        try:
            raise RuntimeError(f"failed with {self.HC_KEY}")
        except RuntimeError:
            traceback.print_exc(file=stream)
        self.assertClean(buffer.getvalue())
        self.assertIn("[redacted]", buffer.getvalue())

    def test_report_file_is_masked(self):
        self.redact.add_secret(self.ABS_KEY)
        path = Path(self.tmp.name) / "report.txt"
        cli._write_report(path, [f"line with {self.ABS_KEY}"])
        self.assertEqual(path.read_text(), "line with [redacted]\n")

    def test_debug_output_is_masked(self):
        self.redact.add_secret(self.ABS_KEY)
        logged = []
        with mock.patch.object(http, "DEBUG", True), \
                mock.patch("builtins.print", lambda *a, **k: logged.append(" ".join(map(str, a)))):
            http._debug(f'<- 200 {{"token":"{self.HC_KEY}","echo":"{self.ABS_KEY}"}}')
        self.assertClean(logged[0])



class RunOnceBase(unittest.TestCase):
    """run_once end to end with ABS and Hardcover stubbed at the module boundary."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        env = {"ABS_URL": "http://abs", "ABS_API_KEY": "k", "HARDCOVER_TOKEN": "h",
               "CONFIG_DIR": self.tmp.name}
        for patcher in (mock.patch.dict(os.environ, env, clear=True),
                        mock.patch("builtins.print"),
                        mock.patch.object(cli.abs_source, "fetch_series",
                                          return_value=[owned("Saga of Tests ü", asin="B000000001")]),
                        mock.patch.object(cli.preflight, "request_json", fake_abs)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def go(self, post=fake_post):
        with mock.patch.object(cli, "Hardcover", lambda token: client(post)):
            return cli.run_once()


class RunOnceTests(RunOnceBase):
    def test_complete_run_writes_utf8_report(self):
        self.assertEqual(self.go(), 0)
        report = (self.dir / "report.txt").read_text(encoding="utf-8")
        self.assertIn("Saga of Tests ü", report)
        self.assertFalse((self.dir / "report.txt.partial").exists())

    def test_expired_key_keeps_old_report_and_records_nothing(self):
        self.assertEqual(self.go(), 0)
        before = (self.dir / "report.txt").read_text()

        def expired(url, token, body):
            return {"errors": [{"message": "JWTExpired", "extensions": {"code": "invalid-jwt"}}]}
        os.environ["CACHE_DAYS"] = "0"  # force lookups
        self.assertEqual(self.go(expired), 2)  # caught by the key check: configuration error
        self.assertEqual((self.dir / "report.txt").read_text(), before)
        db = sqlite3.connect(self.dir / "cache.db")
        self.assertEqual(db.execute("SELECT count(*) FROM runs").fetchone()[0], 1)
        db.close()

    def test_second_run_is_skipped_while_first_holds_lock(self):
        held = cli._lock(self.dir)
        try:
            self.assertEqual(self.go(), 1)
            self.assertFalse((self.dir / "report.txt").exists())
        finally:
            held.close()
        self.assertEqual(self.go(), 0)

    def test_database_errors_abort_instead_of_crashing(self):
        with mock.patch.object(Store, "finish", side_effect=sqlite3.OperationalError("disk full")):
            self.assertEqual(self.go(), 1)
        self.assertTrue((self.dir / "report.txt").exists())  # report first, NEW retried next run

    def test_unexpected_error_does_not_escape(self):
        with mock.patch.object(cli, "run", side_effect=RuntimeError("boom")), \
                mock.patch("traceback.print_exc"):
            self.assertEqual(self.go(), 1)

    def test_fresh_deletes_database_then_runs(self):
        self.assertEqual(self.go(), 0)
        (self.dir / "cache.db-journal").write_text("x")
        with mock.patch.object(cli, "Hardcover", lambda token: client()):
            self.assertEqual(cli.run_once(fresh=True), 0)
        self.assertFalse((self.dir / "cache.db-journal").exists())
        db = sqlite3.connect(self.dir / "cache.db")
        self.assertEqual(db.execute("SELECT count(*) FROM runs").fetchone()[0], 1)
        db.close()

    def test_fresh_waits_for_nothing_while_service_runs(self):
        self.assertEqual(self.go(), 0)
        held = cli._lock(self.dir)
        try:
            self.assertEqual(cli.run_once(fresh=True), 1)
            self.assertTrue((self.dir / "cache.db").exists())  # not deleted under a running service
        finally:
            held.close()

    def test_rejected_key_stops_before_reading_library(self):
        os.environ["ABS_API_KEY"] = "bad"
        with mock.patch.object(cli.abs_source, "fetch_series") as fetch:
            self.assertEqual(self.go(), 2)
        fetch.assert_not_called()
        self.assertFalse((self.dir / "report.txt").exists())

    def test_run_logs_key_check(self):
        self.assertEqual(self.go(), 0)
        report = (self.dir / "report.txt").read_text()
        self.assertIn("Audiobookshelf 2.33.1 at http://abs: key OK (user abs-gaps)", report)
        self.assertIn("Hardcover: key OK (user reader)", report)

    def test_check_option(self):
        with mock.patch.object(cli, "Hardcover", lambda token: client()):
            self.assertEqual(cli.main(os.environ, argv=["--check"]), 0)
            os.environ["ABS_API_KEY"] = "bad"
            self.assertEqual(cli.main(os.environ, argv=["--check"]), 2)
        self.assertFalse((self.dir / "report.txt").exists())

    def test_unopenable_cache_is_configuration_error(self):
        (self.dir / "cache.db").mkdir()
        self.assertEqual(self.go(), 2)


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def go(self, interval, statuses, clock=None):
        waits = []
        env = {"RUN_INTERVAL_HOURS": interval, "CONFIG_DIR": self.tmp.name}
        with mock.patch.object(cli, "run_once", side_effect=statuses), mock.patch("builtins.print"):
            status = cli.main(env, waits.append, clock or __import__("time").time)
        return status, waits

    def record_run(self, at):
        store = Store(Path(self.tmp.name) / "cache.db", 7, clock=lambda: at)
        store.finish()

    def test_one_shot(self):
        self.assertEqual(self.go("", [1]), (1, []))

    def test_loop_survives_failed_run(self):
        self.assertEqual(self.go("5", [1, 0, 2]), (2, [900] + [3600] * 5))

    def test_restart_waits_for_rest_of_interval(self):
        self.record_run(1_000_000)
        with mock.patch.object(cli, "check_keys", return_value=0) as check:
            self.assertEqual(self.go("5", [2], lambda: 1_000_000 + 3600), (2, [3600] * 4))
        check.assert_called_once()

    def test_restart_with_bad_key_stops_instead_of_waiting(self):
        self.record_run(1_000_000)
        with mock.patch.object(cli, "check_keys", return_value=2):
            self.assertEqual(self.go("5", [], lambda: 1_000_000 + 3600), (2, []))

    def test_restart_with_unreachable_service_still_waits(self):
        self.record_run(1_000_000)
        with mock.patch.object(cli, "check_keys", return_value=1):
            self.assertEqual(self.go("5", [2], lambda: 1_000_000 + 3600), (2, [3600] * 4))

    def test_run_on_start_skips_the_wait(self):
        self.record_run(1_000_000)
        env = {"RUN_INTERVAL_HOURS": "5", "CONFIG_DIR": self.tmp.name, "RUN_ON_START": "true"}
        waits = []
        with mock.patch.object(cli, "run_once", side_effect=[2]), mock.patch("builtins.print"):
            self.assertEqual(cli.main(env, waits.append, lambda: 1_000_000 + 3600), 2)
        self.assertEqual(waits, [])
        with mock.patch("builtins.print"):
            self.assertEqual(cli.main({**env, "RUN_ON_START": "sometimes"}), 2)

    def test_wait_logs_hours_left(self):
        self.record_run(1_000_000)
        waits, lines = [], []
        env = {"RUN_INTERVAL_HOURS": "3", "CONFIG_DIR": self.tmp.name}
        with mock.patch.object(cli, "check_keys", return_value=0), \
                mock.patch.object(cli, "run_once", side_effect=[2]), \
                mock.patch("builtins.print", side_effect=lambda *a, **k: lines.append(a[0])):
            cli.main(env, waits.append, lambda: 1_000_000 + 1800)
        # The odd half hour first, then whole hours, one line after each.
        self.assertEqual(waits, [1800, 3600, 3600])
        waiting = [line for line in lines if line.startswith("Waiting:")]
        self.assertEqual(len(waiting), 2)
        self.assertIn("next run in 2 hours, at ", waiting[0])
        self.assertIn("next run in 1 hour, at ", waiting[1])

    def test_loop_touches_health_file_while_waiting(self):
        alive = Path(self.tmp.name) / ".alive"
        seen = []
        env = {"RUN_INTERVAL_HOURS": "2", "CONFIG_DIR": self.tmp.name}

        def sleep(seconds):
            # Each hour of waiting starts with a fresh touch.
            seen.append(alive.exists())
            alive.unlink()

        with mock.patch.object(cli, "run_once", side_effect=[0, 2]), mock.patch("builtins.print"):
            self.assertEqual(cli.main(env, sleep), 2)
        self.assertEqual(seen, [True, True])
        self.assertTrue(alive.exists())

    def test_restart_after_interval_runs_now(self):
        self.record_run(1_000_000)
        self.assertEqual(self.go("5", [2], lambda: 1_000_000 + 6 * 3600), (2, []))

    def test_last_run_in_future_runs_now(self):
        self.record_run(1_000_000)
        self.assertEqual(self.go("5", [2], lambda: 1_000_000 - 60), (2, []))

    def test_unknown_timezone(self):
        with mock.patch("builtins.print"):
            self.assertEqual(cli.main({"TZ": "America/Pittsburg"}), 2)

    def test_stamp_has_date_time_and_zone(self):
        self.assertRegex(cli.stamp(), r"^\d{4}-\d\d-\d\d \d\d:\d\d \S+$")

    def test_flags_run_once_even_in_loop_mode(self):
        waits = []
        with mock.patch.object(cli, "run_once", return_value=0) as once, mock.patch("builtins.print"):
            self.assertEqual(cli.main({"RUN_INTERVAL_HOURS": "24", "CONFIG_DIR": self.tmp.name},
                                      waits.append, argv=["--fresh"]), 0)
        once.assert_called_once_with(fresh=True, interactive=False)
        self.assertEqual(waits, [])
        with mock.patch("builtins.print"):
            self.assertEqual(cli.main({}, argv=["--bogus"]), 2)
        with mock.patch("builtins.print"), mock.patch("sys.stdin.isatty", return_value=False):
            self.assertEqual(cli.main({}, argv=["--review"]), 2)

    def test_bad_interval(self):
        for bad in ("1h", "²", "9999999999"):
            with self.subTest(bad):
                self.assertEqual(self.go(bad, []), (2, []))


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_missing_file_is_unhealthy(self):
        self.assertEqual(health.check(self.dir)[0], 1)

    def test_fresh_and_stale(self):
        health.touch(self.dir)
        mtime = (self.dir / health.NAME).stat().st_mtime
        self.assertEqual(health.check(self.dir, lambda: mtime + 60), (0, "healthy: alive 1 min ago"))
        status, message = health.check(self.dir, lambda: mtime + health.MAX_AGE + 1)
        self.assertEqual(status, 1)
        self.assertIn("no sign of life for 2.0 hours", message)

    def test_unwritable_directory_does_not_raise(self):
        health.touch(self.dir / "missing")

    def test_cli_health_skips_config(self):
        health.touch(self.dir)
        with mock.patch("builtins.print"):
            self.assertEqual(cli.main({"CONFIG_DIR": self.tmp.name, "TZ": "Nowhere/Bogus"},
                                      argv=["--health"]), 0)
            self.assertEqual(cli.main({"CONFIG_DIR": str(self.dir / "none")}, argv=["--health"]), 1)

    def test_run_beats_before_each_series(self):
        beats = []
        store = Store(self.dir / "cache.db", 7)
        with mock.patch("abs_series_gaps.run.resolve", return_value=None):
            run([owned("A"), owned("B"), owned("C")], settings(CONFIG_DIR=self.tmp.name), client(),
                store, "2026-01-01", lambda line: None, beat=lambda: beats.append(1))
        store.close()
        self.assertEqual(len(beats), 3)

def calibre_library(directory, books):
    """A metadata.db with the Calibre tables this tool reads.

    books: (title, series, index, [authors], [formats], {identifier type: value}).
    """
    db = sqlite3.connect(Path(directory) / "metadata.db")
    db.executescript("""
        CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, series_index REAL DEFAULT 1.0);
        CREATE TABLE authors (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_authors_link (id INTEGER PRIMARY KEY, book INTEGER, author INTEGER);
        CREATE TABLE series (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_series_link (id INTEGER PRIMARY KEY, book INTEGER, series INTEGER);
        CREATE TABLE data (id INTEGER PRIMARY KEY, book INTEGER, format TEXT, name TEXT);
        CREATE TABLE identifiers (id INTEGER PRIMARY KEY, book INTEGER, type TEXT, val TEXT);
    """)
    authors, series = {}, {}
    for title, name, index, names, formats, ids in books:
        book = db.execute("INSERT INTO books (title, series_index) VALUES (?, ?)", (title, index)).lastrowid
        for author in names:
            if author not in authors:
                authors[author] = db.execute("INSERT INTO authors (name) VALUES (?)", (author,)).lastrowid
            db.execute("INSERT INTO books_authors_link (book, author) VALUES (?, ?)", (book, authors[author]))
        if name:
            if name not in series:
                series[name] = db.execute("INSERT INTO series (name) VALUES (?)", (name,)).lastrowid
            db.execute("INSERT INTO books_series_link (book, series) VALUES (?, ?)", (book, series[name]))
        for fmt in formats:
            db.execute("INSERT INTO data (book, format, name) VALUES (?, ?, 'f')", (book, fmt))
        for kind, value in ids.items():
            db.execute("INSERT INTO identifiers (book, type, val) VALUES (?, ?, ?)", (book, kind, value))
    db.commit()
    db.close()


class CalibreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        calibre_library(self.dir, [
            ("Idoru", "Bridge", 2.0, ["William Gibson"], ["EPUB"], {"isbn": "978-0-425-15864-6"}),
            ("Virtual Light", "Bridge", 1.0, ["William Gibson"], ["EPUB", "M4B"], {"amazon": "b000fc1jk8"}),
            ("Wishlist Only", "Bridge", 3.0, ["William Gibson"], [], {}),
            ("Standalone", None, 1.0, ["Someone"], ["EPUB"], {}),
            ("Half", "William Gibson-Sprawl[1-3]", 2.5, ["William Gibson"], ["PDF"], {"mobi-asin": "nope"}),
            ("Dune Messiah", "Dune", 2.0, ["Frank Herbert", "Ghost Writer"], ["AZW3"], {}),
        ])

    def test_reads_series_books_identifiers_and_formats(self):
        found = {s.name: s for s in calibre_source.read(self.tmp.name)}
        self.assertEqual(set(found), {"Bridge", "Sprawl", "Dune"})  # standalone skipped, name cleaned
        bridge = {b.title: b for b in found["Bridge"].books}
        self.assertEqual(set(bridge), {"Idoru", "Virtual Light"})  # no file: wishlist, not owned
        self.assertEqual(bridge["Idoru"].isbn, "9780425158646")
        self.assertEqual(bridge["Idoru"].sequence, "2")
        self.assertEqual(bridge["Idoru"].formats, frozenset({"ebook"}))
        self.assertEqual(bridge["Virtual Light"].asin, "B000FC1JK8")
        self.assertEqual(bridge["Virtual Light"].formats, frozenset({"audio", "ebook"}))
        sprawl = found["Sprawl"]
        self.assertEqual((sprawl.books[0].sequence, sprawl.books[0].asin), ("2.5", ""))
        self.assertEqual(sprawl.raw_names, {"William Gibson-Sprawl[1-3]"})
        self.assertEqual(found["Dune"].books[0].author, "Frank Herbert, Ghost Writer")

    def test_database_file_path_also_works(self):
        self.assertEqual(len(calibre_source.read(self.dir / "metadata.db")), 3)

    def test_missing_or_foreign_library_is_configuration_error(self):
        with self.assertRaises(calibre_source.LibraryMissing):
            calibre_source.read(self.dir / "nowhere")
        other = self.dir / "other.db"
        sqlite3.connect(other).close()
        with self.assertRaises(calibre_source.LibraryMissing):
            calibre_source.read(other)

    def test_never_writes_to_the_library(self):
        before = (self.dir / "metadata.db").read_bytes()
        calibre_source.read(self.tmp.name)
        self.assertEqual((self.dir / "metadata.db").read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["metadata.db"])

    def test_config_calibre_only_and_pairs(self):
        conf = config.load({"HARDCOVER_TOKEN": "h", "CALIBRE_LIBRARY": f"{self.tmp.name};/b"})
        self.assertFalse(conf.uses_abs)
        self.assertEqual(conf.calibre_libraries, [self.tmp.name, "/b"])
        with self.assertRaises(ValueError) as caught:
            config.load({"HARDCOVER_TOKEN": "h"})
        self.assertIn("CALIBRE_LIBRARY", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            config.load({"HARDCOVER_TOKEN": "h", "CALIBRE_LIBRARY": "/c", "ABS_URL": "http://abs"})
        self.assertIn("ABS_API_KEY", str(caught.exception))

    def test_preflight_calibre_only_never_calls_abs(self):
        conf = config.load({"HARDCOVER_TOKEN": "h", "CALIBRE_LIBRARY": self.tmp.name})

        def no_abs(url, token):
            raise AssertionError("ABS contacted")
        lines = preflight_module.check(conf, client(), get=no_abs)
        # 5 books have a file (the standalone counts in the total, the wishlist entry doesn't).
        self.assertEqual(lines, ["Hardcover: key OK (user reader)",
                                 "Libraries: 5 items in Calibre",
                                 f"   Calibre {self.tmp.name}: 5 books (4 in 3 series)"])
        # Calibre only and nothing there: nothing to read, configuration error.
        conf.calibre_libraries = [str(self.dir / "gone")]
        with self.assertRaises(preflight_module.KeyProblem):
            preflight_module.check(conf, client(), get=no_abs)
        # Another library still there: warn and go on.
        conf.calibre_libraries = [str(self.dir / "gone"), self.tmp.name]
        lines = preflight_module.check(conf, client(), get=no_abs)
        self.assertTrue(lines[0].startswith("warning: CALIBRE_LIBRARY: no metadata.db at"))
        self.assertEqual(len(calibre_source.fetch_series([self.tmp.name])), 3)

    def test_totals_with_both_sources(self):
        conf = settings(CALIBRE_LIBRARY=self.tmp.name)
        lines = preflight_module.check(conf, client(), get=fake_abs)
        self.assertIn("Libraries: 1,302 items (Audiobookshelf 1,297, Calibre 5)", lines)
        self.assertEqual(lines[-1], f"   Calibre {self.tmp.name}: 5 books (4 in 3 series)")

    def test_missing_calibre_with_abs_warns_and_keeps_going(self):
        conf = settings(CALIBRE_LIBRARY=str(self.dir / "gone"))
        lines = preflight_module.check(conf, client(), get=fake_abs)
        self.assertEqual(lines[0], "Audiobookshelf 2.33.1 at http://abs: key OK (user abs-gaps)")
        self.assertIn("skipping it", lines[1])
        self.assertEqual(lines[2], "Hardcover: key OK (user reader)")
        self.assertEqual(cli.active_sources(conf), {"abs"})  # what the run then reads

    def test_calibre_formats(self):
        for name in ("M4B", "mp3", "AAX", "oga", "AIFF", "MKA"):
            self.assertEqual(calibre_source._formats([name]), frozenset({"audio"}), name)
        for name in ("EPUB", "azw3", "PDF", "CBZ", "KFX"):
            self.assertEqual(calibre_source._formats([name]), frozenset({"ebook"}), name)

    def test_abs_formats(self):
        self.assertEqual(abs_source.formats({"numAudioFiles": 1}), frozenset({"audio"}))
        self.assertEqual(abs_source.formats({"numAudioFiles": 0, "ebookFormat": "epub"}),
                         frozenset({"ebook"}))
        self.assertEqual(abs_source.formats({"numTracks": 3, "ebookFormat": "pdf"}),
                         frozenset({"audio", "ebook"}))
        self.assertEqual(abs_source.formats({}), frozenset())

    def test_merged_library_tags_formats_once_per_title(self):
        audio = [Series("Bridge Trilogy", [OwnedBook("Idoru", "2", author="William Gibson",
                                                     formats=frozenset({"audio"}), source="ABS")])]
        audio[0].raw_names.add("Bridge Trilogy")
        series = merge(audio, calibre_source.read(self.tmp.name))
        bridge = next(s for s in series if s.name == "Bridge Trilogy")
        self.assertEqual(bridge.raw_names, {"Bridge Trilogy", "Bridge"})
        have = _have(bridge, True)
        self.assertEqual(have, "   have (audio+ebook): #1 Virtual Light, #2 Idoru")
        self.assertEqual(_have(bridge, False), "   have: #1 Virtual Light, #2 Idoru")
        self.assertEqual(_have(bridge, True, True),
                         "   have: #1 Virtual Light (Calibre audio+ebook), #2 Idoru (ABS audio + Calibre ebook)")
        self.assertEqual(_have(bridge, False, True), "   have: #1 Virtual Light (Calibre), #2 Idoru (ABS + Calibre)")
        # One kind for the whole series: tagged once, parts still counted.
        same = Series("Saga", [OwnedBook("One", "1", formats=frozenset({"audio"}), source="ABS"),
                               OwnedBook("Two", "2", formats=frozenset({"audio"}), source="ABS"),
                               OwnedBook("Two", "2", formats=frozenset({"audio"}), source="ABS")])
        self.assertEqual(_have(same, True, True), "   have (ABS audio): #1 One, #2 Two ×2")
        self.assertEqual(_have(same, False, False), "   have: #1 One, #2 Two ×2")

    def test_sources_are_recorded_per_run(self):
        path = self.dir / "cache.db"
        self.assertIsNone(Store.last_sources(path))
        legacy = sqlite3.connect(path)
        legacy.execute("CREATE TABLE runs (at REAL)")
        legacy.execute("INSERT INTO runs VALUES (1)")
        legacy.commit()
        legacy.close()
        self.assertEqual(Store.last_sources(path), {"abs"})  # before 0.4.1: ABS only
        store = Store(path, 7)
        store.finish({"abs", f"calibre:{self.tmp.name}"})
        self.assertEqual(Store.last_sources(path), {"abs", f"calibre:{self.tmp.name}"})

    def test_added_source_runs_now_instead_of_waiting(self):
        conf_dir = self.dir / "config"
        conf_dir.mkdir()
        store = Store(conf_dir / "cache.db", 7, clock=lambda: 1_000_000)
        store.finish({"abs"})
        env = {"ABS_URL": "http://abs", "ABS_API_KEY": "k", "HARDCOVER_TOKEN": "h",
               "RUN_INTERVAL_HOURS": "24", "CONFIG_DIR": str(conf_dir)}
        for extra, expected in (({}, [3600] * 23), ({"CALIBRE_LIBRARY": self.tmp.name}, []),
                                ({"CALIBRE_LIBRARY": str(self.dir / "gone")}, [3600] * 23)):
            waits = []
            with mock.patch.object(cli, "check_keys", return_value=0), \
                    mock.patch.object(cli, "run_once", side_effect=[2]), mock.patch("builtins.print"):
                cli.main({**env, **extra}, waits.append, lambda: 1_000_000 + 3600)
            self.assertEqual(waits, expected, extra)

    def test_first_run_with_new_source_has_no_new_markers(self):
        conf_dir = self.dir / "config"
        env = {"ABS_URL": "http://abs", "ABS_API_KEY": "k", "HARDCOVER_TOKEN": "h",
               "CONFIG_DIR": str(conf_dir)}
        abs_series = [owned("Saga of Tests", asin="B000000001")]
        with mock.patch.object(cli, "Hardcover", lambda token: client()), mock.patch("builtins.print"), \
                mock.patch.object(cli.abs_source, "fetch_series", return_value=abs_series), \
                mock.patch.object(cli.preflight, "request_json", fake_abs):
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(cli.run_once(), 0)
            with mock.patch.dict(os.environ, {**env, "CALIBRE_LIBRARY": self.tmp.name}, clear=True):
                self.assertEqual(cli.run_once(), 0)
                report = (conf_dir / "report.txt").read_text()
                self.assertIn(f"First run with Calibre {self.tmp.name}: no NEW markers this run", report)
                self.assertIn("Audiobookshelf: 1 book in 1 series", report)
                self.assertIn("Both sources merged: 4 series to check", report)
                self.assertNotIn("  NEW", report)
                self.assertEqual(cli.run_once(), 0)  # recorded: an ordinary run now
                self.assertNotIn("First run with", (conf_dir / "report.txt").read_text())

    def test_run_once_calibre_only(self):
        env = {"HARDCOVER_TOKEN": "h", "CALIBRE_LIBRARY": self.tmp.name,
               "CONFIG_DIR": str(self.dir / "config")}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("builtins.print"), \
                mock.patch.object(cli, "Hardcover", lambda token: client()), \
                mock.patch.object(cli.abs_source, "fetch_series", side_effect=AssertionError("ABS used")):
            self.assertEqual(cli.run_once(), 0)
        report = (self.dir / "config" / "report.txt").read_text()
        self.assertIn("Summary: 3 series", report)


if __name__ == "__main__":
    unittest.main()


class Receiver:
    """Local HTTP server recording POSTs; `codes` are the statuses to answer, in order (then 200)."""

    def __init__(self, codes=()):
        import http.server
        import threading
        self.posts, self.gets, self.codes = [], [], list(codes)
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.posts.append((self.path, dict(self.headers), json.loads(body)))
                code = outer.codes.pop(0) if outer.codes else 200
                self.send_response(code)
                if 300 <= code < 400:
                    self.send_header("Location", f"{outer.url}/moved/secret-path")
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def do_GET(self):
                # Answers 200 like a web UI would, so a POST turned into a GET looks delivered.
                outer.gets.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


class NotifyTests(unittest.TestCase):
    def setUp(self):
        self.rx = Receiver()
        self.addCleanup(self.rx.close)
        # Local server: no proxy from the environment.
        patcher = mock.patch.dict(os.environ, {"no_proxy": "*", "NO_PROXY": "*"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def load(self, **env):
        from abs_series_gaps import notify
        return notify.load(env, config._secret)

    BOOK = {"kind": "missing", "new": True, "series": "Sprawl", "author": "William Gibson",
            "position": 3.0, "title": "Mona Lisa Overdrive", "release_date": "1988-10-01",
            "hardcover_id": 3, "url": "https://hardcover.app/books/mlo"}

    def test_settings_validation(self):
        self.assertEqual(self.load().targets, [])
        self.assertEqual(self.load().on, "new")
        for env, word in ((dict(NTFY_URL="ntfy.sh/topic"), "NTFY_URL"),
                          (dict(NTFY_URL="https://ntfy.sh/"), "topic"),
                          (dict(APPRISE_TARGETS="discord://a/b"), "APPRISE_URL"),
                          (dict(NOTIFY_ON="sometimes"), "NOTIFY_ON"),
                          (dict(NOTIFY_ERRORS="maybe"), "NOTIFY_ERRORS")):
            with self.subTest(env), self.assertRaises(ValueError) as caught:
                self.load(**env)
            self.assertIn(word, str(caught.exception))
        # Part of the normal config load: a bad value is a configuration error.
        with self.assertRaises(ValueError):
            settings(NOTIFY_ON="x")

    def test_all_three_targets_receive_the_message(self):
        from abs_series_gaps import notify
        conf = self.load(NTFY_URL=f"{self.rx.url}/sub/books", NTFY_TOKEN="tk_secretsecret",
                         APPRISE_URL=f"{self.rx.url}/notify/abs", APPRISE_TAG="books",
                         WEBHOOK_URL=f"{self.rx.url}/hook/tokentokentoken")
        logged = []
        message = notify.for_run(conf, [self.BOOK], "Summary: 1 series", {"missing": 1})
        self.assertEqual(notify.send(conf, message, logged.append, sleep=lambda s: None), 0)
        ntfy, apprise, hook = self.rx.posts
        self.assertEqual(ntfy[0], "/sub/")  # JSON publish goes to the server root, topic in body
        self.assertEqual(ntfy[1]["Authorization"], "Bearer tk_secretsecret")
        self.assertEqual(ntfy[2]["topic"], "books")
        self.assertEqual(ntfy[2]["title"], "abs-series-gaps: 1 new missing book in 1 series")
        self.assertIn("Sprawl · #3 Mona Lisa Overdrive (1988-10-01)\nhttps://hardcover.app/books/mlo",
                      ntfy[2]["message"])
        self.assertEqual((apprise[0], apprise[2]["tag"], apprise[2]["type"]), ("/notify/abs", "books", "info"))
        self.assertNotIn("urls", apprise[2])
        self.assertEqual(hook[2]["event"], "new")
        self.assertEqual(hook[2]["books"][0]["hardcover_id"], 3)
        self.assertEqual(logged, ["Notified: ntfy, Apprise, webhook (new)"])

    def test_stateless_apprise_sends_urls_and_they_are_redacted(self):
        from abs_series_gaps import notify, redact
        conf = self.load(APPRISE_URL=f"{self.rx.url}/notify", APPRISE_TARGETS="tgram://bottoken123/chat9")
        notify.send(conf, notify.test(), lambda line: None)
        self.assertEqual(self.rx.posts[0][2]["urls"], "tgram://bottoken123/chat9")
        self.assertNotIn("bottoken123", redact.redact("sent to tgram://bottoken123/chat9"))

    def test_retries_server_errors_but_not_client_errors(self):
        from abs_series_gaps import notify
        conf = self.load(WEBHOOK_URL=f"{self.rx.url}/hook")
        self.rx.codes = [500, 503]
        sleeps = []
        self.assertEqual(notify.send(conf, notify.test(), lambda line: None, sleep=sleeps.append), 0)
        self.assertEqual((len(self.rx.posts), sleeps), (3, [2, 4]))
        self.rx.codes, logged = [403], []
        self.assertEqual(notify.send(conf, notify.test(), logged.append, sleep=sleeps.append), 1)
        self.assertEqual(len(self.rx.posts), 4)
        self.assertTrue(logged[0].startswith("warning: webhook notification failed: HTTP 403"))

    def test_unreachable_target_only_warns(self):
        from abs_series_gaps import notify
        conf = self.load(NTFY_URL="http://127.0.0.1:9/topic")
        logged = []
        self.assertEqual(notify.send(conf, notify.test(), logged.append, sleep=lambda s: None), 1)
        self.assertIn("ntfy notification failed", logged[0])

    def test_notify_on(self):
        from abs_series_gaps import notify
        old = {**self.BOOK, "new": False}
        soon = {**self.BOOK, "kind": "soon", "new": False}
        new, missing, always = (self.load(NOTIFY_ON=v) for v in ("new", "missing", "always"))
        self.assertIsNone(notify.for_run(new, [old, soon], "S", {}))
        message = notify.for_run(missing, [old, {**old, "title": "Other"}], "S", {})
        self.assertEqual(message.title, "abs-series-gaps: 2 missing books in 1 series")
        self.assertIsNone(notify.for_run(missing, [soon], "S", {}))
        self.assertEqual(notify.for_run(always, [soon], "S", {}).event, "complete")
        many = [{**self.BOOK, "title": f"B{n}"} for n in range(13)]
        self.assertIn("... and 3 more in report.txt", notify.for_run(new, many, "S", {}).body)
        # NEW is marked in a "missing" listing, after the title and before the link.
        both = notify.for_run(missing, [old], "S", {}).body
        self.assertNotIn("NEW", both)


class NotifyRunTests(RunOnceBase):
    """run_once sends notifications only after complete runs, and on failures."""

    def setUp(self):
        super().setUp()
        self.rx = Receiver()
        self.addCleanup(self.rx.close)
        os.environ.update({"WEBHOOK_URL": f"{self.rx.url}/hook", "NOTIFY_ON": "always",
                           "PINS": "Saga of Tests ü=7", "no_proxy": "*", "NO_PROXY": "*"})

    def test_complete_run_then_failure(self):
        self.assertEqual(self.go(), 0)
        first = self.rx.posts[-1][2]
        # First run: nothing is NEW, so "always" sends the missing listing.
        self.assertEqual(first["event"], "missing")
        self.assertEqual(first["summary"]["missing"], 2)
        self.assertEqual({b["kind"] for b in first["books"]}, {"missing", "soon"})
        self.assertEqual(sum(b["new"] for b in first["books"]), 0)
        os.environ["CACHE_DAYS"] = "0"

        def down(url, token, body):
            if "query Me" in body["query"]:
                return fake_post(url, token, body)
            raise http.ApiError("HTTP 502", 502)
        self.assertEqual(self.go(down), 1)
        self.assertEqual(self.rx.posts[-1][2]["event"], "error")
        self.assertIn("run aborted", self.rx.posts[-1][2]["error"])

    def test_new_gap_on_a_later_run(self):
        os.environ.update({"NOTIFY_ON": "new", "IGNORE_BOOKS": "30"})
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.rx.posts, [])  # nothing new: quiet
        del os.environ["IGNORE_BOOKS"]  # book 30 now shows up: first seen this run
        self.assertEqual(self.go(), 0)
        (_, _, sent), = self.rx.posts
        self.assertEqual(sent["event"], "new")
        self.assertEqual(sent["title"], "abs-series-gaps: 1 new missing book in 1 series")
        self.assertIn("#3 Three (2003-01-01)\nhttps://hardcover.app/books/b30", sent["message"])

    def test_errors_can_be_turned_off(self):
        os.environ.update({"NOTIFY_ERRORS": "false", "ABS_API_KEY": "bad"})
        self.assertEqual(self.go(), 2)
        self.assertEqual(self.rx.posts, [])

    def test_rejected_key_is_notified(self):
        os.environ["ABS_API_KEY"] = "bad"
        self.assertEqual(self.go(), 2)
        self.assertIn("ABS_API_KEY", self.rx.posts[0][2]["error"])

    def test_notify_test_option(self):
        self.assertEqual(cli.main(os.environ, argv=["--notify-test"]), 0)
        self.assertEqual(self.rx.posts[0][2]["event"], "test")
        del os.environ["WEBHOOK_URL"]
        self.assertEqual(cli.main(os.environ, argv=["--notify-test"]), 2)


class ArchTests(unittest.TestCase):
    def test_names(self):
        self.assertEqual(cli.arch("x86_64"), "amd64")
        self.assertEqual(cli.arch("aarch64"), "arm64")
        self.assertEqual(cli.arch("riscv64"), "riscv64")
        self.assertEqual(cli.arch(""), "unknown")

    def test_run_started_line(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"ABS_URL": "http://abs", "ABS_API_KEY": "k",
                                             "HARDCOVER_TOKEN": "h", "CONFIG_DIR": tmp}, clear=True), \
                mock.patch("builtins.print"), \
                mock.patch.object(cli.abs_source, "fetch_series", return_value=[owned()]), \
                mock.patch.object(cli.preflight, "request_json", fake_abs), \
                mock.patch.object(cli, "arch", return_value="arm64"), \
                mock.patch.object(cli, "Hardcover", lambda token: client()):
            self.assertEqual(cli.run_once(), 0)
            first = (Path(tmp) / "report.txt").read_text().splitlines()[0]
        self.assertRegex(first, r"^Run started .* \(abs-series-gaps [\w.+-]+, Arch: arm64\)$")


class BoundaryAudit2Tests(RunOnceBase):
    """Fixes 22-32 in plan.md."""

    def setUp(self):
        super().setUp()
        self.rx = Receiver()
        self.addCleanup(self.rx.close)
        os.environ.update({"WEBHOOK_URL": f"{self.rx.url}/hook", "NOTIFY_ON": "always",
                           "PINS": "Saga of Tests ü=7", "no_proxy": "*", "NO_PROXY": "*"})

    def outbox_rows(self):
        db = sqlite3.connect(self.dir / "cache.db")
        try:
            return db.execute("SELECT targets, attempts FROM outbox").fetchall()
        finally:
            db.close()

    # 22: notifications survive a failed delivery or a stop before delivery
    def test_failed_delivery_is_sent_on_the_next_run(self):
        self.rx.codes = [403]
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.outbox_rows(), [('["webhook"]', 1)])
        self.assertEqual(self.go(), 0)
        # Failed attempt, then the queued message, then this run's.
        self.assertEqual([p[2]["event"] for p in self.rx.posts], ["missing"] * 3)
        self.assertEqual(self.outbox_rows(), [])

    def test_stop_before_delivery_keeps_the_message(self):
        with mock.patch.object(cli, "_deliver_outbox"):  # killed right after the commit
            self.assertEqual(self.go(), 0)
        self.assertEqual(self.rx.posts, [])
        self.assertEqual(self.go(), 0)
        self.assertEqual(len(self.rx.posts), 2)

    def test_queued_message_is_dropped_after_three_runs_or_when_unconfigured(self):
        conf = config.load(os.environ)
        old = time.time() - 4 * 86400
        Store(self.dir / "cache.db", 7, clock=lambda: old).finish(message={"event": "new", "title": "t", "body": "b"},
                                               targets={"webhook", "ntfy"})
        self.rx.codes = [403] * 3
        for _ in range(3):
            cli._deliver_outbox(conf)
        self.assertEqual((len(self.rx.posts), self.outbox_rows()), (3, []))

    # 23: a redirected POST is a failure, not a silent GET
    def test_redirected_post_is_not_followed(self):
        from abs_series_gaps import notify
        conf = config.load(os.environ)
        self.rx.codes = [301]
        logged = []
        self.assertEqual(notify.send(conf.notify, notify.test(), logged.append), 1)
        self.assertEqual(self.rx.gets, [])
        self.assertIn(f"redirected to {self.rx.url}, use that URL", logged[0])
        self.assertNotIn("secret-path", logged[0])
        self.rx.codes = [302]
        with self.assertRaises(http.ApiError) as caught:
            http.request_json(f"{self.rx.url}/graphql", "t", {"query": "{}"}, sleep=lambda s: None)
        self.assertEqual((caught.exception.status, self.rx.gets), (302, []))

    # 24, 25: --review runs outside the lock; its file errors don't fail the run
    def test_review_runs_without_the_lock_and_its_errors_do_not_fail_the_run(self):
        def review(checks, directory, client):
            held = cli._lock(directory)
            self.assertIsNotNone(held)  # the service could run now
            held.close()
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        del os.environ["PINS"]  # unpinned: an unsure match, so there is a [CHECK] to review
        with mock.patch.object(cli.review_module, "review", side_effect=review) as called, \
                mock.patch.object(cli, "Hardcover", lambda token: client()):
            self.assertEqual(cli.run_once(interactive=True), 0)
        called.assert_called_once()
        self.assertEqual([p[2]["event"] for p in self.rx.posts], ["complete"])  # no "run failed"

    # 26: an empty library keeps the last report
    def test_no_series_keeps_previous_report(self):
        self.assertEqual(self.go(), 0)
        before = (self.dir / "report.txt").read_text()
        with mock.patch.object(cli.abs_source, "fetch_series", return_value=[]):
            self.assertEqual(self.go(), 1)
        self.assertEqual((self.dir / "report.txt").read_text(), before)
        self.assertIn("no series found in Audiobookshelf", self.rx.posts[-1][2]["error"])

    # 27: a locked cache.db is a failed run, not a configuration error
    def test_locked_cache_is_retryable(self):
        self.assertEqual(self.go(), 0)
        other = sqlite3.connect(self.dir / "cache.db", isolation_level=None)
        other.execute("BEGIN EXCLUSIVE")
        try:
            with mock.patch("abs_series_gaps.store.BUSY_TIMEOUT", 0.05):
                self.assertEqual(self.go(), 1)
        finally:
            other.execute("ROLLBACK")
            other.close()

    # 31: unexpected values in the startup check don't crash the loop
    def test_check_keys_survives_unexpected_values(self):
        for error in (ValueError("bad index"), sqlite3.DatabaseError("malformed"), PermissionError("ro")):
            with self.subTest(type(error).__name__), \
                    mock.patch.object(cli.preflight, "check", side_effect=error):
                self.assertEqual(cli.check_keys(), 1)


class BoundaryAudit2UnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    # 28, 29
    def test_series_books_skips_bad_ids_and_odd_dates(self):
        rows = [{"position": n, "book": {"id": i, "title": str(n), "release_date": d}} for n, i, d in [
            (1, None, "2001-01-01"), (2, "2", "2002-01-01"), (3, True, "2003-01-01"),
            (4, 4, 20040101), (5, 5, "2005"), (6, 6, "2006-06-06T10:00:00+00:00"), (7, 7, "06/07/2007")]]

        def post(url, token, body):
            return {"data": {"series": [{"name": "S", "book_series": rows}]}}
        books = client(post).series_books(1)["books"]
        self.assertEqual([(b.id, b.release_date) for b in books],
                         [(4, ""), (5, ""), (6, "2006-06-06"), (7, "")])

    # 30
    def test_keys_must_fit_in_a_header(self):
        key_file = self.dir / "token"
        key_file.write_bytes("\ufeffBearer abcdefgh\r\n".encode())
        self.assertEqual(settings(HARDCOVER_TOKEN="", HARDCOVER_TOKEN_FILE=str(key_file)).hardcover_token,
                         "Bearer abcdefgh")
        for env in ({"HARDCOVER_TOKEN": "abc\ndef"}, {"ABS_API_KEY": "kéy"}, {"NTFY_URL": "https://n/t",
                                                                               "NTFY_TOKEN": "tk\u200b"}):
            with self.subTest(env), self.assertRaises(ValueError) as caught:
                settings(**env)
            self.assertIn(next(k for k in env if k != "NTFY_URL"), str(caught.exception))

    # 31
    def test_non_numeric_calibre_index_is_no_sequence(self):
        self.assertEqual([calibre_source._sequence(v) for v in (2.0, 2.5, "x", None, True)],
                         ["2", "2.5", "", "", ""])

    # 32
    def test_runs_recorded_in_the_future_are_ignored(self):
        path = self.dir / "cache.db"
        Store(path, 7, clock=lambda: 1_000).finish()
        Store(path, 7, clock=lambda: 9_000).finish()
        self.assertEqual(Store.last_run(path, now=5_000), 1_000)
        self.assertIsNone(Store.last_run(path, now=500))
