import json
import tempfile
import unittest
import urllib.error
from email.message import Message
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
        run([series], conf, hardcover, store, "2026-01-01", lines.append)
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
                    {"CACHE_DAYS": "-1"}):
            with self.subTest(bad), self.assertRaises(ValueError):
                settings(**bad)


class SourceTests(unittest.TestCase):
    def test_merges_libraries_and_paginates(self):
        def get(url, token):
            if url.endswith("/api/libraries"):
                return {"libraries": [
                    {"id": "a", "name": "Audio", "mediaType": "book"},
                    {"id": "e", "name": "Ebooks", "mediaType": "book"},
                    {"id": "p", "name": "Pods", "mediaType": "podcast"}]}
            lib = url.split("/")[-2]
            self.assertIn(lib, "ae")
            item = {"media": {"metadata": {"title": lib, "seriesName": "Saga #1"}}}
            return {"total": 101, "results": [{"name": "Saga", "books": [item]}]}

        series = abs_source.fetch_series("http://abs", "k", get=get)
        self.assertEqual(len(series), 1)
        self.assertEqual(len(series[0].books), 4)
        with self.assertRaises(ValueError):
            abs_source.fetch_series("http://abs", "k", ["Nope"], get=get)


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


class ScheduleTests(unittest.TestCase):
    def go(self, interval, statuses):
        waits = []
        with mock.patch.object(cli, "run_once", side_effect=statuses), mock.patch("builtins.print"):
            status = cli.main({"RUN_INTERVAL_HOURS": interval}, waits.append)
        return status, waits

    def test_one_shot(self):
        self.assertEqual(self.go("", [1]), (1, []))

    def test_loop_survives_failed_run(self):
        self.assertEqual(self.go("5", [1, 0, 2]), (2, [18000, 18000]))

    def test_unknown_timezone(self):
        with mock.patch("builtins.print"):
            self.assertEqual(cli.main({"TZ": "America/Pittsburg"}), 2)

    def test_stamp_has_date_time_and_zone(self):
        self.assertRegex(cli.stamp(), r"^\d{4}-\d\d-\d\d \d\d:\d\d \S+$")

    def test_bad_interval(self):
        self.assertEqual(self.go("1h", []), (2, []))


if __name__ == "__main__":
    unittest.main()
