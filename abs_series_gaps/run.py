"""One pass over every series, producing report lines."""

import dataclasses
import json

from .http import ApiError
from .match import Match, find_missing, resolve
from .models import CatalogBook
from .text import normalize


def _label(book):
    return f"#{book.position:g} {book.title} [{book.id}]"


def _lookup(series, config, client, store):
    """Cached resolve + catalog fetch. The key covers everything matching depends on."""
    pin = config.pins.get(normalize(series.name))
    key = json.dumps([series.name, pin, sorted([b.asin, b.isbn, b.author] for b in series.books)])

    def produce():
        match = resolve(series, client, pin)
        if match is None:
            return None
        found = client.series_books(match.series_id)
        if found is None:
            return None
        name, books = found
        return {
            "id": match.series_id, "confident": match.confident, "how": match.how,
            "owned_ids": sorted(match.owned_ids), "name": name,
            "books": [dataclasses.asdict(b) for b in books],
        }

    data = store.cached(key, produce)
    if data is None:
        return None, None, []
    match = Match(data["id"], data["confident"], data["how"], frozenset(data["owned_ids"]))
    return match, data["name"], [CatalogBook(**b) for b in data["books"]]


def run(series_list, config, client, store, today, emit):
    """Check every series and emit results. Returns the number of failed series."""
    checked = with_gaps = review = failed = 0
    for series in series_list:
        if normalize(series.name) in config.ignore_series:
            continue
        checked += 1
        try:
            match, name, catalog = _lookup(series, config, client, store)
        except ApiError as err:
            # Bad credentials or exhausted quota will fail every series: stop now.
            if err.status in (401, 403, 429):
                raise
            failed += 1
            emit(f"[ERROR] {series.name}: {err}")
            continue

        if match is None or not catalog:
            review += 1
            emit(f"[CHECK] {series.name}: not found on Hardcover")
            continue
        if not match.confident:
            review += 1
            emit(f"[CHECK] {series.name}: unsure match '{name}'; if right, pin it to {match.series_id}")
            continue

        released, upcoming = find_missing(
            series, catalog, match.owned_ids, today, config.include_fractional
        )
        released = [b for b in released if b.id not in config.ignore_books]
        upcoming = [b for b in upcoming if b.id not in config.ignore_books]
        if released:
            with_gaps += 1
        for book in released:
            tag = "[NEW]  " if store.mark_gap(book.id) else "[GAP]  "
            emit(f"{tag} {series.name}: {_label(book)}")
        if config.include_upcoming:
            for book in upcoming:
                emit(f"[SOON]  {series.name}: {_label(book)} ({book.release_date})")

    emit(
        f"Summary: {checked} series, {with_gaps} with gaps, {review} need review, "
        f"{failed} failed, {client.requests} Hardcover requests"
    )
    return failed
