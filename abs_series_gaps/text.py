"""Title and name normalization used for matching."""

import re
import unicodedata


# Invisible characters that spell words in some scripts and join emoji.
_JOINERS = "\u200c\u200d"


def one_line(text):
    """`text` as harmless text on one line.

    Titles come from Hardcover, where anyone can edit them, and go to the log,
    the report and notifications. A line break could fake a line of the report,
    a terminal escape clear or rewrite the screen, and a direction mark reverse
    what follows it.
    """
    if text.isprintable():
        return text
    out = []
    for char in text:
        kind = unicodedata.category(char)
        if kind in ("Cc", "Zl", "Zp", "Cs"):  # control, line and paragraph separators, half a character
            out.append(" ")
        elif kind != "Cf" or char in _JOINERS:
            out.append(char)
    return "".join(out).strip()


def as_text(value):
    """`value` on one line if it is a string, a number as its digits, else "".

    One odd API field must not stop a run.
    """
    if isinstance(value, str):
        return one_line(value)
    return str(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else ""


def normalize(value):
    """Lowercase, strip accents, punctuation and leading articles."""
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(c for c in value if not unicodedata.combining(c)).casefold()
    value = value.replace("&", " and ")
    value = re.sub(r"['’]", "", value)
    value = " ".join(re.sub(r"[^\w]+", " ", value).split())
    return re.sub(r"^(the|a|an) ", "", value)


def series_key(value):
    """Normalized series name without trailing words like "series" or "trilogy".

    Repeated, so "Sprawl Trilogy Series" and "The Dune Sequence" compare equal
    to Hardcover's "Sprawl" and "Dune".
    """
    key, previous = normalize(value), None
    while key != previous:
        previous = key
        key = re.sub(r" (series|saga|trilogy|sequence|duology|quartet|cycle|novels|books)$", "", key)
    return key


def title_parts(value):
    """(title, subtitle) as normalized keys, without bracketed edition notes; "" if there is no subtitle."""
    value = re.sub(r"[\(\[].*?[\)\]]", " ", value or "")
    title, _, subtitle = value.partition(":")
    return normalize(title), normalize(subtitle)


def title_key(value):
    """Normalized title without subtitle or bracketed edition notes."""
    return title_parts(value)[0]


# Edition notes ABS often carries in a series name; they are not part of it.
_EDITION = re.compile(
    r"\s*[\(\[][^\)\]]*\b(editions?|full[- ]cast|dramati[sz]ed|unabridged|abridged|audio\w*)\b[^\)\]]*[\)\]]",
    re.IGNORECASE,
)


def clean_series_name(name, author=""):
    """Series name as a person would write it, from ABS's folder-style names.

    "William Gibson-Sprawl[1-3]"                       -> "Sprawl"
    "Robert A. Heinlein-Juveniles-#6-The Rolling Stones" -> "Juveniles"
    "Harry Potter (Full-Cast Editions)"                 -> "Harry Potter"
    "Jane Smith-Jones - Spider-Man"                     -> "Spider-Man"
    The author prefix is dropped only when it is this series' author.
    """
    cleaned = _EDITION.sub("", name or "")
    cleaned = re.sub(r"\s*\[[\d\s.,-]*\]\s*$", "", cleaned)        # [1-3]
    cleaned = re.sub(r"\s*-\s*#\s*[\d.]+\s*(-.*)?$", "", cleaned)  # -#6-Title
    # Every hyphen, not only the first: the author's own name may hold one.
    for dash in re.finditer("-", cleaned) if author else ():
        if cleaned[dash.end():].strip() and normalize(cleaned[:dash.start()]) == normalize(author):
            cleaned = cleaned[dash.end():]
            break
    cleaned = cleaned.strip(" -")
    return cleaned or (name or "").strip()


def clean_title(title, author=""):
    """(title, number) from ABS titles that carry series info.

    "Bridge, Book 2 - Idoru"                    -> ("Idoru", "2")
    "William Gibson - Bridge 1 - Virtual Light" -> ("Virtual Light", "1")
    "2019 - Golden State"                       -> ("Golden State", "")  years are not numbers
    "4| The Breathing Method"                   -> ("The Breathing Method", "")
    "Time Enough for Love - Part 1" is kept: only a prefix with a number, or the
    author alone, is treated as series info.
    """
    text = re.sub(r"^\d{1,3}\s*\|\s*", "", (title or "").strip())
    prefix, dash, rest = text.rpartition(" - ")
    if not dash or not rest.strip():
        return text, ""
    numbers = re.findall(r"\d+(?:\.\d+)?", prefix)
    if not numbers and not (author and normalize(prefix) == normalize(author)):
        return text, ""
    small = [n for n in numbers if float(n) < 1000]
    return rest.strip(), (small[-1] if small else "")


def words_within(a, b):
    """True if one name's words are all in the other's ("Juveniles" / "Heinlein's Juveniles")."""
    first, second = set(series_key(a).split()), set(series_key(b).split())
    return bool(first and second) and (first <= second or second <= first)
