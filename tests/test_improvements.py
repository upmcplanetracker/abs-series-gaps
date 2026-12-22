"""0.6.0 features: retries, spread cache expiry, report.json, WANT_FORMATS."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_app as base
from abs_series_gaps import __main__ as cli
from abs_series_gaps import http, notify, redact
from abs_series_gaps.match import find_format_gaps
from abs_series_gaps.models import CatalogBook, OwnedBook, Series
from abs_series_gaps.store import Store

HOUR = 3600


class RetryTests(unittest.TestCase):
    """The loop on a fake clock: `runs` are (status, complete) in order."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "cache.db"
        self.now = 1_000_000.0

    def complete(self):
        Store(self.db, 7, clock=lambda: self.now).finish({"abs"})

    def loop(self, hours, runs, during=lambda: None):
        started, runs = [], list(runs)

        def run_once():
            started.append(self.now - 1_000_000)
            status, complete = runs.pop(0)
            if complete:
                self.complete()
            return status

        def sleep(seconds):
            self.now += seconds
            during()
        env = {"RUN_INTERVAL_HOURS": str(hours), "CONFIG_DIR": self.tmp.name}
        with mock.patch.object(cli, "run_once", run_once), mock.patch("builtins.print"):
            cli.main(env, sleep, lambda: self.now)
        return started

    def test_incomplete_run_is_retried_soon_then_at_the_interval(self):
        starts = self.loop(168, [(1, False)] * 5 + [(2, False)])
        gaps = [b - a for a, b in zip(starts, starts[1:], strict=False)]
        self.assertEqual(gaps, [900, HOUR, 4 * HOUR, 168 * HOUR, 900])

    def test_success_ends_the_retries(self):
        starts = self.loop(24, [(1, False), (0, True), (1, False), (2, False)])
        self.assertEqual(starts, [0, 900, 900 + 24 * HOUR, 900 + 24 * HOUR + 900])

    def test_complete_run_with_failed_lookups_is_not_repeated(self):
        self.assertEqual(self.loop(24, [(1, True), (2, False)]), [0, 24 * HOUR])

    def test_retry_is_never_later_than_the_interval(self):
        self.assertEqual(self.loop(1, [(1, False)] * 4 + [(2, False)]),
                         [0, 900, 900 + HOUR, 900 + 2 * HOUR, 900 + 3 * HOUR])

    def test_one_off_run_during_the_wait_replaces_the_retry(self):
        done = []

        def one_off():
            if not done:
                done.append(self.now)
                self.complete()
        self.assertEqual(self.loop(24, [(1, False), (2, False)], one_off), [0, 900 + 24 * HOUR])


class SpreadTests(unittest.TestCase):
    def test_lookups_of_one_run_expire_over_several_days(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = [1_000_000.0]
            store = Store(Path(tmp) / "cache.db", 10, clock=lambda: now[0])
            self.addCleanup(store.close)
            for n in range(300):
                store.cached(f"series {n}", lambda: 1)
            fresh = []
            for day in (6.9, 8, 9, 10):
                now[0] = 1_000_000 + day * 86400
                fresh.append(sum(store._fresh(f"series {n}", 1_000_000.0) for n in range(300)))
            self.assertEqual((fresh[0], fresh[3]), (300, 0))  # never early by more than 30 %, never late
            self.assertTrue(160 < fresh[1] < 240 and 60 < fresh[2] < 140, fresh)


class JsonReportTests(base.RunOnceBase):
    def report(self):
        return json.loads((self.dir / "report.json").read_text(encoding="utf-8"))

    def test_written_by_a_complete_run_and_kept_by_a_failed_one(self):
        self.assertEqual(self.go(), 0)
        os.environ["PINS"] = "Saga of Tests ü=7"
        self.assertEqual(self.go(), 0)
        report = self.report()
        self.assertEqual((report["schema"], report["summary"]["missing"]), (1, 2))
        self.assertRegex(report["finished"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        self.assertEqual([(b["kind"], b["title"], b["series"]) for b in report["books"]],
                         [("missing", "Two", "Saga of Tests ü"), ("missing", "Three", "Saga of Tests ü"),
                          ("soon", "Four", "Saga of Tests ü")])

        def denied(*args):
            raise http.ApiError("no", 401)
        self.assertEqual(self.go(denied), 2)
        self.assertEqual(self.report(), report)

    def test_masking_keeps_it_valid_json(self):
        redact.add_secret("sekret-value")
        self.addCleanup(redact._known.discard, "sekret-value")
        outcome = cli.Outcome(books=[{"title": 'Bearer \\"x" sekret-value', "position": 1.5, "new": True}])
        cli._write_json(self.dir / "report.json", outcome)
        book = self.report()["books"][0]
        self.assertNotIn("sekret-value", book["title"])
        self.assertEqual((book["position"], book["new"]), (1.5, True))


AUDIO, EBOOK = frozenset({"audio"}), frozenset({"ebook"})


class FormatTests(base.RunOnceBase):
    CATALOG = [CatalogBook(n, title, n, "2001-01-01") for n, title in
               enumerate(("One", "Two", "Three", "Four"), 1)] + [CatalogBook(9, "Novella", 1.5, "2001-01-01")]

    def gaps(self, books, wanted, owned_ids=frozenset(), **kw):
        return [(b.id, sorted(have), sorted(lacking)) for b, have, lacking in
                find_format_gaps(Series("S", books), self.CATALOG, owned_ids, frozenset(wanted), **kw)]

    def test_owned_only_in_the_other_format(self):
        books = [OwnedBook("One", "1", formats=AUDIO), OwnedBook("One", "1", formats=EBOOK),
                 OwnedBook("Two", "2", formats=EBOOK), OwnedBook("Three", formats=AUDIO),
                 OwnedBook("Novella", "1.5", formats=EBOOK)]
        self.assertEqual(self.gaps(books, {"audio"}), [(2, ["ebook"], ["audio"])])
        self.assertEqual(self.gaps(books, {"audio", "ebook"}),
                         [(2, ["ebook"], ["audio"]), (3, ["audio"], ["ebook"])])
        self.assertIn((9, ["ebook"], ["audio"]), self.gaps(books, {"audio"}, include_fractional=True))

    def test_omnibus_covers_its_range_and_unknown_formats_are_left_alone(self):
        books = [OwnedBook("Box", "1-3", formats=AUDIO), OwnedBook("Two", "2", formats=EBOOK),
                 OwnedBook("Four", "4")]
        self.assertEqual(self.gaps(books, {"audio"}), [])

    def test_copy_known_only_by_id_is_not_reported(self):
        books = [OwnedBook("Two", "2", formats=EBOOK), OwnedBook("Zwei", formats=AUDIO)]
        self.assertEqual(self.gaps(books, {"audio"}, frozenset({2})), [])
        self.assertEqual(self.gaps(books, {"audio"}), [(2, ["ebook"], ["audio"])])

    def test_run_reports_formats_only_when_asked(self):
        series = Series("Saga of Tests ü", [OwnedBook(t, str(n), author="A. Writer", formats=f) for n, t, f in
                                            [(1, "One", AUDIO), (2, "Two", EBOOK), (3, "Three", AUDIO)]])
        os.environ.update({"PINS": "Saga of Tests ü=7", "INCLUDE_UPCOMING": "false"})
        with mock.patch.object(cli.abs_source, "fetch_series", return_value=[series]):
            self.assertEqual(self.go(), 0)
            self.assertNotIn("Two (2002", (self.dir / "report.txt").read_text())
            os.environ["WANT_FORMATS"] = "audio"
            self.assertEqual(self.go(), 0)
            text = (self.dir / "report.txt").read_text()
            self.assertIn("[FORMAT]  #2 Two (2002-01-01) [20]  no audio, have ebook  https://", text)
            self.assertIn("1 series, 1 complete, 0 missing books in 0 series, 0 coming soon, 1 lacking a format", text)
            book = json.loads((self.dir / "report.json").read_text())["books"][0]
            self.assertEqual((book["kind"], book["have"], book["lacking"]), ("format", ["ebook"], ["audio"]))
            os.environ["IGNORE_BOOKS"] = "20"
            self.assertEqual(self.go(), 0)
            self.assertNotIn("[20]", (self.dir / "report.txt").read_text())
        # Not a missing book: no notification by itself.
        self.assertIsNone(notify.for_run(notify.Settings(on="missing"), [book], "", {}))

    def test_setting(self):
        self.assertEqual(base.settings(WANT_FORMATS="Audio, ebook").want_formats, {"audio", "ebook"})
        self.assertEqual(base.settings().want_formats, frozenset())
        with self.assertRaises(ValueError):
            base.settings(WANT_FORMATS="paper")


if __name__ == "__main__":
    unittest.main()
