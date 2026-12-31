"""All settings come from environment variables."""

import os
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from . import notify as notify_module, redact
from .http import check_url, header_safe
from .text import normalize


@dataclass
class Config:
    abs_url: str
    abs_token: str
    hardcover_token: str
    directory: Path
    libraries: list
    ignore_series: set
    ignore_books: set
    pins: dict
    include_fractional: bool
    include_upcoming: bool
    cache_days: int
    calibre_libraries: list = None
    notify: notify_module.Settings = None
    want_formats: frozenset = frozenset()
    # Look for new books by authors you have at least this many titles of; 0: don't.
    new_by_authors: int = 0
    ignore_authors: frozenset = frozenset()
    # What was typed in the lists, to name entries that match nothing:
    # {"pins.txt": {normalized series name: name as typed}, "PINS": ..., ...}
    typed: dict = field(default_factory=dict)

    @property
    def uses_abs(self):
        return bool(self.abs_url)


def _secret(env, name):
    """Read NAME, or the file named by NAME_FILE (a BOM from Windows editors is dropped)."""
    if env.get(f"{name}_FILE"):
        return Path(env[f"{name}_FILE"]).read_text(encoding="utf-8-sig").strip()
    return env.get(name, "").strip()



def _items(env, name):
    """Semicolon-separated list; series and library names may contain commas."""
    return [item.strip() for item in env.get(name, "").split(";") if item.strip()]


# One year; longer intervals overflow date arithmetic and sleep().
MAX_INTERVAL_HOURS = 8760


def _number(value, name, maximum=None):
    """Whole number from ASCII-style decimal digits ("²" passes isdigit but not int)."""
    value = value.strip()
    if not value.isdecimal():
        raise ValueError(f"{name}: '{value}' is not a whole number")
    number = int(value)
    if maximum is not None and number > maximum:
        raise ValueError(f"{name}: {number} is above the maximum of {maximum}")
    return number


def interval_hours(env=os.environ):
    """RUN_INTERVAL_HOURS as an int; 0 (the default) means run once."""
    return _number(env.get("RUN_INTERVAL_HOURS", "").strip() or "0",
                   "RUN_INTERVAL_HOURS", MAX_INTERVAL_HOURS)


def run_on_start(env=os.environ):
    """RUN_ON_START: run as soon as the container starts instead of resuming the schedule."""
    return _flag(env, "RUN_ON_START", False)


def web_port(env=os.environ):
    """WEB_PORT: where report.json and report.txt are served in loop mode; 0 (the default) means nowhere."""
    port = _number(env.get("WEB_PORT", "").strip() or "0", "WEB_PORT", 65535)
    if 0 < port < 1024:
        raise ValueError("WEB_PORT: use 1024 or higher, the container doesn't run as root")
    return port


def debug(env=os.environ):
    """DEBUG: log every API request and raw reply (headers never, credential fields redacted)."""
    return _flag(env, "DEBUG", False)


def _url(value):
    """ABS_URL must be a usable http(s) base URL; a bare host:port is a config error, not a network one."""
    check_url(value, "ABS_URL")
    parts = urllib.parse.urlsplit(value)
    if parts.query or parts.fragment:
        raise ValueError("ABS_URL: must be the base address, without ? or #")
    return value


def _formats(env):
    """WANT_FORMATS: "audio", "ebook" or both, separated by ";" or ","."""
    wanted = set(env.get("WANT_FORMATS", "").lower().replace(",", " ").replace(";", " ").split())
    if unknown := wanted - {"audio", "ebook"}:
        raise ValueError(f"WANT_FORMATS: use audio, ebook or both, not '{', '.join(sorted(unknown))}'")
    return frozenset(wanted)


def directory(env=os.environ):
    """CONFIG_DIR as a Path; set but empty means the default, not the current folder."""
    return Path(env.get("CONFIG_DIR", "").strip() or "/config")


def _flag(env, name, default):
    value = env.get(name, "").strip().lower()
    if not value:
        return default
    if value in ("true", "1", "yes"):
        return True
    if value in ("false", "0", "no"):
        return False
    raise ValueError(f"{name}: use true or false, not '{value}'")


# Optional list files in CONFIG_DIR, one entry per line, re-read every run.
IGNORE_SERIES_FILE = "ignore-series.txt"
IGNORE_BOOKS_FILE = "ignore-books.txt"
IGNORE_AUTHORS_FILE = "ignore-authors.txt"
PINS_FILE = "pins.txt"


def _lines(directory, name):
    """Non-empty, non-comment lines of CONFIG_DIR/name, or [] if it does not exist."""
    path = directory / name
    if not path.exists():
        return []
    try:
        text = path.read_text(encoding="utf-8-sig")  # tolerates a BOM from Windows editors
    except (OSError, UnicodeDecodeError) as err:
        raise ValueError(f"{name}: cannot read ({err})") from None
    lines = [line.strip() for line in text.splitlines()]
    return [line.removeprefix("\\") if line.startswith("\\#") else line
            for line in lines if line and not line.startswith("#")]


def list_line(text):
    r"""`text` as one list-file line: "#Murder" becomes "\#Murder", or it would be read as a comment."""
    text = " ".join(text.split())
    return f"\\{text}" if text.startswith("#") else text


def _without_comment(line):
    """"123  # A Court of ..." -> "123". Only for lines whose value cannot contain '#'."""
    return line.split("#", 1)[0].strip()


def _pin(item, source):
    """"Series name=123" (spaces around = allowed) -> (name as typed, 123)."""
    # The first "= number" that ends the entry or is followed by a note: both the
    # name and the note may contain "=".
    if match := re.fullmatch(r"(.*?\S)\s*=\s*([0-9]+)\s*(?:#.*)?", item.strip()):
        return match[1], _number(match[2], source)
    name, separator, series_id = item.rpartition("=")
    if not separator or not name.strip():
        raise ValueError(f"{source}: expected 'Series name=ID', got '{item}'")
    return name.strip(), _number(_without_comment(series_id), source)


def _pins(env, directory):
    """({normalized name: ID}, names as typed per source); pins.txt wins over the PINS setting."""
    pins, typed = {}, {}
    for source, entries in (("PINS", _items(env, "PINS")), (PINS_FILE, _lines(directory, PINS_FILE))):
        for name, series_id in (_pin(entry, source) for entry in entries):
            pins[normalize(name)] = series_id
            typed.setdefault(source, {})[normalize(name)] = name
    return pins, typed


def load(env=os.environ):
    """Build a Config; raise ValueError on missing or invalid settings."""
    values = {
        "ABS_URL": env.get("ABS_URL", "").strip().rstrip("/"),
        "ABS_API_KEY": _secret(env, "ABS_API_KEY"),
        "HARDCOVER_TOKEN": _secret(env, "HARDCOVER_TOKEN"),
    }
    # Registered before anything can print them: masked in every output from here on.
    redact.add_secret(values["ABS_API_KEY"])
    redact.add_secret(values["HARDCOVER_TOKEN"])
    for name in ("ABS_API_KEY", "HARDCOVER_TOKEN"):
        header_safe(values[name], name)
    calibre = _items(env, "CALIBRE_LIBRARY")
    # Audiobookshelf, Calibre or both; ABS settings are required as a pair.
    needed = ["HARDCOVER_TOKEN"]
    if values["ABS_URL"] or values["ABS_API_KEY"] or not calibre:
        needed += ["ABS_URL", "ABS_API_KEY"]
    if missing := [name for name in needed if not values[name]]:
        hint = " (or set CALIBRE_LIBRARY to use Calibre only)" if not calibre else ""
        raise ValueError(f"missing environment: {', '.join(missing)}{hint}")

    folder = directory(env)
    ignore_books = env.get("IGNORE_BOOKS", "").replace(",", ";")
    book_ids = [i for i in ignore_books.split(";") if i.strip()]
    file_ids = [_without_comment(line) for line in _lines(folder, IGNORE_BOOKS_FILE)]
    pins, typed = _pins(env, folder)
    for source, names in (("IGNORE_SERIES", _items(env, "IGNORE_SERIES")),
                          (IGNORE_SERIES_FILE, _lines(folder, IGNORE_SERIES_FILE))):
        typed[source] = {normalize(name): name for name in names}
    return Config(
        abs_url=_url(values["ABS_URL"]) if values["ABS_URL"] else "",
        abs_token=values["ABS_API_KEY"],
        hardcover_token=values["HARDCOVER_TOKEN"],
        directory=folder,
        libraries=_items(env, "LIBRARIES"),
        ignore_series={*typed["IGNORE_SERIES"], *typed[IGNORE_SERIES_FILE]},
        ignore_books={_number(i, "IGNORE_BOOKS") for i in book_ids}
        | {_number(i, IGNORE_BOOKS_FILE) for i in file_ids if i},
        pins=pins,
        typed=typed,
        include_fractional=_flag(env, "INCLUDE_FRACTIONAL", False),
        include_upcoming=_flag(env, "INCLUDE_UPCOMING", True),
        cache_days=_number(env.get("CACHE_DAYS", "").strip() or "7", "CACHE_DAYS"),
        calibre_libraries=calibre,
        notify=notify_module.load(env, _secret),
        want_formats=_formats(env),
        new_by_authors=_number(env.get("NEW_BY_AUTHORS", "").strip() or "0", "NEW_BY_AUTHORS", 1000),
        ignore_authors=frozenset(normalize(name) for name in (
            *_items(env, "IGNORE_AUTHORS"), *_lines(folder, IGNORE_AUTHORS_FILE))),
    )
