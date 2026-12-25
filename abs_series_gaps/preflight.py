"""Startup check of every run: each source and the Hardcover key, before the full library read."""

import re
import sqlite3

from . import abs_source, calibre_source
from .hardcover import ME
from .http import ApiError, request_json
from .text import as_text

# API keys were added in Audiobookshelf 2.26.0.
MIN_ABS = (2, 26, 0)


class KeyProblem(Exception):
    """A key was rejected: a configuration error, not something a retry fixes."""


def _version(text):
    parts = re.findall(r"\d+", text)[:3]
    return tuple(int(p) for p in parts) if parts else None


def check(config, client, get=None):
    """Return log lines: both connections, then library totals; raise KeyProblem or ApiError.

    KeyProblem: a key is wrong, expired or lacks access (fix the setting).
    ApiError:   a service could not be reached or answered oddly (retry later).
    """
    get = get or request_json
    lines = []
    if config.uses_abs:
        lines += _abs(config, get)
    libraries = config.calibre_libraries or []
    calibre, missing = [], []
    for path in libraries:
        try:
            calibre.append((path, _calibre(path)))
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
    users = reply.get("me") if isinstance(reply.get("me"), list) else []
    name = as_text(users[0].get("username")) or "?" if users and isinstance(users[0], dict) else "?"
    lines.append(f"Hardcover: key OK (user {name})")
    return lines + _totals(config, get, calibre)


def _calibre(path):
    """(books with a file, of those in a series, series); raises LibraryMissing if it isn't there."""
    try:
        return calibre_source.summary(path)
    except sqlite3.Error as err:
        # Locked or being rewritten by Calibre: a failed run, retried later.
        raise ApiError(f"cannot read Calibre library {path}: {err}") from None


def _n(count):
    return "?" if count is None else f"{count:,}"


def _totals(config, get, calibre):
    """Library size per source and per library:

    Libraries: 1,646 items (Audiobookshelf 1,234, Calibre 412)
       Audiobookshelf / Audiobooks: 987 items
       Audiobookshelf / Podcasts: 12 items (podcast library, not checked)
       Calibre /calibre: 412 books (380 in 96 series)

    Counting is for information only: an ABS error here is a warning, not a failed run.
    """
    detail, per_source, warning = [], [], None
    if config.uses_abs:
        try:
            found = abs_source.library_inventory(config.abs_url, config.abs_token, config.libraries, get)
        except ApiError as err:
            warning = f"warning: could not count Audiobookshelf items: {err}"
            found = None
        if found is not None:
            for lib in found:
                why = ("" if lib.checked else
                       f" ({lib.media_type} library, not checked)" if lib.media_type != "book" else
                       " (not in LIBRARIES, not checked)")
                detail.append(f"   Audiobookshelf / {lib.name}: {_n(lib.items)} items{why}")
            per_source.append(("Audiobookshelf", [lib.items for lib in found]))
    for path, (books, in_series, series) in calibre:
        detail.append(f"   Calibre {path}: {books:,} books ({in_series:,} in {series:,} series)")
    if calibre:
        per_source.append(("Calibre", [books for _, (books, _, _) in calibre]))

    known = [n for _, counts in per_source for n in counts if n is not None]
    unknown = any(n is None for _, counts in per_source for n in counts)
    total = f"{sum(known):,}{'+' if unknown else ''}"
    parts = [f"{name} {sum(n for n in counts if n is not None):,}" for name, counts in per_source]
    lines = [warning] if warning else []
    if per_source:
        split = f" ({', '.join(parts)})" if len(per_source) > 1 else f" in {per_source[0][0]}"
        lines.append(f"Libraries: {total} items{split}")
    return lines + detail


def _abs(config, get):
    """Audiobookshelf reachability, key and version lines."""
    lines = []
    try:
        status = get(f"{config.abs_url}/status", "")
    except ApiError as err:
        raise ApiError(f"cannot reach Audiobookshelf at {config.abs_url} (check ABS_URL and port): {err}") from None
    version = as_text(status.get("serverVersion")) if isinstance(status, dict) else ""
    try:
        me = get(f"{config.abs_url}/api/me", config.abs_token)
    except ApiError as err:
        if err.status in (401, 403):
            raise KeyProblem(f"Audiobookshelf rejected ABS_API_KEY (HTTP {err.status}); "
                             "create a new key in Settings > API Keys") from None
        raise
    user = as_text(me.get("username")) or "?" if isinstance(me, dict) else "?"
    lines.append(f"Audiobookshelf {version or '(version unknown)'} at {config.abs_url}: key OK (user {user})")
    parsed = _version(version)
    if parsed and parsed < MIN_ABS:
        lines.append(f"warning: Audiobookshelf {version} is older than 2.26.0, which this tool needs")

    return lines
