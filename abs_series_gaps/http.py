"""Minimal JSON-over-HTTP helper built on the standard library."""

import http.client
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from . import __version__
from . import redact as redact_module
from .text import one_line

HOMEPAGE = "https://github.com/upmcplanetracker/abs-series-gaps"
# Identifies the project to Hardcover and ABS, with a way to reach it.
USER_AGENT = f"abs-series-gaps/{__version__} (+{HOMEPAGE})"

# Everything that can go wrong in transit or while decoding a body: refused or
# reset connections, TLS errors and timeouts (OSError), truncated or garbled
# HTTP (HTTPException), and bodies that are not UTF-8 JSON (ValueError).
TRANSIENT = (OSError, http.client.HTTPException, ValueError)


def same_site(old, new):
    """True if a redirect from `old` to `new` reaches the same server: same host and port, or its https side."""
    ports = {"http": 80, "https": 443}
    before, after = urllib.parse.urlsplit(old), urllib.parse.urlsplit(new)
    if before.hostname != after.hostname:
        return False
    if (before.scheme, after.scheme) == ("http", "https"):
        return True
    return before.scheme == after.scheme and (before.port or ports.get(before.scheme)) == (
        after.port or ports.get(after.scheme))


class PostRedirectRefused(urllib.request.HTTPRedirectHandler):
    """Follow redirects for GET and HEAD only, and only on the same server (same_site).

    urllib answers a POST redirected with 301/302/303 by sending a GET without
    the body; the target then replies 200 and a notification or query is
    "delivered" nowhere. urllib also copies the Authorization header to whatever
    host a redirect names, which would hand it the API key. Refusing makes the
    3xx an ordinary HTTPError.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if req.get_method() not in ("GET", "HEAD") or not same_site(req.full_url, newurl):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# Process-wide, so urllib.request.urlopen (used here and in notify) applies it.
urllib.request.install_opener(urllib.request.build_opener(PostRedirectRefused))


def header_safe(value, name):
    """Return `value` if it can go in an HTTP header, else raise ValueError naming `name`.

    A newline or non-ASCII character (a second line in a key file, a stray
    character from copying) would otherwise fail every request as if the
    network were down, and be retried every interval.
    """
    if value and not (value.isascii() and value.isprintable()):
        raise ValueError(f"{name}: contains a line break or non-ASCII character; paste the key again")
    return value


def check_url(value, name):
    """Return `value` if it is an http(s) URL that urllib can request, else raise ValueError naming `name`.

    Anything else would fail every request as if the network were down. The
    value is not echoed: it can hold a password.
    """
    try:
        parts = urllib.parse.urlsplit(value)
        _ = parts.port  # raises ValueError if it is not a valid port number
    except ValueError:
        raise ValueError(f"{name}: invalid host or port") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"{name}: must start with http:// or https:// followed by a host")
    if "@" in parts.netloc:
        raise ValueError(f"{name}: user:password@ in the URL is not supported")
    if any(c.isspace() or not c.isprintable() for c in value) or not (parts.path + parts.query).isascii():
        raise ValueError(f"{name}: contains a space, line break or non-ASCII character")
    return value


def redirect_hint(err):
    """ "; redirected to https://host, use that URL" for a 3xx HTTPError, else "".

    Only scheme and host: the path of a webhook URL can hold its token.
    """
    if not 300 <= err.code < 400:
        return ""
    location = urllib.parse.urlsplit((err.headers and err.headers.get("Location")) or "")
    if not location.netloc:
        return "; redirected, use the URL it points to"
    return f"; redirected to {location.scheme}://{location.netloc}, use that URL"


# Set by DEBUG=true: every request and raw reply goes to stderr; credential fields are redacted.
DEBUG = False
# Replies are cut here; ABS series pages can be megabytes.
DEBUG_LIMIT = 4000
# Error messages are cut here: some quote a whole reply, and go into notifications.
ERROR_LIMIT = 1000
# Read from an error response, of which the message shows only the start.
ERROR_BODY_BYTES = 4096


# The socket timeout only limits the wait for the next bytes: a reply that keeps
# trickling would hold the run for good, and one without end would fill the memory.
BODY_SECONDS = 600
BODY_BYTES = 256 * 1024 * 1024


redact = redact_module.redact


def _debug(message):
    if DEBUG:
        message = redact(message)
        text = message if len(message) <= DEBUG_LIMIT else message[:DEBUG_LIMIT] + f" ... ({len(message)} chars)"
        print(f"debug: {text}", file=sys.stderr, flush=True)


class ApiError(Exception):
    """A request failed permanently. `status` is None for network errors."""

    def __init__(self, message, status=None):
        # Error bodies are echoed into the log; they must not carry credentials.
        message = one_line(redact_module.redact(message))
        super().__init__(message if len(message) <= ERROR_LIMIT else message[:ERROR_LIMIT] + " ...")
        self.status = status


def error_body(err, limit=300):
    """Up to `limit` characters of an error response, redacted; the response is then closed.

    Redacted before it is cut: the start of a key at the cut would match no pattern.
    The read itself may fail.
    """
    try:
        return one_line(redact(err.read(ERROR_BODY_BYTES).decode(errors="replace")))[:limit] if err.fp else ""
    except TRANSIENT:
        return ""
    finally:
        err.close()


def _read_body(resp):
    """The whole reply; raises one of TRANSIENT if it is cut off, too slow or too large."""
    deadline = time.monotonic() + BODY_SECONDS
    raw = bytearray()
    # read1 returns after each piece that arrives; read would wait for a full block.
    while piece := resp.read1(1 << 16):
        raw += piece
        if len(raw) > BODY_BYTES:
            raise ValueError(f"reply is larger than {BODY_BYTES >> 20} MB")
        if time.monotonic() > deadline:
            raise TimeoutError(f"reply took too long (over {BODY_SECONDS:g} seconds)")
    if resp.length:
        # Unlike read(), read1 does not report a connection closed before Content-Length bytes.
        raise http.client.IncompleteRead(bytes(raw), resp.length)
    return bytes(raw)


def request_json(url, token, body=None, retries=3, timeout=45, sleep=time.sleep):
    """GET `url`, or POST `body` as JSON, and return the decoded response.

    Retries 429 (honoring Retry-After), 5xx, and network or decode errors.
    """
    headers = {"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=headers)
        wait = 2 ** attempt
        # The URL and body only; the Authorization header is never logged.
        _debug(f"{'POST' if body is not None else 'GET'} {url}"
               + (f" {json.dumps(body, ensure_ascii=False)}" if body is not None else ""))
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = _read_body(resp)
                _debug(f"<- {resp.status} {raw.decode(errors='replace')}")
                return json.loads(raw)
        except urllib.error.HTTPError as err:
            # The body names the problem, e.g. which Hardcover scope is missing.
            detail = error_body(err)
            _debug(f"<- {err.code} {detail}")
            error = ApiError(f"HTTP {err.code} from {url} {detail}".rstrip() + redirect_hint(err), err.code)
            if err.code == 429:
                after = ((err.headers and err.headers.get("Retry-After")) or "").strip()
                # "0" would use up the retries within a second.
                wait = max(int(after), wait) if after.isdecimal() else 60
                # A long wait means the daily quota is gone: stop, do not sleep for hours.
                if wait > 300:
                    raise error from None
            elif err.code < 500:
                raise error from None
        except TRANSIENT as err:
            error = ApiError(f"{type(err).__name__}: {err} from {url}")
        if attempt < retries:
            sleep(wait)
    raise error


def expect(value, kind, what):
    """Return `value` if it is a `kind`, else raise ApiError naming `what`.

    Turns a response of the wrong shape (a proxy error page, a changed API)
    into an ordinary API failure instead of a KeyError deep in the caller.
    """
    if not isinstance(value, kind):
        raise ApiError(f"unexpected response: {what} is {type(value).__name__}")
    return value
