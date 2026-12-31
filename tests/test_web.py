"""0.7.0: report.json and report.txt over HTTP (WEB_PORT)."""

import contextlib
import http.client
import io
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_app as base  # noqa: F401 - same import order as the other tests
from abs_series_gaps import __main__ as cli
from abs_series_gaps import config, web


class WebTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.server = web.start(0, self.folder)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def ask(self, path, method="GET"):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(connection.close)
        connection.request(method, path)
        reply = connection.getresponse()
        return reply, reply.read()

    def test_the_two_files(self):
        self.assertEqual(self.ask("/report.json")[0].status, 404)
        (self.folder / "report.json").write_text(json.dumps({"summary": {"missing": 3}}), encoding="utf-8")
        (self.folder / "report.txt").write_text("Bücher\n", encoding="utf-8")
        reply, body = self.ask("/report.json?t=1")
        self.assertEqual((reply.status, json.loads(body)["summary"]["missing"]), (200, 3))
        self.assertEqual(reply.headers["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(reply.headers["Server"], "abs-series-gaps")
        self.assertEqual(self.ask("/report.txt")[1].decode(), "Bücher\n")
        reply, body = self.ask("/report.txt", "HEAD")
        self.assertEqual((reply.headers["Content-Length"], body), ("8", b""))

    def test_nothing_else(self):
        (self.folder / "cache.db").write_text("private", encoding="utf-8")
        for path in ("/", "/cache.db", "/../cache.db", "//report.json/../cache.db", "/%2e%2e/etc/passwd",
                     "/report.json/"):
            with self.subTest(path):
                reply, body = self.ask(path)
                self.assertEqual(reply.status, 404)
                self.assertNotIn(b"private", body)
        self.assertEqual(self.ask("/report.json", "POST")[0].status, 501)

    def test_a_file_that_cannot_be_read(self):
        (self.folder / "report.json").mkdir()
        self.assertEqual(self.ask("/report.json")[0].status, 500)

    def test_a_client_that_hangs_up_is_no_traceback(self):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            with socket.create_connection(("127.0.0.1", self.server.server_port)) as client:
                client.sendall(b"GET /report.json HT")
            self.ask("/report.json")
        self.assertEqual(errors.getvalue(), "")

    def test_without_ipv6(self):
        real = web._Server

        def only_ipv4(address, family, directory):
            if family == socket.AF_INET6:
                raise OSError("no IPv6")
            return real(address, family, directory)
        with mock.patch.object(web, "_Server", only_ipv4):
            server = web.start(0, self.folder)
        self.assertEqual(server.address_family, socket.AF_INET)
        server.shutdown()
        server.server_close()


class SettingTests(unittest.TestCase):
    def test_port(self):
        self.assertEqual(config.web_port({}), 0)
        self.assertEqual(config.web_port({"WEB_PORT": " 8765 "}), 8765)
        for value in ("80", "70000", "x"):
            with self.subTest(value), self.assertRaisesRegex(ValueError, "WEB_PORT"):
                config.web_port({"WEB_PORT": value})

    def run_main(self, port, hours, run_status=2):
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cli, "run_once", return_value=run_status), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main({"WEB_PORT": str(port), "RUN_INTERVAL_HOURS": str(hours), "CONFIG_DIR": tmp},
                              lambda _: None)
        return status, out.getvalue(), err.getvalue()

    def test_a_port_in_use_is_a_configuration_error(self):
        with socket.create_server(("0.0.0.0", 0)) as taken:
            port = taken.getsockname()[1]
            status, _, err = self.run_main(port, 24)
        self.assertEqual(status, 2)
        self.assertIn(f"WEB_PORT: cannot listen on port {port}", err)

    def test_only_in_loop_mode(self):
        with mock.patch.object(web, "start") as start:
            _, _, err = self.run_main(8765, 0)
            start.assert_not_called()
            self.assertIn("WEB_PORT needs RUN_INTERVAL_HOURS", err)
            _, out, _ = self.run_main(8765, 24)
            start.assert_called_once()
            self.assertIn("on port 8765, without a login", out)


if __name__ == "__main__":
    unittest.main()
