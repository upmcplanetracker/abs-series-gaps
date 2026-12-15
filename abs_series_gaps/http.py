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

HOMEPAGE = "https://github.com/upmcplanetracker/abs-series-gaps"
# Identifies the project to Hardcover and ABS, with a way to reach it.
USER_AGENT = f"abs-series-gaps/{__version__} (+{HOMEPAGE})"

# Everything that can go wrong in transit or while decoding a body: refused or
# reset connections, TLS errors and timeouts (OSError), truncated or garbled
# HTTP (HTTPException), and bodies that are not UTF-8 JSON (ValueError).
TRANSIENT = (OSError, http.client.HTTPException, ValueError)


class PostRedirectRefused(urllib.request.HTTPRedirectHandler):
    """Follow redirects for GET and HEAD only.

    urllib answers a POST redirected with 301/302/303 by sending a GET without
    the body; the target then replies 200 and a notification or query is
    "delivered" nowhere. Refusing makes the 3xx an ordinary HTTPError.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if req.get_method() not in ("GET", "HEAD"):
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
        super().__init__(redact_module.redact(message))
        self.status = status


def _error_body(err):
    """Up to 300 bytes of an error response; the read itself may fail."""
    try:
        return err.read(300).decode(errors="replace") if err.fp else ""
    except TRANSIENT:
        return ""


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
                raw = resp.read()
                _debug(f"<- {resp.status} {raw.decode(errors='replace')}")
                return json.loads(raw)
        except urllib.error.HTTPError as err:
            # The body names the problem, e.g. which Hardcover scope is missing.
            detail = _error_body(err)
            _debug(f"<- {err.code} {detail}")
            error = ApiError(f"HTTP {err.code} from {url} {detail}".rstrip() + redirect_hint(err), err.code)
            if err.code == 429:
                after = ((err.headers and err.headers.get("Retry-After")) or "").strip()
                wait = int(after) if after.isdecimal() else 60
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
