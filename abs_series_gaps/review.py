"""--review: go through [CHECK] results and save decisions to the list files."""

import os

from . import config as config_module
from .http import ApiError


def append_line(path, line):
    """Add `line` to a list file, on a line of its own, and make sure it reaches the disk.

    Half a line after a power cut would be a valid pin to another series.
    """
    text = path.read_text(encoding="utf-8-sig") if path.exists() else ""
    with path.open("a", encoding="utf-8") as handle:
        if text and not text.endswith("\n"):
            handle.write("\n")
        handle.write(config_module.list_line(line) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _confirm_id(series_id, client, ask, say):
    """Show what a typed Hardcover ID is and ask to confirm; False if declined or unknown."""
    try:
        found = client.series_books(series_id)
    except ApiError as err:
        say(f"   could not look up {series_id}: {err}")
        return False
    if not found:
        say(f"   Hardcover has no series {series_id}")
        return False
    by = f" by {found['author']}" if found["author"] else ""
    say(f"   {series_id} is \"{found['name']}\"{by}, {len(found['books'])} numbered books")
    return ask("   Pin to it? [y/N]: ").strip().lower() in ("y", "yes")


def review(checks, directory, client, ask=input, say=print):
    """Ask about each check; returns (pins saved, series ignored).

    Choices: (P)in to the suggestion, (E)nter another ID, (I)gnore, (S)kip
    (the default), (Q)uit. Saved lines apply from the next run.
    """
    pins_file = directory / config_module.PINS_FILE
    ignore_file = directory / config_module.IGNORE_SERIES_FILE
    pinned = ignored = 0
    for number, check in enumerate(checks, 1):
        say("")
        say(f"[{number}/{len(checks)}] " + check.lines[0].removeprefix("== "))
        for line in check.lines[1:]:
            say(line)
        choices = ([f"(P)in to {check.suggest}"] if check.suggest else []) + [
            "(E)nter a Hardcover series ID", "(I)gnore series", "(S)kip", "(Q)uit"]
        while True:
            answer = ask(f"   {', '.join(choices)} [S]: ").strip().lower()[:1] or "s"
            if answer == "q":
                return pinned, ignored
            if answer == "s":
                break
            if answer == "i":
                append_line(ignore_file, check.series)
                say(f"   added to {ignore_file.name}")
                ignored += 1
                break
            series_id = None
            if answer == "p" and check.suggest:
                series_id = check.suggest
            elif answer == "e":
                typed = ask("   Hardcover series ID (the number in a [CHECK] line or from the site): ").strip()
                if typed.isdecimal() and _confirm_id(int(typed), client, ask, say):
                    series_id = int(typed)
            if series_id:
                append_line(pins_file, f"{check.series} = {series_id}")
                say(f"   added to {pins_file.name}")
                pinned += 1
                break
    return pinned, ignored
