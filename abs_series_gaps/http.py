"""Minimal JSON-over-HTTP helper built on the standard library."""

import json
import time
import urllib.error
import urllib.request

from . import __version__

USER_AGENT = f"abs-series-gaps/{__version__}"


class ApiError(Exception):
    """A request failed permanently. `status` is None for network errors."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def request_json(url, token, body=None, retries=3, timeout=45, sleep=time.sleep):
    """GET `url`, or POST `body` as JSON, and return the decoded response.

    Retries 429 (honoring Retry-After), 5xx and network errors.
    """
    headers = {"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=headers)
        wait = 2 ** attempt
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as err:
            # The body names the problem, e.g. which Hardcover scope is missing.
            detail = err.read(300).decode(errors="replace") if err.fp else ""
            error = ApiError(f"HTTP {err.code} from {url} {detail}".rstrip(), err.code)
            if err.code == 429:
                after = err.headers.get("Retry-After", "")
                wait = int(after) if after.isdigit() else 60
                # A long wait means the daily quota is gone: stop, do not sleep for hours.
                if wait > 300:
                    raise error from None
            elif err.code < 500:
                raise error from None
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as err:
            error = ApiError(f"{err} from {url}")
        if attempt < retries:
            sleep(wait)
    raise error
