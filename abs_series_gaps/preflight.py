"""Startup check of every run: each source and the Hardcover key, before the full library read."""

import re
import sqlite3

from . import calibre_source
from .http import ApiError, request_json

# API keys were added in Audiobookshelf 2.26.0.
MIN_ABS = (2, 26, 0)
ME = "query Me { me { username } }"


class KeyProblem(Exception):
    """A key was rejected: a configuration error, not something a retry fixes."""


def _version(text):
    parts = re.findall(r"\d+", text or "")[:3]
    return tuple(int(p) for p in parts) if parts else None


def check(config, client, get=None):
    """Return log lines describing both connections; raise KeyProblem or ApiError.

    KeyProblem: a key is wrong, expired or lacks access (fix the setting).
    ApiError:   a service could not be reached or answered oddly (retry later).
    """
    lines = []
    if config.uses_abs:
        lines += _abs(config, get or request_json)
    libraries = config.calibre_libraries or []
    missing = []
    for path in libraries:
        try:
            lines.append(_calibre(path))
        except calibre_source.LibraryMissing as err:
            missing.append(err)
            lines.append(f"warning: {err}; skipping it (check the volume mount and CALIBRE_LIBRARY)")
    # Only a configuration error when nothing at all is left to read.
    if missing and not config.uses_abs and len(missing) == len(libraries):
        raise KeyProblem("; ".join(str(err) for err in missing))

    try:
        reply = client.query(ME, {})
    except ApiError as err:
        if err.status in (401, 403):
            raise KeyProblem("Hardcover rejected HARDCOVER_TOKEN (expired, revoked or missing read:catalog); "
                             f"create a new key in Hardcover account settings > API. Detail: {err}") from None
        raise
    users = reply.get("me") or []
    name = users[0].get("username", "?") if users and isinstance(users[0], dict) else "?"
    lines.append(f"Hardcover: key OK (user {name})")
    return lines


def _calibre(path):
    """One line per Calibre library; raises LibraryMissing if it isn't there."""
    try:
        books, series = calibre_source.summary(path)
    except sqlite3.Error as err:
        # Locked or being rewritten by Calibre: a failed run, retried later.
        raise ApiError(f"cannot read Calibre library {path}: {err}") from None
    return f"Calibre library {path}: {books} books in {series} series"


def _abs(config, get):
    """Audiobookshelf reachability, key and version lines."""
    lines = []
    try:
        status = get(f"{config.abs_url}/status", "")
    except ApiError as err:
        raise ApiError(f"cannot reach Audiobookshelf at {config.abs_url} (check ABS_URL and port): {err}") from None
    version = status.get("serverVersion", "") if isinstance(status, dict) else ""
    try:
        me = get(f"{config.abs_url}/api/me", config.abs_token)
    except ApiError as err:
        if err.status in (401, 403):
            raise KeyProblem(f"Audiobookshelf rejected ABS_API_KEY (HTTP {err.status}); "
                             "create a new key in Settings > API Keys") from None
        raise
    user = me.get("username", "?") if isinstance(me, dict) else "?"
    lines.append(f"Audiobookshelf {version or '(version unknown)'} at {config.abs_url}: key OK (user {user})")
    parsed = _version(version)
    if parsed and parsed < MIN_ABS:
        lines.append(f"warning: Audiobookshelf {version} is older than 2.26.0, which this tool needs")

    return lines
