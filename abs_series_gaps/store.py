"""SQLite cache of Hardcover lookups and of previously reported gaps."""

import json
import sqlite3
import time


class Store:
    """Key/value cache with expiry, plus the set of gaps already seen."""

    def __init__(self, path, max_age_days, clock=time.time):
        self._db = sqlite3.connect(path)
        self._max_age, self._clock = max_age_days * 86400, clock
        self._db.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, at REAL, value TEXT)")
        self._db.execute("CREATE TABLE IF NOT EXISTS gaps (book_id INTEGER PRIMARY KEY)")
        self._db.execute("CREATE TABLE IF NOT EXISTS runs (at REAL)")
        self.first_run = self._db.execute("SELECT 1 FROM runs").fetchone() is None
        self._new = []

    def cached(self, key, produce):
        """Return the fresh cached value for `key`, else produce and store it."""
        row = self._db.execute("SELECT at, value FROM cache WHERE key = ?", (key,)).fetchone()
        if row and self._clock() - row[0] < self._max_age:
            return json.loads(row[1])
        value = produce()
        with self._db:
            self._db.execute(
                "REPLACE INTO cache VALUES (?, ?, ?)", (key, self._clock(), json.dumps(value))
            )
        return value

    def mark_gap(self, book_id):
        """Record a gap; True if it was not seen on an earlier run."""
        seen = self._db.execute("SELECT 1 FROM gaps WHERE book_id = ?", (book_id,)).fetchone()
        # Held back until finish(), so an aborted run does not swallow [NEW] markers.
        self._new.append((book_id,))
        return seen is None and not self.first_run

    def close(self):
        """Close the database, discarding anything uncommitted."""
        self._db.close()

    def finish(self):
        """Commit the run and close the database."""
        with self._db:
            self._db.executemany("INSERT OR IGNORE INTO gaps VALUES (?)", self._new)
            self._db.execute("INSERT INTO runs VALUES (?)", (self._clock(),))
        self._db.close()
