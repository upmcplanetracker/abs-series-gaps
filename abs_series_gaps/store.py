"""SQLite cache of Hardcover lookups and of previously reported gaps."""

import json
import sqlite3
import time
import urllib.parse
import zlib
from pathlib import Path

# Bump when the shape of cached lookups changes; older entries are then dropped.
CACHE_VERSION = 5
# Cached values that fail to decode are treated as missing and fetched again.
DECODE_ERRORS = (ValueError, KeyError, TypeError)
# Seconds to wait for another connection's lock before SQLITE_BUSY.
BUSY_TIMEOUT = 30
# Primary result codes meaning another connection holds the database: transient, not a setup problem.
BUSY = (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


# Lookups expire between this share of CACHE_DAYS and all of it, so those of one
# run (a first run looks up everything) don't all come due in the same later run.
EARLIEST_EXPIRY = 0.7


def is_busy(err):
    """True if a sqlite3 error means "locked by someone else, try later"."""
    # The low byte is the primary code; SQLITE_BUSY_SNAPSHOT and the like add to it.
    return (getattr(err, "sqlite_errorcode", None) or 0) & 0xFF in BUSY


def _read_only(path):
    """Read-only connection; the path is quoted, as "?", "#" and "%" mean something in a URI."""
    return sqlite3.connect(f"file:{urllib.parse.quote(str(path))}?mode=ro", uri=True, timeout=5)


class Store:
    """Key/value cache with expiry, plus the set of gaps already seen."""

    def __init__(self, path, max_age_days, clock=time.time):
        # Waits for a lock instead of failing at once; the run lock makes this rare.
        self._db = sqlite3.connect(path, timeout=BUSY_TIMEOUT)
        self._max_age, self._clock = max_age_days * 86400, clock
        try:
            # Damage past the first page would otherwise show only mid-run, and abort every run there.
            damage = self._db.execute("PRAGMA quick_check(1)").fetchone()[0]
            if damage != "ok":
                raise sqlite3.DatabaseError(damage)
            self._db.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, at REAL, value TEXT)")
            self._db.execute("CREATE TABLE IF NOT EXISTS gaps (book_id INTEGER PRIMARY KEY)")
            self._db.execute("CREATE TABLE IF NOT EXISTS runs (at REAL)")
            # The sources the last complete run read ("abs", "calibre:/calibre").
            self._db.execute("CREATE TABLE IF NOT EXISTS sources (name TEXT PRIMARY KEY)")
            # Series whose lookup failed in a run without NEW markers: their gaps are not recorded
            # yet, and are no news when the lookup works.
            self._db.execute("CREATE TABLE IF NOT EXISTS unchecked (series TEXT PRIMARY KEY)")
            # Notifications of complete runs not yet delivered to every target (see Outbox).
            self._db.execute("CREATE TABLE IF NOT EXISTS outbox "
                             "(id INTEGER PRIMARY KEY, message TEXT, targets TEXT, attempts INTEGER, at REAL)")
            if "at" not in {row[1] for row in self._db.execute("PRAGMA table_info(outbox)")}:  # before 0.6.0
                self._db.execute("ALTER TABLE outbox ADD COLUMN at REAL")
            if self._db.execute("PRAGMA user_version").fetchone()[0] != CACHE_VERSION:
                with self._db:
                    self._db.execute("DELETE FROM cache")
                self._db.execute(f"PRAGMA user_version = {CACHE_VERSION}")
            self.first_run = self._db.execute("SELECT 1 FROM runs").fetchone() is None
        except sqlite3.Error:
            self._db.close()
            raise
        self._new, self._failed, self._checked = [], set(), set()
        self._used = set()  # cache keys of this run's series

    @classmethod
    def open(cls, path, max_age_days, warn=print):
        """Open `path`, moving a corrupt database aside so the run can go on.

        The cache and the seen-gaps list rebuild; queued notifications in it are lost.
        """
        try:
            return cls(path, max_age_days)
        except sqlite3.DatabaseError as err:
            # OperationalError covers locked, read-only and unopenable files: not corruption.
            if isinstance(err, sqlite3.OperationalError) or not Path(path).exists():
                raise
            aside = Path(f"{path}.corrupt-{int(time.time())}")
            Path(path).replace(aside)
            warn(f"warning: {path} is unreadable ({err}); moved to {aside.name}, starting fresh")
            return cls(path, max_age_days)

    @staticmethod
    def last_run(path, now=None):
        """When the last complete run finished (epoch seconds), or None.

        Runs recorded in the future (the clock was ahead then) are ignored, or
        every restart would run at once until real time caught up.
        Read-only and best effort: any problem just means "unknown".
        """
        if not Path(path).exists():
            return None
        now = time.time() if now is None else now
        try:
            db = _read_only(path)
            try:
                return db.execute("SELECT MAX(at) FROM runs WHERE at <= ?", (now,)).fetchone()[0]
            finally:
                db.close()
        except sqlite3.Error:
            return None

    @staticmethod
    def last_sources(path):
        """Sources of the last complete run, or None if there was none.

        Databases from before sources were recorded only ever read Audiobookshelf.
        """
        if not Path(path).exists():
            return None
        try:
            db = _read_only(path)
            try:
                if db.execute("SELECT 1 FROM runs").fetchone() is None:
                    return None
                try:
                    names = {row[0] for row in db.execute("SELECT name FROM sources")}
                except sqlite3.OperationalError:  # no such table: written before 0.4.1
                    names = set()
                return names or {"abs"}
            finally:
                db.close()
        except sqlite3.Error:
            return None

    def _fresh(self, key, at):
        # A timestamp in the future means the clock went back: do not trust it.
        # The spread depends on the time too, so series that once expired together drift apart.
        spread = zlib.crc32(f"{key}|{at}".encode()) / 2 ** 32
        return 0 <= self._clock() - at < self._max_age * (EARLIEST_EXPIRY + (1 - EARLIEST_EXPIRY) * spread)

    def cached(self, key, produce, decode=lambda value: value):
        """Return decode(fresh cached value for `key`), else produce, store and decode it."""
        self._used.add(key)
        row = self._db.execute("SELECT at, value FROM cache WHERE key = ?", (key,)).fetchone()
        if row and self._fresh(key, row[0]):
            try:
                return decode(json.loads(row[1]))
            except DECODE_ERRORS:
                pass  # Unreadable entry: fetch it again.
        text = json.dumps(produce())
        with self._db:
            self._db.execute("REPLACE INTO cache VALUES (?, ?, ?)", (key, self._clock(), text))
        return decode(json.loads(text))

    def last_good(self, key, decode=lambda value: value):
        """(decoded value, when it was stored) of an expired entry, or None: for when `produce` failed."""
        row = self._db.execute("SELECT at, value FROM cache WHERE key = ?", (key,)).fetchone()
        try:
            return (decode(json.loads(row[1])), row[0]) if row else None
        except DECODE_ERRORS:
            return None

    def _unchecked(self, series):
        return self._db.execute("SELECT 1 FROM unchecked WHERE series = ?", (series,)).fetchone() is not None

    def lookup_failed(self, series):
        """Remember a series key whose gaps this run could not find, if they were never recorded."""
        if self.first_run or self._unchecked(series):
            self._failed.add(series)

    def lookup_worked(self, series):
        """True if its gaps count as already known: the runs so far never got to check this series."""
        known = self._unchecked(series)
        if known:
            self._checked.add(series)
        return known

    def mark_gap(self, book_id):
        """Record a gap; True if it was not seen on an earlier run."""
        seen = self._db.execute("SELECT 1 FROM gaps WHERE book_id = ?", (book_id,)).fetchone()
        # Held back until finish(), so an aborted run does not swallow NEW markers.
        self._new.append((book_id,))
        return seen is None and not self.first_run

    def mark_author_books(self, book_ids):
        """Record books by followed authors; the IDs among them that were not seen on an earlier run.

        Kept apart from the gaps of series by a minus sign: a book can be old news here and still be
        NEW as a gap, once you have its series. The row 0 says that authors have been checked before;
        until then every book would be NEW.
        """
        def seen(row):
            return self._db.execute("SELECT 1 FROM gaps WHERE book_id = ?", (row,)).fetchone() is not None
        started = seen(0) and not self.first_run
        new = {book_id for book_id in book_ids if started and not seen(-book_id)}
        self._new += [(0,), *((-book_id,) for book_id in book_ids)]
        return new

    def close(self):
        """Close the database, discarding anything uncommitted."""
        self._db.close()

    def finish(self, sources=(), message=None, targets=()):
        """Commit the run, with the sources it read, and close the database.

        `message` (a JSON-able dict) is queued for `targets` in the same
        transaction: the gaps it reports are recorded as seen only together
        with a notification that will survive a stop before delivery. Expired
        lookups are removed (a series whose books changed leaves its old one
        behind), except those of this run's series: they are the fallback when
        the next lookup fails (last_good).
        """
        now = self._clock()
        with self._db:
            self._db.executemany("INSERT OR IGNORE INTO gaps VALUES (?)", self._new)
            self._db.executemany("DELETE FROM unchecked WHERE series = ?", [(s,) for s in self._checked])
            self._db.executemany("INSERT OR IGNORE INTO unchecked VALUES (?)", [(s,) for s in self._failed])
            self._db.execute("INSERT INTO runs VALUES (?)", (now,))
            expired = {row[0] for row in self._db.execute(
                "SELECT key FROM cache WHERE at <= ? OR at > ?", (now - self._max_age, now))}
            self._db.executemany("DELETE FROM cache WHERE key = ?", [(key,) for key in expired - self._used])
            if sources:
                self._db.execute("DELETE FROM sources")
                self._db.executemany("INSERT INTO sources VALUES (?)", [(s,) for s in sorted(sources)])
            if message is not None and targets:
                self._db.execute("INSERT INTO outbox (message, targets, attempts, at) VALUES (?, ?, 0, ?)",
                                 (json.dumps(message), json.dumps(sorted(targets)), now))
        self._db.close()


class Outbox:
    """Queued notifications in cache.db; use as a context manager, after Store has created the table."""

    def __init__(self, path):
        self._db = sqlite3.connect(path, timeout=BUSY_TIMEOUT)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._db.close()

    def pending(self):
        """[(row id, message dict or None if unreadable, target names, attempts so far, queued at)], oldest first."""
        out = []
        for row_id, message, targets, attempts, at in self._db.execute(
                "SELECT id, message, targets, attempts, at FROM outbox ORDER BY id"):
            try:
                message, targets = json.loads(message), set(json.loads(targets))
            except DECODE_ERRORS:
                message, targets = None, set()
            out.append((row_id, message, targets, attempts or 0, at or 0))
        return out

    def update(self, row_id, remaining, attempts):
        """Keep the row for the targets still `remaining`, or delete it when none are."""
        with self._db:
            if remaining:
                self._db.execute("UPDATE outbox SET targets = ?, attempts = ? WHERE id = ?",
                                 (json.dumps(sorted(remaining)), attempts, row_id))
            else:
                self._db.execute("DELETE FROM outbox WHERE id = ?", (row_id,))
