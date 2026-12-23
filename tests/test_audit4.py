"""Boundary audit 4: fixes 52-61 in plan.md, one test or more per row."""

import http.server
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import test_app as base
from abs_series_gaps import __main__ as cli
from abs_series_gaps import failures, health, http as http_module, notify, redact
from abs_series_gaps.models import OwnedBook, Series
from abs_series_gaps.run import run
from abs_series_gaps.store import Store


class RedactTests(unittest.TestCase):
    # 52
    def test_titles_with_the_word_bearer_are_left_alone(self):
        for text in ("The Bearer of Bad News", "   [MISSING] #2 The Ring Bearer (2020-01-01) [20]",
                     "add this line to pins.txt: Standard Bearer = 50902", "Torchbearer rising2024 again",
                     "Bearer 1939-1945: A Memoir"):
            with self.subTest(text):
                self.assertEqual(redact.redact(text), text)

    def test_bearer_credentials_are_still_masked(self):
        for text in ("Authorization: Bearer opaque-123", "bearer 0a1b2c3d4e5f", "Bearer tk_abc123def456"):
            with self.subTest(text):
                self.assertIn("[redacted]", redact.redact(text))


def named(i, asin=True):
    return Series(f"Series {i}", [OwnedBook("One", "1", author="A. Writer", asin=f"B{i:09}" if asin else "")])


class OutageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conf = base.settings(CONFIG_DIR=self.tmp.name)

    def store(self):
        store = Store(Path(self.tmp.name) / "cache.db", 7)
        self.addCleanup(store.close)
        return store

    def pinned(self, series):
        self.conf.pins = {f"series {i}": 7 for i in range(99)}
        return series

    # 53
    def test_cached_series_between_failures_do_not_hide_an_outage(self):
        series = self.pinned([named(i) for i in range(30)])
        store = self.store()
        run(series[::2], self.conf, base.client(), store, "2026-01-01", lambda line: None)

        def down(url, token, body):
            raise http_module.ApiError("HTTP 503")
        client = base.client(down)
        with self.assertRaisesRegex(http_module.ApiError, "in a row"):
            run(series, self.conf, client, store, "2026-01-01", lambda line: None)
        # 5 lookups and one probe, not one request for each of the 15 uncached series.
        self.assertLessEqual(client.requests, 6)

    def test_series_that_always_fail_do_not_abort_a_run_while_hardcover_works(self):
        series = self.pinned([named(i) for i in range(30)])
        store = self.store()
        run(series[::2], self.conf, base.client(), store, "2026-01-01", lambda line: None)

        def broken_series(url, token, body):
            if "query Me" in body["query"]:
                return base.fake_post(url, token, body)
            raise http_module.ApiError("query timed out")
        failed = run(series, self.conf, base.client(broken_series), store, "2026-01-01", lambda line: None)
        self.assertEqual(failed, 15)

    # 56
    def test_series_without_its_book_list_is_an_error_not_an_empty_series(self):
        def post(url, token, body):
            if "query SeriesBooks" in body["query"]:
                return {"data": {"series": [{"id": 7, "name": "S", "slug": "s", "author": None,
                                             "book_series": None}]}}
            return base.fake_post(url, token, body)
        with self.assertRaisesRegex(http_module.ApiError, "book_series"):
            base.client(post).series_books(7)

    # 58
    def test_series_that_failed_in_the_first_run_is_not_new_in_the_second(self):
        series = self.pinned([named(1), named(2)])

        def one_fails(url, token, body):
            if "query Editions" in body["query"] and "B000000002" in json.dumps(body["variables"]):
                raise http_module.ApiError("HTTP 502")
            return base.fake_post(url, token, body)
        store = self.store()
        self.assertEqual(run(series, self.conf, base.client(one_fails), store, "2026-01-01", lambda line: None), 1)
        store.finish()

        def other_ids(url, token, body):
            reply = json.loads(json.dumps(base.fake_post(url, token, body)))
            for row in reply["data"].get("series") or []:
                for entry in row.get("book_series", []):
                    entry["book"]["id"] += 1000
            return reply
        lines = []
        store = self.store()
        run(series, self.conf, base.client(other_ids), store, "2026-01-01", lines.append)
        store.finish()
        found = [line for line in lines if "[MISSING]" in line and "Tags:" not in line]
        self.assertTrue(found)
        self.assertFalse([line for line in found if line.endswith("NEW") or "  NEW" in line])

        # Known now: a book that appears later is news again.
        lines = []
        store = self.store()

        def later(url, token, body):
            reply = other_ids(url, token, body)
            for row in reply["data"].get("series") or []:
                row["book_series"].append({"position": 6, "book": {
                    "id": 6000, "title": "Six", "release_date": "2025-01-01", "slug": "b6"}})
            return reply
        store._db.execute("DELETE FROM cache")
        store._db.commit()
        run(series, self.conf, base.client(later), store, "2026-01-01", lines.append)
        self.assertTrue([line for line in lines if "Six" in line and "NEW" in line])


class NonUtf8Tests(base.RunOnceBase):
    # 54
    def test_calibre_path_that_is_not_utf8(self):
        library = self.dir / os.fsdecode(b"B\xfccher")
        library.mkdir()
        base.calibre_library(library, [("Two", "Saga of Tests ü", 2.0, ["A. Writer"], ["EPUB"], {})])
        os.environ["CALIBRE_LIBRARY"] = str(library)
        self.assertEqual([self.go(), self.go()], [0, 0])
        self.assertIn("B\\udcfccher", (self.dir / "report.txt").read_text(encoding="utf-8"))

    def test_lone_surrogate_in_a_title_costs_no_run(self):
        with mock.patch.object(cli.abs_source, "fetch_series", return_value=[
                Series("Saga of Tests ü", [OwnedBook("One \ud83d", "1", author="A. Writer", asin="B000000001")])]):
            self.assertEqual(self.go(), 0)
        json.loads((self.dir / "report.json").read_text(encoding="utf-8"))


class NtfyLimitTests(unittest.TestCase):
    # 55
    def test_message_stays_under_the_ntfy_limit(self):
        settings = notify.load({"NTFY_URL": "http://ntfy/books"}, lambda env, name: env.get(name, ""))
        books = [{"kind": "missing", "new": True, "series": "シリーズ" * 20, "author": "", "position": float(i),
                  "title": "本" * 120, "release_date": "2020-01-01", "hardcover_id": i,
                  "url": "https://hardcover.app/books/" + "x" * 90} for i in range(12)]
        message = notify.for_run(settings, books, "Summary: 1 series", {})
        payload = settings.targets[0].payload(message)
        self.assertLessEqual(len(payload["message"].encode()), 4096)
        self.assertIn("report.txt", payload["message"][-60:])
        self.assertTrue(payload["message"].startswith("シリーズ"))

    def test_short_message_is_unchanged(self):
        settings = notify.load({"NTFY_URL": "http://ntfy/books"}, lambda env, name: env.get(name, ""))
        self.assertEqual(settings.targets[0].payload(notify.failure("no"))["message"], "no")


class FailureKeyTests(unittest.TestCase):
    # 57
    def test_request_ids_do_not_make_a_failure_new(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            failures.record(directory, "HTTP 403 from https://x/ Ray ID: 8f3a2bc91d0e4f55")
            self.assertTrue(failures.already_sent(directory, "HTTP 403 from https://x/ Ray ID: a01bcd77f2e9c311"))
            self.assertFalse(failures.already_sent(directory, "HTTP 403 from https://other/ Ray ID: 8f3a2bc91d0e4f55"))


class HealthTests(unittest.TestCase):
    # 59
    def test_file_from_the_future_is_not_a_sign_of_life(self):
        with tempfile.TemporaryDirectory() as tmp:
            health.touch(tmp)
            now = time.time()
            self.assertEqual(health.check(tmp, lambda: now)[0], 0)
            self.assertEqual(health.check(tmp, lambda: now - 60)[0], 0)
            self.assertEqual(health.check(tmp, lambda: now - 30 * 86400)[0], 1)


class SlowServer:
    """Local server whose reply is written by `answer(handler)`."""

    def __init__(self, answer):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                try:
                    answer(self)
                except OSError:
                    pass

            def log_message(self, *args):
                pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class BodyTests(unittest.TestCase):
    def serve(self, answer):
        server = SlowServer(answer)
        self.addCleanup(server.close)
        patcher = mock.patch.dict(os.environ, {"no_proxy": "*", "NO_PROXY": "*"})
        patcher.start()
        self.addCleanup(patcher.stop)
        return server.url

    # 60
    def test_trickling_reply_ends(self):
        def trickle(handler):
            handler.send_response(200)
            handler.send_header("Content-Length", "100000")
            handler.end_headers()
            for _ in range(100):
                handler.wfile.write(b" ")
                handler.wfile.flush()
                time.sleep(0.05)
        url = self.serve(trickle)
        started = time.monotonic()
        with mock.patch.object(http_module, "BODY_SECONDS", 0.3, create=True), \
                self.assertRaisesRegex(http_module.ApiError, "too long"):
            http_module.request_json(url, "t", retries=0, timeout=10)
        self.assertLess(time.monotonic() - started, 3)

    def test_truncated_reply_is_still_an_error(self):
        def cut(handler):
            handler.send_response(200)
            handler.send_header("Content-Length", "100")
            handler.end_headers()
            handler.wfile.write(b"[1]")
        with self.assertRaisesRegex(http_module.ApiError, "IncompleteRead"):
            http_module.request_json(self.serve(cut), "t", retries=0)

    def test_chunked_reply_is_read_whole(self):
        def chunked(handler):
            handler.protocol_version = "HTTP/1.1"
            handler.send_response(200)
            handler.send_header("Transfer-Encoding", "chunked")
            handler.end_headers()
            for part in (b"[1,", b"2]"):
                handler.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
                handler.wfile.flush()
            handler.wfile.write(b"0\r\n\r\n")
            handler.close_connection = True
        self.assertEqual(http_module.request_json(self.serve(chunked), "t", retries=0), [1, 2])

    # 61
    def test_retry_after_zero_still_backs_off(self):
        def limited(handler):
            handler.send_response(429)
            handler.send_header("Retry-After", "0")
            handler.send_header("Content-Length", "0")
            handler.end_headers()
        waits = []
        with self.assertRaises(http_module.ApiError):
            http_module.request_json(self.serve(limited), "t", sleep=waits.append)
        self.assertEqual(waits, [1, 2, 4])


if __name__ == "__main__":
    unittest.main()
