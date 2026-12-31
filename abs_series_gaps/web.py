"""Serves report.json and report.txt over HTTP (WEB_PORT), for dashboards such as Homepage."""

import http.server
import socket
import threading

# The only files that can be read, whatever is asked for: the config folder also holds the cache.
FILES = {"/report.json": "application/json", "/report.txt": "text/plain"}


class _Handler(http.server.BaseHTTPRequestHandler):
    timeout = 15  # seconds without a byte; or a client that says nothing would hold a thread for good

    def do_GET(self):
        path = self.path.partition("?")[0]
        if path not in FILES:
            self._reply(404, "text/plain", b"Here: /report.json and /report.txt\n")
            return
        try:
            data = (self.server.directory / path[1:]).read_bytes()
        except FileNotFoundError:
            self._reply(404, "text/plain", b"No run has completed yet.\n")
        except OSError:
            self._reply(500, "text/plain", b"The report can't be read.\n")
        else:
            self._reply(200, FILES[path], data)

    do_HEAD = do_GET

    def _reply(self, status, kind, data):
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def version_string(self):
        return "abs-series-gaps"

    def log_message(self, *_):
        """Not in the log: a dashboard asks every few seconds."""


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, family, directory):
        self.address_family, self.directory = family, directory
        super().__init__(address, _Handler)

    def server_bind(self):
        if self.address_family == socket.AF_INET6:
            # One socket for IPv4 and IPv6.
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        # Not HTTPServer's: that one looks up the host name, which can take long without DNS.
        socket_address = self.server_address
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(socket_address)
        self.server_address = self.socket.getsockname()
        self.server_name, self.server_port = "", self.server_address[1]

    def handle_error(self, *_):
        """A client that hangs up halfway is no reason for a traceback in the log."""


def start(port, directory):
    """Serve in the background; raises OSError if the port can't be used. Returns the server."""
    try:
        server = _Server(("::", port), socket.AF_INET6, directory)
    except OSError:
        # No IPv6 in this container. Any other problem shows again here.
        server = _Server(("0.0.0.0", port), socket.AF_INET, directory)
    threading.Thread(target=server.serve_forever, name="web", daemon=True).start()
    return server
