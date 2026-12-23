"""Remove credentials from anything this program writes: log, errors, debug, report.

Layers, applied in order:
1. Known secrets: the configured ABS_API_KEY and HARDCOVER_TOKEN, wherever they appear.
2. JSON fields whose name looks like a credential ("token", "apiKey", "password", ...).
3. Anything shaped like a JWT (eyJ....) or an "Authorization: Bearer ..." value.
"""

import re
import sys

MASK = "[redacted]"
# Shorter values would mask ordinary words; real keys are far longer.
MIN_SECRET = 8

_known = set()

_FIELD = re.compile(
    r'("[A-Za-z_]*(?:token|secret|passw(?:or)?d|api_?key|authorization|cookie|session|jwt)[A-Za-z_]*"\s*:\s*)'
    r'"(?:[^"\\]|\\.)*"',
    re.IGNORECASE,
)
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*")
# At least 8 token characters with a letter and a digit: "The Bearer of Bad News" or a
# pin for "Standard Bearer" is a title. Configured keys are masked by layer 1 whatever they look like.
_BEARER = re.compile(
    r"(\bBearer\s+)(?=[\w.~+/=-]*[A-Za-z])(?=[\w.~+/=-]*\d)[\w.~+/=-]{8,}", re.IGNORECASE | re.ASCII)


def add_secret(value):
    """Register a credential so its exact value is masked everywhere."""
    value = (value or "").strip()
    if len(value) >= MIN_SECRET:
        _known.add(value)
        # The Hardcover key is often pasted with its "Bearer " prefix.
        if value.lower().startswith("bearer "):
            _known.add(value[7:].strip())


def redact(text):
    """`text` with every credential replaced by [redacted]."""
    if not text:
        return text
    for secret in sorted(_known, key=len, reverse=True):
        text = text.replace(secret, MASK)
    text = _FIELD.sub(lambda m: f'{m.group(1)}"{MASK}"', text)
    text = _JWT.sub(MASK, text)
    return _BEARER.sub(lambda m: m.group(1) + MASK, text)


class Stream:
    """Wraps stdout/stderr so every write is redacted, tracebacks included."""

    def __init__(self, stream):
        self._stream = stream

    def write(self, text):
        return self._stream.write(redact(text))

    def __getattr__(self, name):
        return getattr(self._stream, name)


def install():
    """Route this process's stdout and stderr through redaction (idempotent)."""
    if not isinstance(sys.stdout, Stream):
        sys.stdout = Stream(sys.stdout)
    if not isinstance(sys.stderr, Stream):
        sys.stderr = Stream(sys.stderr)
