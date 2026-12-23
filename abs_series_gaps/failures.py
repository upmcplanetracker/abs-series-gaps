"""Which failures were already notified, so a restart loop does not send the same message every minute.

A configuration error ends the service and the container's restart policy
starts it again: without this, an expired key means a message per restart.
Kept in CONFIG_DIR/.failures, not in cache.db, which may be what failed.
Best effort: if the file can't be read or written, the message is sent.
"""

import hashlib
import json
import re
import time

NAME = ".failures"
# The same failure is sent again after this long; just under a day, for daily runs.
REPEAT_AFTER = 23 * 3600


def _key(text):
    """Hash of the text without words holding a digit (times, request IDs); the file never holds the text itself."""
    return hashlib.sha256(re.sub(r"\w*\d\w*", "", text).encode(errors="backslashreplace")).hexdigest()


def _load(directory, now):
    """{key: time sent} still within REPEAT_AFTER; entries from the future (clock went back) don't count."""
    try:
        sent = json.loads((directory / NAME).read_text(encoding="utf-8"))
        return {key: at for key, at in sent.items() if 0 <= now - at < REPEAT_AFTER}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def already_sent(directory, text):
    """True if this failure was delivered recently and no run has completed since."""
    return _key(text) in _load(directory, time.time())


def record(directory, text):
    """Remember a delivered failure."""
    now = time.time()
    partial = directory / f"{NAME}.partial"
    try:
        partial.write_text(json.dumps({**_load(directory, now), _key(text): now}), encoding="utf-8")
        partial.replace(directory / NAME)
    except OSError:
        pass


def clear(directory):
    """A run completed: the next failure is news again."""
    try:
        (directory / NAME).unlink(missing_ok=True)
    except OSError:
        pass
