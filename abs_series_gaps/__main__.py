"""Command-line entry point: run once, or repeat every RUN_INTERVAL_HOURS."""

import datetime
import os
import signal
import sys
import time
import zoneinfo

from . import abs_source, config as config_module
from .hardcover import Hardcover
from .http import ApiError
from .run import run
from .store import Store


def stamp(hours=0):
    """Local date, time and zone (per TZ), `hours` from now."""
    moment = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=hours)
    # Convert after adding, so the result is right across daylight saving changes.
    return moment.astimezone().strftime("%Y-%m-%d %H:%M %Z")


def valid_timezone(name):
    """An unknown TZ silently means UTC, so it has to be checked explicitly."""
    if not name:
        return True
    try:
        zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return True


def run_once():
    """One full pass. Exit codes: 0 ok, 1 run incomplete, 2 configuration error."""
    try:
        config = config_module.load()
        config.directory.mkdir(parents=True, exist_ok=True)
        store = Store(config.directory / "cache.db", config.cache_days)
        if (config.directory / "config.toml").exists():
            print("warning: config.toml is no longer read; use environment variables", file=sys.stderr)
    except (ValueError, OSError) as err:
        print(f"{stamp()} configuration error: {err}", file=sys.stderr)
        return 2

    partial = config.directory / "report.txt.partial"
    try:
        with partial.open("w") as report:
            def emit(line):
                print(line, flush=True)
                report.write(line + "\n")

            emit(f"Run started {stamp()}")
            series = abs_source.fetch_series(config.abs_url, config.abs_token, config.libraries)
            failed = run(
                series, config, Hardcover(config.hardcover_token), store,
                datetime.date.today().isoformat(), emit,
            )
            emit(f"Run finished {stamp()}")
        # Replace the old report only after a run that reached the end.
        os.replace(partial, config.directory / "report.txt")
        store.finish()
    except (ApiError, ValueError, OSError) as err:
        print(f"{stamp()} run aborted: {err}", file=sys.stderr)
        return 1
    finally:
        store.close()
    return 1 if failed else 0


def main(env=os.environ, sleep=time.sleep):
    """Run once, or loop when an interval is set.

    In loop mode an incomplete run is retried at the next interval; a
    configuration error still exits so that it gets noticed.
    """
    zone = env.get("TZ", "").strip()
    if not valid_timezone(zone):
        print(f"configuration error: unknown TZ '{zone}'", file=sys.stderr)
        return 2
    raw = env.get("RUN_INTERVAL_HOURS", "").strip()
    if raw and not raw.isdigit():
        print("configuration error: RUN_INTERVAL_HOURS must be a whole number", file=sys.stderr)
        return 2
    hours = int(raw or 0)
    while True:
        status = run_once()
        if not hours or status == 2:
            return status
        print(f"Next run {stamp(hours)} (every {hours} hours)", flush=True)
        sleep(hours * 3600)


if __name__ == "__main__":
    # As PID 1 in a container, SIGTERM is ignored unless handled.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    sys.exit(main())
