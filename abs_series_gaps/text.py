"""Title and name normalization used for matching."""

import re
import unicodedata


def normalize(value):
    """Lowercase, strip accents, punctuation and leading articles."""
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(c for c in value if not unicodedata.combining(c)).casefold()
    value = value.replace("&", " and ")
    value = re.sub(r"['’]", "", value)
    value = " ".join(re.sub(r"[^\w]+", " ", value).split())
    return re.sub(r"^(the|a|an) ", "", value)


def series_key(value):
    """Normalized series name without a trailing "series", "saga" or "trilogy"."""
    return re.sub(r" (series|saga|trilogy)$", "", normalize(value))


def title_key(value):
    """Normalized title without subtitle or bracketed edition notes."""
    value = re.sub(r"[\(\[].*?[\)\]]", " ", value or "")
    return normalize(value.split(":")[0])
