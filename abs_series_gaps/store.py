"""SQLite cache of Hardcover lookups and of previously reported gaps."""

import json
import sqlite3
import time
from pathlib import Path

# Bump when the shape of cached lookups changes; older entries are then dropped.
CACHE_VERSION = 5
# Cached values that fail to decode are treated as missing and fetched again.
DECODE_ERRORS = (ValueError, KeyError, TypeError)


class Store:
    """Key/value cache with expiry, plus the set of gaps already seen."""

    def __init__(self, path, max_age_days, clock=time.time):
        # Waits for a lock instead of failing at once; the run lock makes this rare.
        self._db = sqlite3.connect(path, timeout=30)
        self._max_age, self._clock = max_age_days * 86400, clock
        try:
            self._db.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, at REAL, value TEXT)")
            self._db.execute("CREATE TABLE IF NOT EXISTS gaps (book_id INTEGER PRIMARY KEY)")
            self._db.execute("CREATE TABLE IF NOT EXISTS runs (at REAL)")
            # The sources the last complete run read ("abs", "calibre:/calibre").
            self._db.execute("CREATE TABLE IF NOT EXISTS sources (name TEXT PRIMARY KEY)")
            if self._db.execute("PRAGMA user_version").fetchone()[0] != CACHE_VERSION:
                with self._db:
                    self._db.execute("DELETE FROM cache")
                self._db.execute(f"PRAGMA user_version = {CACHE_VERSION}")
            self.first_run = self._db.execute("SELECT 1 FROM runs").fetchone() is None
        except sqlite3.Error:
            self._db.close()
            raise
        self._new = []

    @classmethod
    def open(cls, path, max_age_days, warn=print):
        """Open `path`, moving a corrupt database aside so the run can go on.

        Only the cache and the seen-gaps list are lost, and both rebuild.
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
    def last_run(path):
        """When the last complete run finished (epoch seconds), or None.

        Read-only and best effort: any problem just means "unknown".
        """
        if not Path(path).exists():
            return None
        try:
            db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
            try:
                return db.execute("SELECT MAX(at) FROM runs").fetchone()[0]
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
            db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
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

    def _fresh(self, at):
        # A timestamp in the future means the clock went back: do not trust it.
        return 0 <= self._clock() - at < self._max_age

    def cached(self, key, produce, decode=lambda value: value):
        """Return decode(fresh cached value for `key`), else produce, store and decode it."""
        row = self._db.execute("SELECT at, value FROM cache WHERE key = ?", (key,)).fetchone()
        if row and self._fresh(row[0]):
            try:
                return decode(json.loads(row[1]))
            except DECODE_ERRORS:
                pass  # Unreadable entry: fetch it again.
        text = json.dumps(produce())
        with self._db:
            self._db.execute("REPLACE INTO cache VALUES (?, ?, ?)", (key, self._clock(), text))
        return decode(json.loads(text))

    def mark_gap(self, book_id):
        """Record a gap; True if it was not seen on an earlier run."""
        seen = self._db.execute("SELECT 1 FROM gaps WHERE book_id = ?", (book_id,)).fetchone()
        # Held back until finish(), so an aborted run does not swallow NEW markers.
        self._new.append((book_id,))
        return seen is None and not self.first_run

    def close(self):
        """Close the database, discarding anything uncommitted."""
        self._db.close()

    def finish(self, sources=()):
        """Commit the run, with the sources it read, and close the database."""
        with self._db:
            self._db.executemany("INSERT OR IGNORE INTO gaps VALUES (?)", self._new)
            self._db.execute("INSERT INTO runs VALUES (?)", (self._clock(),))
            if sources:
                self._db.execute("DELETE FROM sources")
                self._db.executemany("INSERT INTO sources VALUES (?)", [(s,) for s in sorted(sources)])
        self._db.close()
