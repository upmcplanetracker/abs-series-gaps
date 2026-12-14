import json
import os
import sqlite3
import tempfile
import unittest
import urllib.error
from email.message import Message
from http.client import IncompleteRead
from pathlib import Path
from unittest import mock

from abs_series_gaps import __main__ as cli
from abs_series_gaps import abs_source, config, http
from abs_series_gaps.hardcover import Hardcover
from abs_series_gaps.match import find_missing, owned_positions, resolve
from abs_series_gaps.models import CatalogBook, OwnedBook, Series
from abs_series_gaps.run import run
from abs_series_gaps.store import Store

CATALOG = [
    {"position": p, "book": {"id": i, "title": t, "release_date": d}}
    for p, i, t, d in [
        (0, 9, "Prequel", "2000-01-01"), (1, 10, "One", "2001-01-01"),
        (1.5, 15, "Novella", "2001-06-01"), (2, 20, "Two", "2002-01-01"),
        (3, 30, "Three", "2003-01-01"), (4, 40, "Four", "2999-01-01"), (5, 50, "Five", None),
    ]
]


def fake_post(url, token, body):
    query = body["query"]
    if "query Editions" in query:
        series = {"id": 7, "name": "The Saga of Tests", "canonical_id": None}
        return {"data": {"editions": [{"book": {"id": 10, "book_series": [{"series": series}]}}]}}
    if "query SeriesBooks" in query:
        return {"data": {"series": [{"id": 7, "name": "Saga of Tests", "book_series": CATALOG}]}}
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
        catalog = client().series_books(7)[1]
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
        self.assertIn("[GAP]   Saga of Tests: #2 Two [20]", lines)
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
        self.assertEqual(failed, 0)  # garbage parses to an empty catalog: reported, not fatal
        self.assertTrue(any(line.startswith("[CHECK] Bad") for line in lines))
        self.assertIn("[GAP]   Saga of Tests: #2 Two [20]", lines)

    def test_unexpected_exception_is_a_series_error(self):
        store = Store(Path(self.tmp.name) / "cache.db", 7)
        conf = settings(CONFIG_DIR=self.tmp.name)
        lines = []
        with mock.patch("abs_series_gaps.run.resolve", side_effect=[KeyError("id"), mock.DEFAULT]) as res:
            res.return_value = None
            failed = run([owned("A"), owned("B")], conf, client(), store, "2026-01-01", lines.append)
        store.close()
        self.assertEqual(failed, 1)
        self.assertTrue(lines[0].startswith("[ERROR] A: unexpected data (KeyError"))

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
                abs_source.fetch_series("http://abs", "k", get=lambda url, token: reply)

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
        name, books = hc.series_books(7)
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


class RunOnceTests(unittest.TestCase):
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
                                          return_value=[owned("Saga of Tests ü", asin="B000000001")])):
            patcher.start()
            self.addCleanup(patcher.stop)

    def go(self, post=fake_post):
        with mock.patch.object(cli, "Hardcover", lambda token: client(post)):
            return cli.run_once()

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
        self.assertEqual(self.go(expired), 1)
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
        self.assertTrue((self.dir / "report.txt").exists())  # report first, [NEW] retried next run

    def test_unexpected_error_does_not_escape(self):
        with mock.patch.object(cli, "run", side_effect=RuntimeError("boom")), \
                mock.patch("traceback.print_exc"):
            self.assertEqual(self.go(), 1)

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
        self.assertEqual(self.go("5", [1, 0, 2]), (2, [18000, 18000]))

    def test_restart_waits_for_rest_of_interval(self):
        self.record_run(1_000_000)
        self.assertEqual(self.go("5", [2], lambda: 1_000_000 + 3600), (2, [4 * 3600]))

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

    def test_bad_interval(self):
        for bad in ("1h", "²", "9999999999"):
            with self.subTest(bad):
                self.assertEqual(self.go(bad, []), (2, []))


if __name__ == "__main__":
    unittest.main()
