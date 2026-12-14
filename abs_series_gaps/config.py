"""All settings come from environment variables."""

import os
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


def _number(value, name):
    if not value.strip().isdigit():
        raise ValueError(f"{name}: '{value}' is not a whole number")
    return int(value)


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
        abs_url=values["ABS_URL"],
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
