"""Settings: secrets and URLs from the environment, preferences from config.toml."""

import os
import tomllib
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


def load(env=os.environ):
    """Build a Config; raise ValueError on missing or invalid settings."""
    directory = Path(env.get("CONFIG_DIR", "/config"))
    path = directory / "config.toml"
    data = tomllib.loads(path.read_text()) if path.exists() else {}

    known = {"libraries", "ignore_series", "ignore_books", "pins",
             "include_fractional", "include_upcoming", "cache_days"}
    if unknown := set(data) - known:
        raise ValueError(f"unknown config.toml keys: {', '.join(sorted(unknown))}")

    values = {
        "ABS_URL": env.get("ABS_URL", "").strip().rstrip("/"),
        "ABS_API_KEY": _secret(env, "ABS_API_KEY"),
        "HARDCOVER_TOKEN": _secret(env, "HARDCOVER_TOKEN"),
    }
    if missing := [name for name, value in values.items() if not value]:
        raise ValueError(f"missing environment: {', '.join(missing)}")

    return Config(
        abs_url=values["ABS_URL"],
        abs_token=values["ABS_API_KEY"],
        hardcover_token=values["HARDCOVER_TOKEN"],
        directory=directory,
        libraries=data.get("libraries", []),
        ignore_series={normalize(n) for n in data.get("ignore_series", [])},
        ignore_books={int(i) for i in data.get("ignore_books", [])},
        pins={normalize(k): int(v) for k, v in data.get("pins", {}).items()},
        include_fractional=bool(data.get("include_fractional", False)),
        include_upcoming=bool(data.get("include_upcoming", True)),
        cache_days=int(data.get("cache_days", 7)),
    )
