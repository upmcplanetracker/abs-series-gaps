"""Boundary audit 3: fixes 33-50 in plan.md, one test or more per row."""

import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import test_app as base
from abs_series_gaps import __main__ as cli
from abs_series_gaps import abs_source, calibre_source, config, http, preflight, review
from abs_series_gaps.models import OwnedBook, Series
from abs_series_gaps.run import run
from abs_series_gaps.store import Store


def denied(url, token, body):
    raise http.ApiError("HTTP 401 invalid-jwt", 401)


class NotifiedRunTests(base.RunOnceBase):
    """Whole runs with a local webhook receiver."""

    def setUp(self):
        super().setUp()
        self.rx = base.Receiver()
        self.addCleanup(self.rx.close)
        os.environ.update({"WEBHOOK_URL": f"{self.rx.url}/hook", "NOTIFY_ON": "always",
                           "PINS": "Saga of Tests ü=7", "no_proxy": "*", "NO_PROXY": "*"})

    def events(self):
        return [post[2]["event"] for post in self.rx.posts]

    def outbox(self):
        db = sqlite3.connect(self.dir / "cache.db")
        try:
            return db.execute("SELECT id FROM outbox ORDER BY id").fetchall()
        finally:
            db.close()

    # 33
    def test_restart_loop_sends_one_failure_message(self):
        for _ in range(5):  # Restart=on-failure / unless-stopped starting it again
            self.assertEqual(self.go(denied), 2)
        self.assertEqual(self.events(), ["error"])

    def test_failure_is_sent_again_after_recovery_or_a_day(self):
        self.go(denied)
        self.assertEqual(self.go(), 0)
        self.go(denied)
        self.assertEqual(self.events().count("error"), 2)
        now = time.time()
        with mock.patch.object(cli.time, "time", lambda: now + 24 * 3600 + 60):
            self.go(denied)
        self.assertEqual(self.events().count("error"), 3)

    def test_different_failures_and_undelivered_ones_are_not_suppressed(self):
        self.rx.codes = [403]
        self.go(denied)
        self.go(denied)  # the first was never delivered
        with mock.patch.object(cli.abs_source, "fetch_series", return_value=[]):
            self.assertEqual(self.go(), 1)
        self.assertEqual(self.events(), ["error"] * 3)

    def test_damaged_failure_record_still_notifies(self):
        for content in ("{", "[]", '{"x": "y"}'):
            with self.subTest(content):
                (self.dir / ".failures").write_text(content)
                before = len(self.rx.posts)
                self.go(denied)
                self.assertEqual(len(self.rx.posts), before + 1)

    # 34
    def test_queued_message_gets_one_attempt_per_run(self):
        self.rx.codes = [403] * 99
        self.assertEqual(self.go(), 0)
        first = self.outbox()[0]
        self.assertEqual(self.go(), 0)  # 2 runs so far, documented as 3
        self.assertIn(first, self.outbox())

    def test_restart_loop_does_not_use_up_the_attempts(self):
        self.rx.codes = [403] * 99
        self.assertEqual(self.go(), 0)
        for _ in range(6):
            self.assertEqual(self.go(denied), 2)
        self.assertEqual(len(self.outbox()), 1)

    # 36
    def test_known_calibre_library_that_disappears_is_not_a_complete_run(self):
        library = self.dir / "calibre"
        library.mkdir()
        base.calibre_library(library, [("Two", "Saga of Tests ü", 2.0, ["A. Writer"], ["EPUB"], {})])
        os.environ["CALIBRE_LIBRARY"] = str(library)
        self.assertEqual(self.go(), 0)
        report = (self.dir / "report.txt").read_text()
        self.assertNotIn("#2 Two (2002", report)
        (library / "metadata.db").rename(library / "unmounted")
        self.assertEqual(self.go(), 1)
        self.assertEqual((self.dir / "report.txt").read_text(), report)
        self.assertEqual(self.events()[-1], "error")

    def test_calibre_library_that_was_never_there_only_warns(self):
        os.environ["CALIBRE_LIBRARY"] = str(self.dir / "typo")
        self.assertEqual([self.go(), self.go()], [0, 0])

    def test_calibre_library_lost_between_check_and_read_fails_the_run(self):
        library = self.dir / "calibre"
        library.mkdir()
        base.calibre_library(library, [("Two", "Saga of Tests ü", 2.0, ["A. Writer"], ["EPUB"], {})])
        os.environ["CALIBRE_LIBRARY"] = str(library)
        with mock.patch.object(cli.calibre_source, "read", side_effect=calibre_source.LibraryMissing("gone")), \
                mock.patch.object(cli.preflight, "check", return_value=[]):
            self.assertEqual(self.go(), 1)

    # 37
    def test_damage_deep_in_the_cache_is_repaired(self):
        store = Store(self.dir / "cache.db", 7)
        for n in range(400):
            store.cached(f"key {n}", lambda: "x" * 500)
        store.finish()
        data = bytearray((self.dir / "cache.db").read_bytes())
        page = 4096
        for start in range(8 * page, len(data) - page, page):
            data[start:start + page] = b"\xff" * page
        (self.dir / "cache.db").write_bytes(data)
        self.assertEqual(self.go(), 0)
        self.assertTrue(list(self.dir.glob("cache.db.corrupt-*")))
        self.assertEqual(self.go(), 0)


class HardcoverReplyTests(unittest.TestCase):
    # 38
    def test_reply_without_the_requested_field_is_an_error_not_no_match(self):
        def reply(data):
            return base.client(lambda url, token, body: {"data": data})
        for call in (lambda: reply({}).editions(["B000000001"], []),
                     lambda: reply({"series": None}).series_by_name("x"),
                     lambda: reply({}).series_books(1),
                     lambda: reply({"search": None}).search_series("x"),
                     lambda: reply({"search": {"results": None}}).search_series("x"),
                     lambda: reply({"search": {"results": {"error": "down"}}}).search_series("x")):
            with self.assertRaises(http.ApiError):
                call()
        self.assertIsNone(reply({"series": []}).series_books(1))
        self.assertEqual(reply({"search": {"results": {"hits": []}}}).search_series("x"), [])

    def test_error_quoting_a_whole_reply_is_shortened(self):
        with self.assertRaises(http.ApiError) as caught:
            base.client(lambda *a: {"junk": "x" * 100_000}).series_books(1)
        self.assertLess(len(str(caught.exception)), 1100)

    # 39
    def test_odd_values_cost_one_book_not_the_run(self):
        rows = [{"position": p, "book": {"id": i, "title": t, "release_date": "2001-01-01"}} for p, i, t in [
            (float("inf"), 1, "a"), (float("nan"), 2, "b"), (10 ** 400, 3, "c"), (True, 4, "d"), (5, 5, 1984)]]
        found = base.client(lambda *a: {"data": {"series": [{"name": 7, "slug": "s", "book_series": rows}]}})
        books = found.series_books(1)
        self.assertEqual([(b.id, b.title) for b in books["books"]], [(5, "1984")])

    # 45
    def test_full_page_of_editions_is_split(self):
        def post(url, token, body):
            asins = body["variables"]["where"]["_or"][0]["asin"]["_in"]
            rows = [{"asin": a, "book": {"id": n}} for a in asins for n in range(3)]
            return {"data": {"editions": rows[:100]}}
        asins = [f"B{n:09}" for n in range(50)]
        found = base.client(post).editions(asins, [])
        self.assertEqual({row["asin"] for row in found}, set(asins))

    def test_impossible_dates_are_no_date(self):
        rows = [{"position": 1, "book": {"id": 1, "release_date": d}} for d in ("0000-00-00", "2001-02-31")]
        books = base.client(lambda *a: {"data": {"series": [{"book_series": rows}]}}).series_books(1)["books"]
        self.assertEqual([b.release_date for b in books], ["", ""])


class AbsReplyTests(unittest.TestCase):
    # 39
    def test_malformed_items_do_not_stop_the_library_read(self):
        def get(url, token):
            if url.endswith("/api/libraries"):
                return {"libraries": [{"id": "1", "name": "Books", "mediaType": "book"}]}
            good = {"id": "i1", "media": {"metadata": {"title": "One", "seriesName": "S #1"}}}
            odd = {"id": "i2", "media": {"metadata": {"title": 1984, "asin": 5, "isbn": 9780425158646,
                                                      "authorName": ["x"], "seriesName": {"a": 1}}}}
            return {"results": [{"id": "s", "name": "S", "books": [good, odd, {"id": ["x"], "media": [1]}]},
                                {"id": ["t"], "name": 7, "books": 3}, {"id": "u", "name": "U", "books": "x"}],
                    "total": 3}
        series = abs_source.fetch_series("http://abs", "t", get=get, warn=lambda m: None)
        self.assertEqual([s.name for s in series], ["7", "S", "U"])
        self.assertEqual([b.title for b in series[1].books], ["One", "1984", ""])
        self.assertEqual(series[1].books[1].isbn, "9780425158646")

    # 40
    def test_check_survives_replies_of_any_shape(self):
        with mock.patch.dict(os.environ, {"ABS_URL": "http://abs", "ABS_API_KEY": "k", "HARDCOVER_TOKEN": "h",
                                          "CONFIG_DIR": "/nonexistent"}, clear=True), mock.patch("builtins.print"):
            for error in (KeyError(0), TypeError("x"), AttributeError("x")):
                with mock.patch.object(cli.preflight, "check", side_effect=error):
                    self.assertEqual(cli.check_keys(), 1)

    def test_odd_library_counts_only_warn(self):
        def get(url, token):
            if url.endswith("/status"):
                return {"serverVersion": 2}
            if url.endswith("/api/me"):
                return {"username": "eric"}
            if url.endswith("/api/libraries"):
                return {"libraries": [{"id": "1", "name": 5, "mediaType": "book"}]}
            return []
        client = base.client(lambda *a: {"data": {"me": {"username": "x"}}})
        lines = preflight.check(base.settings(), client, get)
        self.assertTrue(any("key OK" in line for line in lines))


class UrlTests(unittest.TestCase):
    # 41
    def test_get_is_not_redirected_to_another_host(self):
        seen = []

        class Target(base.Receiver):
            pass
        target = Target()
        self.addCleanup(target.close)

        import http.server
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                self.send_response(302)
                to = "/same" if self.path == "/start" else f"{target.url}/stolen"
                self.send_header("Location", to)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        from abs_series_gaps import http as app_http
        with mock.patch.dict(os.environ, {"no_proxy": "*", "NO_PROXY": "*"}), \
                self.assertRaises(app_http.ApiError) as caught:
            app_http.request_json(f"http://127.0.0.1:{server.server_port}/start", "key", sleep=lambda s: None)
        self.assertEqual(seen, ["/start", "/same"])  # a redirect on the same host is followed
        self.assertEqual(target.gets, [])
        self.assertIn(f"redirected to {target.url}", str(caught.exception))

    def test_https_upgrade_on_the_same_host_is_followed(self):
        for old, new, allowed in (("http://abs", "https://abs/x", True), ("http://abs:80", "https://ABS/x", True),
                                  ("https://abs", "http://abs/x", False), ("http://abs", "http://evil/x", False),
                                  ("http://abs:13378", "https://abs/x", True),
                                  ("http://abs:80", "http://abs:9000/", False)):
            with self.subTest(new=new, old=old):
                self.assertEqual(http.same_site(old, new), allowed)

    # 42
    def test_urls_that_can_never_work_are_configuration_errors(self):
        for url in ("http://abs:port", "http://:80", "http://us er/", "http://abs:99999", "http://abs/?x=1"):
            with self.subTest(url), self.assertRaises(ValueError):
                base.settings(ABS_URL=url)
        for env in ({"ABS_URL": "http://me:hunter22@abs"}, {"NTFY_URL": "https://me:hunter22@ntfy/topic"},
                    {"WEBHOOK_URL": "https://me:hunter22@hook/x"}, {"APPRISE_URL": "http://me:hunter22@ap/notify"}):
            with self.subTest(env), self.assertRaises(ValueError) as caught:
                base.settings(**env)
            self.assertNotIn("hunter22", str(caught.exception))
        self.assertEqual(base.settings(ABS_URL="http://[::1]:13378/abs").abs_url, "http://[::1]:13378/abs")
        base.settings(WEBHOOK_URL="https://hook/x?token=1")


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    # 43
    def test_time_zone_with_spaces_is_applied(self):
        self.addCleanup(time.tzset)
        with mock.patch.dict(os.environ, {"TZ": " America/New_York "}):
            time.tzset()
            with mock.patch.object(cli, "run_once", return_value=0), mock.patch("builtins.print"):
                cli.main(os.environ)
            self.assertIn(time.strftime("%Z"), ("EST", "EDT"))
        time.tzset()

    # 44
    def test_pin_note_may_contain_an_equals_sign(self):
        (self.dir / "pins.txt").write_text("Dune = 123  # see ?id=5\nE=mc2 = 7\n2+2=4 = 9\n")
        self.assertEqual(base.settings(CONFIG_DIR=self.tmp.name).pins, {"dune": 123, "e mc2": 7, "2 2 4": 9})

    def test_series_name_starting_with_a_hash_can_be_listed(self):
        review.append_line(self.dir / "ignore-series.txt", "#Murder")
        review.append_line(self.dir / "pins.txt", "#Love = 5")
        loaded = base.settings(CONFIG_DIR=self.tmp.name)
        self.assertEqual((loaded.ignore_series, loaded.pins), ({"murder"}, {"love": 5}))

    def test_hint_for_a_name_with_a_hash_works_when_pasted(self):
        lines = []
        store = Store(self.dir / "cache.db", 7)
        run([Series("#Murder", [OwnedBook("X", author="Nobody")])], base.settings(CONFIG_DIR=self.tmp.name),
            base.client(), store, "2026-01-01", lines.append)
        store.close()
        hint = next(line for line in lines if "ignore-series.txt: " in line and "add this" in line)
        (self.dir / "ignore-series.txt").write_text(hint.split("ignore-series.txt: ", 1)[1])
        self.assertEqual(base.settings(CONFIG_DIR=self.tmp.name).ignore_series, {"murder"})

    # 47
    def test_saved_list_line_is_flushed_to_disk(self):
        with mock.patch.object(os, "fsync", wraps=os.fsync) as fsync:
            review.append_line(self.dir / "pins.txt", "Dune = 50902")
        fsync.assert_called_once()

    # 50
    def test_empty_config_dir_is_the_default(self):
        self.assertEqual(config.directory({"CONFIG_DIR": " "}), Path("/config"))

    def test_schedule_is_found_in_a_folder_with_special_characters(self):
        folder = self.dir / "a#b?c%20"
        folder.mkdir()
        Store(folder / "cache.db", 7, clock=lambda: 100).finish({"abs"})
        self.assertEqual(Store.last_run(folder / "cache.db", 200), 100)
        self.assertEqual(Store.last_sources(folder / "cache.db"), {"abs"})


class StoreTests(unittest.TestCase):
    # 46
    def test_expired_lookups_are_removed_after_a_complete_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cache.db"
            now = [1_000_000]
            for day in range(20):
                now[0] = 1_000_000 + day * 86400
                store = Store(path, 7, clock=lambda: now[0])
                store.cached(f"key {day}", lambda: 1)
                store.finish({"abs"})
            db = sqlite3.connect(path)
            try:
                self.assertEqual(db.execute("SELECT count(*) FROM cache").fetchone()[0], 7)
            finally:
                db.close()

    def test_outbox_from_an_older_version_gets_the_new_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cache.db"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE outbox (id INTEGER PRIMARY KEY, message TEXT, targets TEXT, attempts INTEGER)")
            db.execute("INSERT INTO outbox (message, targets, attempts) VALUES (?, '[\"webhook\"]', 1)",
                       (json.dumps({"event": "new"}),))
            db.commit()
            db.close()
            Store(path, 7).finish({"abs"}, {"event": "new"}, {"webhook"})
            with cli.Outbox(path) as outbox:
                self.assertEqual(len(outbox.pending()), 2)


class CalibreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        base.calibre_library(self.dir, [("Idoru", "Bridge", 2.0, ["William Gibson"], ["EPUB"], {})])

    # 35
    def test_locked_library_is_not_read_past_the_lock(self):
        writer = sqlite3.connect(self.dir / "metadata.db", isolation_level=None)
        writer.execute("BEGIN EXCLUSIVE")
        try:
            with mock.patch.object(calibre_source, "BUSY_MS", 50), self.assertRaises(sqlite3.OperationalError):
                calibre_source.read(self.dir)
        finally:
            writer.execute("ROLLBACK")
            writer.close()

    def test_unfinished_write_blocks_the_immutable_fallback(self):
        real = calibre_source._connect

        def read_only_mount(path, immutable=False):
            if immutable:
                return real(path, immutable=True)
            broken = mock.Mock()
            broken.execute.side_effect = sqlite3.OperationalError("unable to open database file")
            return broken
        with mock.patch.object(calibre_source, "_connect", read_only_mount):
            self.assertEqual(len(calibre_source.read(self.dir)), 1)
            for name in ("metadata.db-journal", "metadata.db-wal"):
                (self.dir / name).write_bytes(b"x")
                with self.subTest(name), self.assertRaises(sqlite3.OperationalError):
                    calibre_source.read(self.dir)
                (self.dir / name).unlink()

    # 49
    def test_undecodable_title_does_not_fail_the_library(self):
        db = sqlite3.connect(self.dir / "metadata.db")
        db.execute("UPDATE books SET title = CAST(x'49646fff' AS TEXT)")
        db.commit()
        db.close()
        self.assertEqual(calibre_source.read(self.dir)[0].books[0].title, "Ido\ufffd")


class WaitTests(unittest.TestCase):
    # 48
    def test_time_spent_suspended_counts_as_waited(self):
        now, slept = [0.0], []

        def sleep(seconds):
            slept.append(seconds)
            now[0] += seconds + (8 * 3600 if len(slept) == 2 else 0)  # suspended once
        with mock.patch("builtins.print"):
            cli._wait(24 * 3600, sleep, lambda: now[0])
        self.assertEqual(now[0], 24 * 3600)


if __name__ == "__main__":
    unittest.main()
