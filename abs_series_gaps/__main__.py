"""Command-line entry point: run once, or repeat every RUN_INTERVAL_HOURS.

Options (for one-off runs next to the service, e.g. via `podman exec`):
  --once   run a single pass now, whatever RUN_INTERVAL_HOURS says
  --fresh  delete cache.db first (Hardcover lookups and NEW history), then run once
"""

import datetime
import fcntl
import os
import signal
import sqlite3
import sys
import time
import traceback
import zoneinfo
from pathlib import Path

from . import abs_source, config as config_module
from .hardcover import Hardcover
from .http import ApiError
from .run import run
from .store import Store


def stamp(hours=0, at=None):
    """Local date, time and zone (per TZ) of epoch `at` (default now) plus `hours`."""
    moment = datetime.datetime.fromtimestamp(time.time() if at is None else at, datetime.UTC)
    # Convert after adding, so the result is right across daylight saving changes.
    return (moment + datetime.timedelta(hours=hours)).astimezone().strftime("%Y-%m-%d %H:%M %Z")


def valid_timezone(name):
    """An unknown TZ silently means UTC, so it has to be checked explicitly."""
    if not name:
        return True
    try:
        zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return True


def _lock(directory):
    """Hold an exclusive lock on CONFIG_DIR/.lock, or return None if another run has it.

    A one-shot `run --rm` next to the service would otherwise double the
    Hardcover request rate and both runs would hit 429.
    """
    handle = open(directory / ".lock", "a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def _write_report(path, lines):
    """Write the report next to `path`, then swap it in; durable across power loss."""
    partial = path.with_name(path.name + ".partial")
    with partial.open("w", encoding="utf-8") as report:
        report.writelines(line + "\n" for line in lines)
        report.flush()
        os.fsync(report.fileno())
    os.replace(partial, path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


USAGE = "usage: python -m abs_series_gaps [--once] [--fresh]"
DB_FILES = ("cache.db", "cache.db-journal", "cache.db-wal", "cache.db-shm")


def _delete_database(directory):
    """Remove cache.db and its journal files; called only while holding the run lock."""
    for name in DB_FILES:
        (directory / name).unlink(missing_ok=True)
    print(f"{stamp()} fresh run: deleted {directory / 'cache.db'}", flush=True)


def run_once(fresh=False):
    """One full pass. Exit codes: 0 ok, 1 run incomplete or skipped, 2 configuration error.

    `fresh` deletes the database first, under the lock so a running service is not hit.
    """
    try:
        config = config_module.load()
        config.directory.mkdir(parents=True, exist_ok=True)
        lock = _lock(config.directory)
    except (ValueError, OSError) as err:
        print(f"{stamp()} configuration error: {err}", file=sys.stderr)
        return 2
    if lock is None:
        print(f"{stamp()} another run is using {config.directory}; skipped", file=sys.stderr)
        return 1
    try:
        if fresh:
            try:
                _delete_database(config.directory)
            except OSError as err:
                print(f"{stamp()} configuration error: cannot delete cache.db: {err}", file=sys.stderr)
                return 2
        return _locked_run(config)
    finally:
        lock.close()


def _locked_run(config):
    try:
        store = Store.open(config.directory / "cache.db", config.cache_days,
                           lambda message: print(message, file=sys.stderr))
    except (sqlite3.Error, OSError) as err:
        print(f"{stamp()} configuration error: cannot open cache.db: {err}", file=sys.stderr)
        return 2
    if (config.directory / "config.toml").exists():
        print("warning: config.toml is no longer read; use environment variables", file=sys.stderr)

    lines = []

    def emit(line):
        print(line, flush=True)
        lines.append(line)

    try:
        emit(f"Run started {stamp()}")
        series = abs_source.fetch_series(config.abs_url, config.abs_token, config.libraries)
        failed = run(
            series, config, Hardcover(config.hardcover_token), store,
            datetime.date.today().isoformat(), emit,
        )
        emit(f"Run finished {stamp()}")
        # Replace the old report only after a run that reached the end. Report
        # first, then commit: if the commit fails, NEW shows again next run
        # rather than being lost.
        _write_report(config.directory / "report.txt", lines)
        store.finish()
    except (ApiError, ValueError, OSError, sqlite3.Error) as err:
        print(f"{stamp()} run aborted: {err}", file=sys.stderr)
        return 1
    except Exception:  # noqa: BLE001 - keep loop mode alive; the traceback is logged
        print(f"{stamp()} run aborted by an unexpected error:", file=sys.stderr)
        traceback.print_exc()
        return 1
    finally:
        store.close()
    return 1 if failed else 0


def _first_wait(env, hours, clock):
    """(seconds left of the interval since the last complete run, its time).

    Lets a container restart pick up the schedule instead of running again.
    """
    last = Store.last_run(Path(env.get("CONFIG_DIR", "/config")) / "cache.db")
    if last is None:
        return 0, None
    left = last + hours * 3600 - clock()
    # A last run in the future means the clock went back: run now.
    return (left, last) if 0 < left <= hours * 3600 else (0, None)


def main(env=os.environ, sleep=time.sleep, clock=time.time, argv=()):
    """Run once, or loop when an interval is set.

    In loop mode an incomplete run is retried at the next interval; a
    configuration error still exits so that it gets noticed. After a restart
    the loop waits out the rest of the interval since the last complete run,
    unless RUN_ON_START is true.
    """
    options = set(argv)
    if options - {"--once", "--fresh"}:
        print(USAGE, file=sys.stderr)
        return 2
    zone = env.get("TZ", "").strip()
    if not valid_timezone(zone):
        print(f"configuration error: unknown TZ '{zone}'", file=sys.stderr)
        return 2
    try:
        hours = config_module.interval_hours(env)
        immediate = config_module.run_on_start(env)
    except ValueError as err:
        print(f"configuration error: {err}", file=sys.stderr)
        return 2
    if options:
        # Flags never persist: a one-off run, then exit, even in a looping container's env.
        return run_once(fresh="--fresh" in options)
    if hours and immediate:
        print("RUN_ON_START is on: running now instead of waiting for the schedule", flush=True)
    elif hours:
        wait, last = _first_wait(env, hours, clock)
        if wait:
            print(f"Last run finished {stamp(at=last)}; next run {stamp(hours, at=last)}",
                  flush=True)
            sleep(wait)
    while True:
        status = run_once()
        if not hours or status == 2:
            return status
        print(f"Next run {stamp(hours)} (every {hours} hours)", flush=True)
        sleep(hours * 3600)


if __name__ == "__main__":
    # Never crash on a character the log's encoding cannot show.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")
    # As PID 1 in a container, SIGTERM is ignored unless handled.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    sys.exit(main(argv=sys.argv[1:]))
