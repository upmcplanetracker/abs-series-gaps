"""All settings come from environment variables."""

import os
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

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


def _secret(env, name):
    """Read NAME, or the file named by NAME_FILE."""
    if env.get(f"{name}_FILE"):
        return Path(env[f"{name}_FILE"]).read_text().strip()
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


def _url(value):
    """ABS_URL must be absolute http(s); a bare host:port is a config error, not a network one."""
    parts = urllib.parse.urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(f"ABS_URL: '{value}' must start with http:// or https://")
    return value


def _flag(env, name, default):
    value = env.get(name, "").strip().lower()
    if not value:
        return default
    if value in ("true", "1", "yes"):
        return True
    if value in ("false", "0", "no"):
        return False
    raise ValueError(f"{name}: use true or false, not '{value}'")


def _pins(env):
    """PINS is "Series name=123;Other series=456"."""
    pins = {}
    for item in _items(env, "PINS"):
        name, separator, series_id = item.rpartition("=")
        if not separator or not name.strip():
            raise ValueError(f"PINS: expected 'Series name=ID', got '{item}'")
        pins[normalize(name)] = _number(series_id, "PINS")
    return pins


def load(env=os.environ):
    """Build a Config; raise ValueError on missing or invalid settings."""
    values = {
        "ABS_URL": env.get("ABS_URL", "").strip().rstrip("/"),
        "ABS_API_KEY": _secret(env, "ABS_API_KEY"),
        "HARDCOVER_TOKEN": _secret(env, "HARDCOVER_TOKEN"),
    }
    if missing := [name for name, value in values.items() if not value]:
        raise ValueError(f"missing environment: {', '.join(missing)}")

    ignore_books = env.get("IGNORE_BOOKS", "").replace(",", ";")
    return Config(
        abs_url=_url(values["ABS_URL"]),
        abs_token=values["ABS_API_KEY"],
        hardcover_token=values["HARDCOVER_TOKEN"],
        directory=Path(env.get("CONFIG_DIR", "/config")),
        libraries=_items(env, "LIBRARIES"),
        ignore_series={normalize(n) for n in _items(env, "IGNORE_SERIES")},
        ignore_books={_number(i, "IGNORE_BOOKS") for i in ignore_books.split(";") if i.strip()},
        pins=_pins(env),
        include_fractional=_flag(env, "INCLUDE_FRACTIONAL", False),
        include_upcoming=_flag(env, "INCLUDE_UPCOMING", True),
        cache_days=_number(env.get("CACHE_DAYS", "").strip() or "7", "CACHE_DAYS"),
    )
