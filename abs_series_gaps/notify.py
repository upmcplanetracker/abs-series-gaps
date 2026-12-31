"""Optional notifications after a run: ntfy, an Apprise API server, a generic JSON webhook.

Standard library only. A notification that cannot be delivered is a warning:
it never changes the run's exit code or its report.
"""

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from . import __version__
from . import redact as redact_module
from .http import TRANSIENT, USER_AGENT, check_url, error_body, header_safe, redirect_hint

NAME = "abs-series-gaps"
# Books listed in one message; the rest are counted ("and 7 more in report.txt").
MAX_LISTED = 10
TIMEOUT = 20
# ntfy turns a longer message (UTF-8 bytes) into an attachment, or refuses it where those are off.
NTFY_LIMIT = 4096
RETRIES = 2
NOTIFY_ON = ("new", "missing", "always")


class NotifyError(Exception):
    """A notification could not be delivered."""


@dataclass
class Message:
    """One notification; `data` is the structured part sent to WEBHOOK_URL."""

    event: str  # "new", "missing", "complete", "error" or "test"
    title: str
    body: str
    data: dict = field(default_factory=dict)

    @property
    def failure(self):
        return self.event == "error"


@dataclass
class Target:
    """One destination. `name` is what the log shows; the URL may hold a token."""

    name: str
    url: str
    payload: object  # callable(Message) -> dict
    headers: dict = field(default_factory=dict)


@dataclass
class Settings:
    targets: list = field(default_factory=list)
    on: str = "new"
    errors: bool = True


def _fit(text, limit):
    """`text` cut at a line end to at most `limit` UTF-8 bytes, with a note that it was cut."""
    raw = text.encode(errors="backslashreplace")
    if len(raw) <= limit:
        return text
    note = "\n... (shortened; see report.txt or the log)"
    raw = raw[:limit - len(note)]
    whole = raw.rpartition(b"\n")[0] or raw
    return whole.decode(errors="ignore") + note


def _ntfy(url, token):
    """https://ntfy.sh/my-topic -> JSON publish to https://ntfy.sh/ (UTF-8 safe titles)."""
    parts = urllib.parse.urlsplit(check_url(url, "NTFY_URL"))
    path, _, topic = parts.path.rstrip("/").rpartition("/")
    if not topic:
        raise ValueError("NTFY_URL: needs the topic, e.g. https://ntfy.sh/my-topic")
    base = urllib.parse.urlunsplit((parts.scheme, parts.netloc, path + "/", "", ""))

    def payload(message):
        return {
            "topic": topic, "title": message.title, "message": _fit(message.body, NTFY_LIMIT),
            "tags": ["warning"] if message.failure else ["books"],
            "priority": 4 if message.failure else 3,
        }

    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return Target("ntfy", base, payload, headers)


def _apprise(url, targets, tag):
    """Apprise API: /notify/KEY (saved config, optional tag) or /notify with APPRISE_TARGETS."""
    check_url(url, "APPRISE_URL")

    def payload(message):
        body = {"title": message.title, "body": message.body, "format": "text",
                "type": "failure" if message.failure else "info"}
        if targets:
            body["urls"] = targets
        if tag:
            body["tag"] = tag
        return body

    return Target("Apprise", url, payload)


def _webhook(url):
    check_url(url, "WEBHOOK_URL")

    def payload(message):
        return {"source": NAME, "version": __version__, "event": message.event,
                "title": message.title, "message": message.body, **message.data}

    return Target("webhook", url, payload)


def load(env, secret):
    """Settings from the environment; `secret(env, NAME)` reads NAME or NAME_FILE.

    Raises ValueError on an invalid setting. Values that can carry a token are
    registered for redaction before anything can print them.
    """
    ntfy_url = env.get("NTFY_URL", "").strip()
    ntfy_token = secret(env, "NTFY_TOKEN")
    apprise_url = env.get("APPRISE_URL", "").strip()
    apprise_targets = secret(env, "APPRISE_TARGETS")
    webhook_url = secret(env, "WEBHOOK_URL")
    redact_module.add_secret(ntfy_token)
    redact_module.add_secret(webhook_url)
    redact_module.add_secret(apprise_targets)
    # Apprise takes several URLs separated by spaces or commas: mask each one too.
    for one in apprise_targets.replace(",", " ").split():
        redact_module.add_secret(one)
    # Sent as a header; a bad character would fail every delivery as a network error.
    header_safe(ntfy_token, "NTFY_TOKEN")

    targets = []
    if ntfy_url:
        targets.append(_ntfy(ntfy_url, ntfy_token))
    if apprise_url:
        targets.append(_apprise(apprise_url, apprise_targets, env.get("APPRISE_TAG", "").strip()))
    elif apprise_targets:
        raise ValueError("APPRISE_TARGETS needs APPRISE_URL (the Apprise API server)")
    if webhook_url:
        targets.append(_webhook(webhook_url))

    on = env.get("NOTIFY_ON", "").strip().lower() or "new"
    if on not in NOTIFY_ON:
        raise ValueError(f"NOTIFY_ON: use {', '.join(NOTIFY_ON)}, not '{on}'")
    errors = env.get("NOTIFY_ERRORS", "").strip().lower() or "true"
    if errors not in ("true", "1", "yes", "false", "0", "no"):
        raise ValueError(f"NOTIFY_ERRORS: use true or false, not '{errors}'")
    return Settings(targets, on, errors in ("true", "1", "yes"))


def _post(target, message, sleep):
    """POST the target's JSON; retries 429, 5xx and network errors. Raises NotifyError."""
    data = json.dumps(target.payload(message), ensure_ascii=False).encode(errors="backslashreplace")
    headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT, **target.headers}
    error = "not sent"
    for attempt in range(RETRIES + 1):
        request = urllib.request.Request(target.url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as reply:
                reply.read()
                return
        except urllib.error.HTTPError as err:
            error = f"HTTP {err.code} {error_body(err, 200).strip()}".rstrip() + redirect_hint(err)
            if err.code < 500 and err.code != 429:
                break
        except TRANSIENT as err:
            error = f"{type(err).__name__}: {err}"
        if attempt < RETRIES:
            sleep(2 * 2 ** attempt)
    raise NotifyError(redact_module.redact(error))


def deliver(settings, message, names=None, log=None, sleep=None):
    """Deliver `message` to the targets named in `names` (default: all); returns the names delivered.

    Never raises: a notification must never stop the service.
    """
    log = log or (lambda line: print(line, file=sys.stderr, flush=True))
    sleep = sleep or time.sleep
    sent = []
    for target in settings.targets:
        if names is not None and target.name not in names:
            continue
        try:
            _post(target, message, sleep)
            sent.append(target.name)
        except Exception as err:  # noqa: BLE001 - a notification must never stop the service
            log(f"warning: {target.name} notification failed: {redact_module.redact(str(err))}")
    if sent:
        log(f"Notified: {', '.join(sent)} ({message.event})")
    return set(sent)


def send(settings, message, log=None, sleep=None):
    """Deliver `message` to every target; returns the number that failed. Never raises."""
    return len(settings.targets) - len(deliver(settings, message, None, log, sleep))


def to_dict(message):
    """Message -> plain dict for the outbox."""
    return {"event": message.event, "title": message.title, "body": message.body, "data": message.data}


def from_dict(value):
    """Outbox dict -> Message; raises KeyError/TypeError on a damaged entry."""
    return Message(value["event"], value["title"], value["body"], value.get("data") or {})


def _book_line(book):
    date = f" ({book['release_date']})" if book.get("release_date") else ""
    if book.get("kind") == "author":
        return f"{book['author']} · {book['title']}{date}" + (f"\n{book['url']}" if book.get("url") else "")
    position = f"#{book['position']:g} " if book.get("position") is not None else ""
    line = f"{book['series']} · {position}{book['title']}{date}"
    return line + (f"\n{book['url']}" if book.get("url") else "")


def _listing(books, mark_new):
    """Up to MAX_LISTED book lines; `mark_new` puts NEW after the title, before the link."""
    lines = [_book_line({**b, "title": b["title"] + (" NEW" if mark_new and b["new"] else "")})
             for b in books[:MAX_LISTED]]
    if len(books) > MAX_LISTED:
        lines.append(f"... and {len(books) - MAX_LISTED} more in report.txt")
    return lines


def _plural(n, word):
    return f"{n} {word}{'s' * (n != 1 and not word.endswith('s'))}"


def for_run(settings, books, summary, counts):
    """The message for a complete run, or None when NOTIFY_ON says to stay quiet.

    `books`: dicts from run.Outcome (kind "missing", "soon", "author", ...); `summary`: the
    report's Summary line; `counts`: its numbers.
    """
    missing = [b for b in books if b["kind"] == "missing"]
    new = [b for b in missing if b["new"]]
    by_authors = [b for b in books if b["kind"] == "author" and b["new"]]
    data = {"summary": counts, "books": books}
    if new or by_authors:
        parts = []
        if new:
            # Series is its own plural.
            series = len({b["series"] for b in new})
            parts.append(f"{_plural(len(new), 'new missing book')} in {_plural(series, 'series')}")
        if by_authors:
            parts.append(f"{_plural(len(by_authors), 'new book')} by authors you have")
        title = f"{NAME}: {' and '.join(parts)}"
        return Message("new", title, "\n".join([*_listing(new + by_authors, False), "", summary]), data)
    if settings.on == "new":
        return None
    if missing:
        series = len({b["series"] for b in missing})
        title = f"{NAME}: {_plural(len(missing), 'missing book')} in {_plural(series, 'series')}"
        return Message("missing", title, "\n".join([*_listing(missing, True), "", summary]), data)
    if settings.on == "always":
        return Message("complete", f"{NAME}: run complete, nothing missing", summary, data)
    return None


def failure(text):
    """Message for an aborted run or a rejected key."""
    return Message("error", f"{NAME}: run failed", text, {"error": text})


def test():
    return Message("test", f"{NAME}: test notification",
                   f"Notifications from {NAME} {__version__} reach this target.")
