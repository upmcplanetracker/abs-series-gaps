"""0.6.1: last good result when a lookup fails, and list entries that match nothing."""

import tempfile
import unittest
from pathlib import Path

import test_app as base
from abs_series_gaps import config, http
from abs_series_gaps.models import OwnedBook, Series
from abs_series_gaps.run import Outcome, run
from abs_series_gaps.store import Store

DAY = 86400


def down(url, token, body):
    raise http.ApiError("HTTP 502")


class FallbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 1_800_000_000

    def go(self, post=base.fake_post, books=(("One", "1"),), pins="", cache_days=7, today="2026-01-01"):
        """One complete run of a series under test and one that always works; its report lines."""
        def only_first_fails(url, token, body):
            if "Good" in str(body["variables"]) or body["variables"].get("id") == 8:
                return base.fake_post(url, token, body)
            return post(url, token, body)
        series = [Series("Saga of Tests", [OwnedBook(t, n, author="A. Writer", asin="B000000001") for t, n in books]),
                  Series("Good", [OwnedBook("One", "1", author="A. Writer")])]
        conf = base.settings(CONFIG_DIR=self.tmp.name, PINS=f"Good=8;{pins}")
        store = Store(Path(self.tmp.name) / "cache.db", cache_days, clock=lambda: self.now)
        self.addCleanup(store.close)
        lines, self.outcome = [], Outcome()
        self.failed = run(series, conf, base.client(only_first_fails), store, today, lines.append, outcome=self.outcome)
        store.finish({"abs"})
        start = next((i for i, line in enumerate(lines) if line.startswith("== Saga")), None)
        if start is None:
            return []
        return lines[start:lines.index("", start)]

    def test_missing_books_stay_in_the_report(self):
        fresh = [line for line in self.go() if "[MISSING]" in line]
        self.assertEqual(len(fresh), 2)
        # Far past CACHE_DAYS, and in several runs: each keeps the result for the next.
        for _ in range(3):
            self.now += 10 * DAY
            block = self.go(down)
            self.assertEqual([line for line in block if "[MISSING]" in line], fresh)
            self.assertTrue(any("[ERROR]   lookup failed: HTTP 502" in line for line in block))
            self.assertTrue(any("the last result, from 2027-01-1" in line for line in block), block)
            self.assertEqual((self.failed, self.outcome.counts["failed"]), (1, 1))
            self.assertEqual(len([b for b in self.outcome.books if b["series"] == "Saga of Tests"]), 3)
        self.assertFalse(any("[ERROR]" in line for line in self.go()))

    def test_a_book_released_meanwhile_is_new(self):
        self.go()
        self.now += 10 * DAY
        block = self.go(down, today="2999-06-01")
        self.assertTrue(any("#4 Four" in line and "NEW" in line for line in block), block)

    def test_complete_series_still_shows_the_error(self):
        books = (("One", "1"), ("Two", "2"), ("Three", "3"), ("Four", "4"))
        self.assertEqual(self.go(books=books), [])
        complete = self.outcome.counts["complete"]
        self.now += 10 * DAY
        block = self.go(down, books=books)
        self.assertTrue(any("[ERROR]" in line for line in block))
        self.assertTrue(any("nothing missing in the last result" in line for line in block))
        self.assertEqual(self.outcome.counts["complete"], complete - 1)

    def test_result_of_another_match_is_not_used(self):
        self.go()
        self.now += 10 * DAY
        block = self.go(down, pins="Saga of Tests=99")
        self.assertTrue(any("[ERROR]" in line for line in block))
        self.assertFalse(any("[MISSING]" in line for line in block))

    def test_works_without_caching(self):
        self.go(cache_days=0)
        self.now += 60
        self.assertTrue(any("[MISSING]" in line for line in self.go(down, cache_days=0)))


class UnmatchedTests(unittest.TestCase):
    def warnings(self, series, **env):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("pins.txt", "ignore-series.txt"):
                if name in env:
                    (Path(tmp) / name).write_text(env.pop(name), encoding="utf-8")
            store = Store(Path(tmp) / "cache.db", 7)
            lines = []
            try:
                run(series, base.settings(CONFIG_DIR=tmp, **env), base.client(), store, "2026-01-01", lines.append)
            finally:
                store.close()
        return [line for line in lines if line.startswith("warning:")]

    def test_entries_that_name_no_series_are_reported_per_list(self):
        found = self.warnings([base.owned()], PINS="Saga of Tests=7;Dnue=3", IGNORE_SERIES="Gone",
                              **{"pins.txt": "Fuondation = 5  # note\n", "ignore-series.txt": "\\#Murder\n"})
        self.assertEqual(found, ['warning: PINS: no such series in your library: "Dnue"',
                                 'warning: pins.txt: no such series in your library: "Fuondation"',
                                 'warning: IGNORE_SERIES: no such series in your library: "Gone"',
                                 'warning: ignore-series.txt: no such series in your library: "#Murder"'])

    def test_library_names_and_ignored_series_count_as_matched(self):
        raw = Series("Sprawl", [OwnedBook("One", "1")], {"William Gibson-Sprawl[1-3]"})
        self.assertEqual(self.warnings([raw, base.owned()], IGNORE_SERIES="william gibson sprawl 1 3;SAGA of tests",
                                       PINS="Sprawl=7"), [])

    def test_long_lists_are_shortened(self):
        names = "".join(f"Old {i}\n" for i in range(25))
        found = self.warnings([base.owned()], **{"ignore-series.txt": names})
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0].endswith("(+15 more)"))

    def test_file_wins_over_the_setting(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / config.PINS_FILE).write_text("dune = 2\n")
            self.assertEqual(base.settings(CONFIG_DIR=tmp, PINS="Dune=1").pins, {"dune": 2})


if __name__ == "__main__":
    unittest.main()
