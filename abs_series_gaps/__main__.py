"""Command-line entry point: run once, or repeat every RUN_INTERVAL_HOURS.

Options (for one-off runs next to the service, e.g. via `podman exec`):
  --once    run a single pass now, whatever RUN_INTERVAL_HOURS says
  --fresh   delete cache.db first (Hardcover lookups and NEW history), then run once
  --review  run once, then go through each [CHECK] and save pins or ignores (needs -it)
  --check   only test ABS_URL and both API keys, then exit (0 ok, 1 unreachable, 2 key rejected)
  --health  container health check: 0 if the loop showed a sign of life in the last 2 hours
  --notify-test  send a test message to every notification target (0 all delivered, 1 any failed,
                 2 none configured)
"""

import datetime
import fcntl
import json
import os
import platform
import signal
import sqlite3
import sys
import time
import traceback
import zoneinfo

from . import __version__, abs_source, calibre_source, failures, health, notify, preflight, web
from . import config as config_module, redact as redact_module, review as review_module
from .hardcover import Hardcover
from . import http as http_module
from .authors import Followed
from .http import ApiError
from .models import merge
from .run import Outcome, run
from .store import Outbox, Store, is_busy


def stamp(hours=0, at=None):
    """Local date, time and zone (per TZ) of epoch `at` (default now) plus `hours`."""
    moment = datetime.datetime.fromtimestamp(time.time() if at is None else at, datetime.UTC)
    # Convert after adding, so the result is right across daylight saving changes.
    return (moment + datetime.timedelta(hours=hours)).astimezone().strftime("%Y-%m-%d %H:%M %Z")


# platform.machine() -> the Docker platform name the image was published for.
ARCHES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64", "armv7l": "arm/v7"}


def arch(machine=None):
    """amd64, arm64, ... for the "Arch:" log field; the raw name if unknown."""
    machine = platform.machine() if machine is None else machine
    return ARCHES.get(machine.lower(), machine or "unknown")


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
    """Write the report lines to `path`, credentials masked."""
    _replace_file(path, "".join(redact_module.redact(line) + "\n" for line in lines))


def _masked(value):
    """`value` with credentials masked in every string; masking the finished JSON could break its quoting."""
    if isinstance(value, str):
        return redact_module.redact(value)
    if isinstance(value, dict):
        return {key: _masked(item) for key, item in value.items()}
    return [_masked(item) for item in value] if isinstance(value, list) else value


def _write_json(path, outcome):
    """report.json: the findings of the last complete run, for dashboards and scripts."""
    report = {
        # Raised only when a field changes meaning or goes away.
        "schema": 1, "version": __version__,
        "finished": datetime.datetime.now(datetime.UTC).astimezone().isoformat(timespec="seconds"),
        "summary": outcome.counts, "books": outcome.books,
    }
    _replace_file(path, json.dumps(_masked(report), ensure_ascii=False, indent=2) + "\n")


def _replace_file(path, text):
    """Write `text` next to `path`, then swap it in; durable across power loss."""
    partial = path.with_name(path.name + ".partial")
    # backslashreplace: a character that has no UTF-8 form (half of an emoji, a byte of a
    # non-UTF-8 path) must not cost the report. The escape is valid in JSON too.
    with partial.open("w", encoding="utf-8", errors="backslashreplace") as report:
        report.write(text)
        report.flush()
        os.fsync(report.fileno())
    os.replace(partial, path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


USAGE = "usage: python -m abs_series_gaps [--once] [--fresh] [--review] [--check] [--health] [--notify-test]"
DB_FILES = ("cache.db", "cache.db-journal", "cache.db-wal", "cache.db-shm")


def _delete_database(directory):
    """Remove cache.db and its journal files; called only while holding the run lock."""
    for name in DB_FILES:
        (directory / name).unlink(missing_ok=True)
    print(f"{stamp()} fresh run: deleted {directory / 'cache.db'}", flush=True)


def run_once(fresh=False, interactive=False):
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
    checks = [] if interactive else None
    try:
        if fresh:
            try:
                _delete_database(config.directory)
            except OSError as err:
                print(f"{stamp()} configuration error: cannot delete cache.db: {err}", file=sys.stderr)
                return 2
        status, complete = _locked_run(config, checks)
    finally:
        lock.close()
    if interactive and complete:
        # Outside the lock: a prompt left open must not make the service skip its scheduled run.
        _review(checks, config.directory, Hardcover(config.hardcover_token))
    return status


def _calibre_source(path):
    """Name of a Calibre library in the sources table; printable and storable for any path."""
    return f"calibre:{path}".encode(errors="backslashreplace").decode()


def active_sources(config):
    """Source names this run reads: "abs" and "calibre:<path>" for each library that is there."""
    names = {"abs"} if config.uses_abs else set()
    names |= {_calibre_source(path) for path in config.calibre_libraries or []
              if calibre_source.database(path).is_file()}
    return names


def _followed_authors(config, sources):
    """The authors for NEW_BY_AUTHORS, or None if that is off."""
    if not config.new_by_authors:
        return None
    try:
        titles = abs_source.fetch_titles(config.abs_url, config.abs_token, config.libraries) if config.uses_abs else []
    except ApiError as err:
        # An extra: the series are checked all the same.
        _warn(f"no new books by authors this time, reading the library failed: {err}")
        return None
    for path in config.calibre_libraries or []:
        if _calibre_source(path) in sources:
            titles += calibre_source.fetch_titles(path)
    return Followed(titles, config.new_by_authors, config.ignore_authors)


def _describe(names):
    return ", ".join("Audiobookshelf" if n == "abs" else f"Calibre {n.split(':', 1)[1]}" for n in sorted(names))


def _notify_failure(config, text):
    """Tell the notification targets a run failed, when NOTIFY_ERRORS allows; once a day per failure."""
    settings = config.notify
    if not (settings and settings.targets and settings.errors):
        return
    if failures.already_sent(config.directory, text):
        print("Failure notification not repeated: the same one was sent in the last day", file=sys.stderr, flush=True)
    elif notify.deliver(settings, notify.failure(f"{stamp()} {text}")):
        failures.record(config.directory, text)


# A queued notification is dropped with a warning once it has been tried in this many
# runs and is this old. Runs alone don't count: a restart loop makes many in minutes.
OUTBOX_ATTEMPTS = 3
OUTBOX_KEEP = 3 * 86400


def _warn(message):
    print(f"warning: {message}", file=sys.stderr, flush=True)


def _run_message(config, outcome):
    """(message dict, target names) to queue with the run, or (None, ()) when there is nothing to send."""
    settings = config.notify
    if not (settings and settings.targets):
        return None, ()
    message = notify.for_run(settings, outcome.books, outcome.summary, outcome.counts)
    if message is None:
        return None, ()
    return notify.to_dict(message), {target.name for target in settings.targets}


def _deliver_outbox(config, untried_only=False):
    """Send queued notifications: this run's, and any that a stopped or failed run left.

    A target that fails keeps the message for the next run (see OUTBOX_ATTEMPTS).
    `untried_only`: just this run's message, so a run tries each message once.
    Never raises: delivery problems are warnings.
    """
    settings = config.notify
    configured = {target.name for target in settings.targets} if settings else set()
    try:
        with Outbox(config.directory / "cache.db") as outbox:
            for row_id, data, names, attempts, queued in outbox.pending():
                if untried_only and attempts:
                    continue
                try:
                    message = notify.from_dict(data) if data is not None else None
                except (KeyError, TypeError, AttributeError):
                    message = None
                if message is None:
                    _warn("dropped an unreadable queued notification")
                    outbox.update(row_id, set(), attempts)
                    continue
                if names - configured:
                    _warn(f"dropped queued '{message.event}' notification for {', '.join(sorted(names - configured))}: "
                          "no longer configured")
                names &= configured
                remaining = names - notify.deliver(settings, message, names) if names else set()
                attempts += 1
                recent = 0 <= time.time() - queued < OUTBOX_KEEP
                if remaining and attempts >= OUTBOX_ATTEMPTS and not recent:
                    _warn(f"gave up on the '{message.event}' notification for {', '.join(sorted(remaining))} "
                          f"after {attempts} runs")
                    remaining = set()
                elif remaining:
                    _warn(f"'{message.event}' notification for {', '.join(sorted(remaining))} "
                          "kept; retried at the next run")
                outbox.update(row_id, remaining, attempts)
    except sqlite3.Error as err:
        _warn(f"could not read queued notifications: {err}; retried at the next run")


def _locked_run(config, checks=None):
    """The run itself, under the lock: (exit status, True if the run completed).

    `checks` (a list) collects [CHECK] blocks for --review.
    """
    try:
        store = Store.open(config.directory / "cache.db", config.cache_days,
                           lambda message: print(message, file=sys.stderr))
    except (sqlite3.Error, OSError) as err:
        if isinstance(err, sqlite3.Error) and is_busy(err):
            # Another program (sqlite3 shell, backup) holds it: transient, the service keeps going.
            print(f"{stamp()} run skipped: cache.db is locked by another program ({err})", file=sys.stderr)
            _notify_failure(config, f"run skipped: cache.db is locked by another program ({err})")
            return 1, False
        print(f"{stamp()} configuration error: cannot open cache.db: {err}", file=sys.stderr)
        _notify_failure(config, f"configuration error: cannot open cache.db: {err}")
        return 2, False
    if (config.directory / "config.toml").exists():
        print("warning: config.toml is no longer read; use environment variables", file=sys.stderr)

    lines, outcome = [], Outcome()

    def emit(line):
        print(line, flush=True)
        lines.append(line)

    try:
        # Left by a run stopped or failed before delivery; sent before anything new.
        _deliver_outbox(config)
        emit(f"Run started {stamp()} (abs-series-gaps {__version__}, Arch: {arch()})")
        client = Hardcover(config.hardcover_token)
        try:
            for line in preflight.check(config, client):
                emit(line)
        except preflight.KeyProblem as err:
            print(f"{stamp()} configuration error: {err}", file=sys.stderr)
            _notify_failure(config, f"configuration error: {err}")
            return 2, False
        sources = active_sources(config)
        before = Store.last_sources(config.directory / "cache.db")
        configured = {_calibre_source(path) for path in config.calibre_libraries or []}
        if lost := (before or set()) & configured - sources:
            # An unmounted folder, usually: every book only it has would be reported as missing and NEW.
            raise ApiError(f"{_describe(lost)} was read by the last run but has no metadata.db now (not mounted?); "
                           "the previous report is kept. If it is gone for good, remove it from CALIBRE_LIBRARY")
        added = sources - before if before is not None else set()
        if added:
            # A whole library appearing would mark every one of its gaps NEW.
            store.first_run = True
            emit(f"First run with {_describe(added)}: no NEW markers this run")
        from_abs = (abs_source.fetch_series(config.abs_url, config.abs_token, config.libraries)
                    if config.uses_abs else [])
        if config.uses_abs:
            # Known only now: the key check above doesn't read the library.
            books = sum(len(s.books) for s in from_abs)
            emit(f"Audiobookshelf: {books} book{'s' * (books != 1)} in {len(from_abs)} series")
        series = merge(from_abs, calibre_source.fetch_series(
            [path for path in config.calibre_libraries or [] if _calibre_source(path) in sources]))
        if config.uses_abs and config.calibre_libraries:
            emit(f"Both sources merged: {len(series)} series to check")
        if not series:
            # Usually access, not an empty library: a "complete" run would replace a good report.
            hint = " (can the ABS_API_KEY user see the book libraries?)" if config.uses_abs else ""
            raise ApiError(f"no series found in {_describe(sources) or 'any source'}{hint}; "
                           "the previous report is kept")
        followed = _followed_authors(config, sources)
        if followed:
            emit(f"Following {len(followed.names)} authors with at least {config.new_by_authors} "
                 f"title{'s' * (config.new_by_authors != 1)} in your library")
        failed = run(
            series, config, client, store,
            datetime.date.today().isoformat(), emit, checks,
            # Progress lines go to the log only, not into report.txt.
            progress=lambda line: print(line, flush=True),
            beat=lambda: health.touch(config.directory),
            outcome=outcome, followed=followed,
        )
        emit(f"Run finished {stamp()}")
        # Replace the old report only after a run that reached the end. Report
        # first, then commit: if the commit fails, NEW shows again next run
        # rather than being lost.
        _write_report(config.directory / "report.txt", lines)
        _write_json(config.directory / "report.json", outcome)
        # The notification is queued in the same commit that records NEW, so a stop
        # before delivery cannot lose it; only a complete run reports books.
        store.finish(sources, *_run_message(config, outcome))
    except (ApiError, ValueError, OSError, sqlite3.Error) as err:
        print(f"{stamp()} run aborted: {err}", file=sys.stderr)
        _notify_failure(config, f"run aborted: {err}")
        return 1, False
    except Exception as err:  # noqa: BLE001 - keep loop mode alive; the traceback is logged
        print(f"{stamp()} run aborted by an unexpected error:", file=sys.stderr)
        traceback.print_exc()
        _notify_failure(config, f"run aborted by an unexpected error: {type(err).__name__}: {err}")
        return 1, False
    finally:
        store.close()
    failures.clear(config.directory)
    _deliver_outbox(config, untried_only=True)
    return (1 if failed else 0), True


def _review(checks, directory, client):
    """Interactive pass over [CHECK] results; Q, Ctrl+D or Ctrl+C ends it early."""
    if not checks:
        print("\nNothing to review.", flush=True)
        return
    print(f"\nReview: {len(checks)} series need a decision. Enter skips.", flush=True)
    try:
        pinned, ignored = review_module.review(checks, directory, client)
    except (EOFError, KeyboardInterrupt):
        # Ctrl+D / Ctrl+C: what was saved so far stays saved.
        print("\nReview stopped.", flush=True)
        return
    except (OSError, ValueError) as err:
        # A list file that can't be read or written: the run itself already completed.
        print(f"\nReview stopped: {err}. Earlier decisions are saved.", file=sys.stderr, flush=True)
        return
    if pinned is not None:
        print(f"\nSaved {pinned} pins and {ignored} ignored series; they apply from the next run "
              "(run --once to see them now).", flush=True)


def check_keys(notify_rejected=False):
    """--check: test the connection and both keys without a run or the run lock.

    `notify_rejected`: the service's startup check; a rejected key ends the
    service, so the notification targets hear about it.
    """
    try:
        config = config_module.load()
    except (ValueError, OSError) as err:
        print(f"{stamp()} configuration error: {err}", file=sys.stderr)
        return 2
    try:
        for line in preflight.check(config, Hardcover(config.hardcover_token)):
            print(line, flush=True)
    except preflight.KeyProblem as err:
        print(f"configuration error: {err}", file=sys.stderr)
        if notify_rejected:
            _notify_failure(config, f"configuration error: {err}")
        return 2
    except Exception as err:  # noqa: BLE001
        # Unreachable, or a source answered with something unexpected: not a key problem,
        # so loop mode keeps its schedule instead of exiting.
        kind = "" if isinstance(err, ApiError) else f"{type(err).__name__}: "
        print(f"check failed: {kind}{err}", file=sys.stderr)
        return 1
    return 0


def notify_test():
    """--notify-test: one test message to every configured target."""
    try:
        config = config_module.load()
    except (ValueError, OSError) as err:
        print(f"{stamp()} configuration error: {err}", file=sys.stderr)
        return 2
    targets = config.notify.targets
    if not targets:
        print("no notification target set (NTFY_URL, APPRISE_URL or WEBHOOK_URL)", file=sys.stderr)
        return 2
    failed = notify.send(config.notify, notify.test(), lambda line: print(line, flush=True))
    return 1 if failed else 0


def _first_wait(env, hours, clock):
    """(seconds left of the interval since the last complete run, its time).

    Lets a container restart pick up the schedule instead of running again.
    """
    last = Store.last_run(config_module.directory(env) / "cache.db", clock())
    if last is None:
        return 0, None
    left = last + hours * 3600 - clock()
    # A last run in the future means the clock went back: run now.
    return (left, last) if 0 < left <= hours * 3600 else (0, None)


HEARTBEAT = 3600
# Waits before trying an incomplete run again; after these, back to the normal interval.
RETRY = (15 * 60, 3600, 4 * 3600)


def _completed_since(directory, started, clock):
    """True if a run, this process's or a one-off next to it, was completed after `started`.

    Exit status 1 alone doesn't say: a complete run with some failed lookups has
    it too, and repeating that one would drop its NEW markers from the report.
    """
    last = Store.last_run(directory / "cache.db", clock())
    return last is not None and last >= started


def _wait(seconds, sleep, clock, beat=lambda: None):
    """Sleep `seconds`, logging the time left every hour so the log shows the loop is alive.

    The odd part of an hour is slept first, so each line shows whole hours left.
    `beat` runs before each sleep (the health file). Time the host spends
    suspended counts as waited, although sleep() does not notice it.
    """
    target = clock() + seconds
    first = seconds % HEARTBEAT or HEARTBEAT
    left = seconds
    while left > 0:
        chunk = min(first, left)
        first = HEARTBEAT
        beat()
        sleep(chunk)
        left = min(left - chunk, target - clock())
        if left > 0:
            hours = round(left / 3600)
            print(f"Waiting: next run in {hours} hour{'s' * (hours != 1)}, at {stamp(at=target)}",
                  flush=True)


def _added_sources(env, directory):
    """Sources configured now that the last complete run did not read (empty if unknown)."""
    before = Store.last_sources(directory / "cache.db")
    if before is None:
        return set()
    try:
        config = config_module.load(env)
    except (ValueError, OSError):
        return set()
    return active_sources(config) - before


def main(env=os.environ, sleep=time.sleep, clock=time.time, argv=()):
    """Run once, or loop when an interval is set.

    In loop mode an incomplete run is retried after each RETRY wait (never
    longer than the interval), then at the next interval; a
    configuration error still exits so that it gets noticed. After a restart
    the loop waits out the rest of the interval since the last complete run,
    unless RUN_ON_START is true.
    """
    options = set(argv)
    directory = config_module.directory(env)
    if options == {"--health"}:
        status, message = health.check(directory)
        print(message, flush=True)
        return status
    if options - {"--once", "--fresh", "--review", "--check", "--notify-test"}:
        print(USAGE, file=sys.stderr)
        return 2
    if "--review" in options and not sys.stdin.isatty():
        print("--review needs a terminal: podman exec -it CONTAINER python -m abs_series_gaps --review",
              file=sys.stderr)
        return 2
    zone = env.get("TZ", "").strip()
    if not valid_timezone(zone):
        print(f"configuration error: unknown TZ '{zone}'", file=sys.stderr)
        return 2
    if zone != env.get("TZ", ""):
        # The C library takes a stray space (an env file keeps it) for part of the name, and uses UTC.
        os.environ["TZ"] = zone
        time.tzset()
    try:
        hours = config_module.interval_hours(env)
        immediate = config_module.run_on_start(env)
        port = config_module.web_port(env)
        http_module.DEBUG = config_module.debug(env)
    except ValueError as err:
        print(f"configuration error: {err}", file=sys.stderr)
        return 2
    if "--check" in options:
        return check_keys()
    if "--notify-test" in options:
        return notify_test()
    if options:
        # Flags never persist: a one-off run, then exit, even in a looping container's env.
        return run_once(fresh="--fresh" in options, interactive="--review" in options)
    if port and hours:
        try:
            web.start(port, directory)
        except OSError as err:
            print(f"configuration error: WEB_PORT: cannot listen on port {port}: {err}", file=sys.stderr)
            return 2
        print(f"Serving /report.json and /report.txt on port {port}, without a login", flush=True)
    elif port:
        print("warning: WEB_PORT needs RUN_INTERVAL_HOURS above 0: nothing is served by a single run", file=sys.stderr)
    if hours and immediate:
        print("RUN_ON_START is on: running now instead of waiting for the schedule", flush=True)
    elif hours:
        wait, last = _first_wait(env, hours, clock)
        if wait:
            # Test the keys now rather than when the wait ends, so a bad key shows at startup.
            if check_keys(notify_rejected=True) == 2:
                return 2
            added = _added_sources(env, directory)
            if added:
                print(f"New source since the last run ({_describe(added)}): running now", flush=True)
                wait = 0
        if wait:
            print(f"Last run finished {stamp(at=last)}; next run {stamp(hours, at=last)}",
                  flush=True)
            _wait(wait, sleep, clock, lambda: health.touch(directory))
    retries = 0
    while True:
        health.touch(directory)
        started = clock()
        status = run_once()
        if not hours or status == 2:
            return status
        if status and retries < len(RETRY) and not _completed_since(directory, started, clock):
            wait = min(RETRY[retries], hours * 3600)
            retries += 1
            print(f"Run incomplete: retry {retries} of {len(RETRY)} at {stamp(wait / 3600)}", flush=True)
            _wait(wait, sleep, clock, lambda: health.touch(directory))
            if not _completed_since(directory, started, clock):
                continue
            # A one-off run completed meanwhile: the interval counts from there.
            wait, last = _first_wait(env, hours, clock)
            retries = 0
            print(f"Another run finished {stamp(at=last)}; next run {stamp(wait / 3600)}", flush=True)
            _wait(wait, sleep, clock, lambda: health.touch(directory))
            continue
        retries = 0
        print(f"Next run {stamp(hours)} (every {hours} hours)", flush=True)
        _wait(hours * 3600, sleep, clock, lambda: health.touch(directory))


if __name__ == "__main__":
    # Never crash on a character the log's encoding cannot show.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")
    # Every line written from here on, tracebacks included, has credentials masked.
    redact_module.install()
    # As PID 1 in a container, SIGTERM is ignored unless handled.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    sys.exit(main(argv=sys.argv[1:]))
