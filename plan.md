# Plan: abs-series-gaps

One-shot CLI: list books missing from series partly owned in Audiobookshelf.

## Scope
- In: ABS book libraries (audio and ebook), Hardcover catalog, log + report.txt, cache, ignore/pin settings via environment only, one-shot or built-in interval.
- Out: web UI, downloading, per-format gaps. (Calibre added in 0.4.0, notifications in 0.5.0.)

## Flow
ABS series (merged by name across libraries) -> resolve Hardcover series
(pin, then ASIN/ISBN vote, then exact name, then search) -> catalog -> diff -> report.

## Rules
- Owned: Hardcover book ID, else sequence, else normalized title.
- Low confidence is reported as CHECK, never as GAP.
- Hidden by default: compilations, unnumbered, position 0, fractional, unreleased.
- Stay under Hardcover free limits (60/min, 5,000/day).
- A run that cannot be trusted (aborted, or every lookup failed) keeps the old report.txt and records nothing.

## Boundary audit (Dec 2026)

Effect: **loss** = silent data loss or wrong report, **crash** = traceback/loop dies, **dup** = repeated work.

| # | Boundary | Input / event | Before | Effect | Fix |
|---|---|---|---|---|---|
| 1 | ABS API | Series list has no `ORDER BY` without `sort`; LIMIT/OFFSET pages shift | Series skipped or repeated | loss | `sort=addedAt`, dedupe by series and item ID, warn if count != `total` |
| 2 | ABS API | Response without `total` | Stopped after page 1 | loss | Page until a short or empty page |
| 3 | ABS API | JSON of wrong shape (proxy, error object), `media: null` | `KeyError`/`AttributeError` escapes | crash | Shape checks raise `ApiError` |
| 4 | HTTP | Reset/`IncompleteRead`/TLS error while reading body | Not retried; `IncompleteRead` uncaught | crash / whole run aborted | Retry all `OSError`, `HTTPException`, decode errors |
| 5 | HTTP | Error body unreadable | Exception from error handler | crash | Guarded read |
| 6 | Hardcover | Expired/invalid key returns HTTP 200 + `invalid-jwt`/`access-denied` | Every series `[ERROR]`, report.txt overwritten, run recorded | loss | Mapped to 401, aborts run |
| 7 | Hardcover | Schema change / outage: every lookup fails | Same as 6, burns quota | loss + dup | Abort after 5 failures in a row, or when all failed |
| 8 | Hardcover | Malformed row (`book: null`, non-numeric search id, odd `results`) | `TypeError`/`ValueError` aborts the run at the same uncached series on every retry | crash loop / dup | Defensive parsing; per-series catch of data errors |
| 9 | Hardcover | Series with >100 matching editions | Truncated silently | loss | Identifiers sent in batches of 50 |
| 10 | Hardcover | `release_date` with time part | Treated as upcoming on release day | loss | First 10 chars only |
| 11 | SQLite | Unwritable dir, locked, disk full (`sqlite3.Error` is not `OSError`) | Uncaught | crash | Caught: config error at open, abort during run |
| 12 | SQLite | Corrupt `cache.db` | Crash on every start | crash loop | Moved to `cache.db.corrupt-*`, recreated |
| 13 | SQLite | Cached value from an older version / undecodable | `TypeError` uncaught | crash | Cache versioned; bad entries refetched |
| 14 | Clock | Wall clock jumped back after a cache write | Entries "fresh" until clock catches up | loss (stale) | Future timestamps count as stale |
| 15 | Container restart | Restart, image update, reboot | Full run every start | dup | Loop waits for the remainder of the interval since the last finished run |
| 16 | Concurrency | One-shot `run --rm` while the service runs | Two runs, double Hardcover rate -> 429 abort | dup + abort | `flock` on `CONFIG_DIR/.lock`; second run skips |
| 17 | File I/O | Power loss right after `report.txt` replace | Possible empty report | loss | `fsync` file and directory |
| 18 | File I/O | Non-UTF-8 locale | `UnicodeEncodeError` on every run | crash / abort | UTF-8 report, `backslashreplace` stdio |
| 19 | Env | `ABS_URL` without scheme | Retried each interval as a run error | dup | Config error (exit 2) |
| 20 | Env | `RUN_INTERVAL_HOURS` huge or Unicode digit (`²`) | `OverflowError`/`ValueError` | crash | Decimal only, max 8760 |
| 21 | Compose | `RUN_INTERVAL_HOURS=0` with `up -d` + restart policy | Container reruns forever | dup | Documented: 0 only with `run --rm` |

Not changed: SIGTERM mid-run already safe (lookups committed per series, gaps held until the end, old report kept).

## Boundary audit 2 (0.5.1)

Second pass over every boundary after Calibre (0.4) and notifications (0.5). Same effect labels.

| # | Boundary | Input / event | Before | Effect | Fix |
|---|---|---|---|---|---|
| 22 | Notify | Kill/stop between `finish()` and delivery, or every target down | `NEW` already recorded; message never sent (nothing logged when killed) | loss | `outbox` table committed in the same transaction as the run; delivered after it and again at the start of later runs, dropped after 3 failed runs |
| 23 | Notify / HTTP | POST answered 301/302/303 (proxy redirecting http to https) | urllib re-sends it as a body-less GET; target answers 200; log says `Notified` | loss | POST redirects are not followed; error names the host it points to |
| 24 | Lock | `--review` waiting at a prompt | Run lock held; the service's scheduled run is skipped for a whole interval | dup / missed run | Lock released before the review starts |
| 25 | File I/O | `--review` cannot read or append a list file (non-UTF-8, read-only) | Reported as `run aborted` (exit 1 + failure notification) after a complete run | wrong status | Review stops with the reason; the run's status stands |
| 26 | ABS API | Zero series (key's user lost library access, library not scanned yet) | Complete run: empty `report.txt` replaces the last one, run recorded | loss | No series = run not trusted; old report kept |
| 27 | SQLite | `cache.db` busy/locked by another program at open | Configuration error, exit 2: loop service stops | crash | Busy/locked is a failed run (exit 1), retried next interval |
| 28 | Hardcover | Book `id` null or a string | `NULL` gets an arbitrary rowid in `gaps`; string IDs never match owned or ignored IDs | loss | Rows without an integer ID skipped |
| 29 | Hardcover | `release_date` not a string, or not `YYYY-MM-DD` | `TypeError` for that series on every run (never cached); odd formats mis-sorted against today | dup / loss | Only an ISO date counts; anything else is "no date" |
| 30 | Env / secret files | BOM, newline or other non-ASCII in a key or `*_FILE` | Header encode error treated as a network error: retried, then a failed run every interval | dup | `*_FILE` read as `utf-8-sig`; a key with such characters is a configuration error naming it |
| 31 | Startup check | Unexpected value from a source during the loop's restart check or `--check` (e.g. non-numeric Calibre `series_index`) | Traceback, process exits, restart loop | crash | Caught like an unreachable service (exit 1, loop keeps its schedule); non-numeric index ignored |
| 32 | Clock | A run recorded while the clock was ahead | Every restart runs at once until real time passes it | dup | Restart schedule ignores runs recorded in the future |

Not changed:
- A notification delivered but not acknowledged (timeout) can be sent twice: at-least-once is preferred to lost.
- One of several ABS libraries silently returning nothing can't be told from an emptied library; only all-empty is caught (26).
- "No series found" results are cached for `CACHE_DAYS` like any lookup; `--fresh` clears them.
- A series lookup interrupted half way is redone whole; finished series are cached.
- ABS still starting after a host reboot fails that run; it is retried next interval.
- Corrupt `cache.db` with a `-journal` beside it: SQLite plays back or discards the journal on the first open, so nothing reaches the fresh file (checked).

## Boundary audit 3 (0.6.0)

Third pass. Each row was reproduced with a failing test on 0.5.4 first (`tests/test_audit3.py`).

| # | Boundary | Input / event | Before | Effect | Fix |
|---|---|---|---|---|---|
| 33 | Container restart / notify | Expired key: exit 2, restart policy starts it again | One failure notification per restart (every minute or 5 minutes) | dup | `.failures` in CONFIG_DIR: same failure at most once in 23 h, cleared by a complete run, recorded only if delivered |
| 34 | Container restart / outbox | Target down for a day, or a restart loop | Two attempts per run and one per restart: dropped after 2 runs, or within minutes | loss | One attempt per run; dropped only after 3 runs **and** 3 days (`outbox.at`, added in place) |
| 35 | Calibre file | `metadata.db` locked, or a hot `-journal`/`-wal` on a read-only mount | Fallback to `immutable=1`, which ignores locks and journals: half-saved library read | loss | Busy is never bypassed; no fallback while a journal or WAL holds data |
| 36 | Calibre mount | Library read by the last run is not mounted now | Warning; report replaced, every Calibre-only book `[MISSING] NEW` and notified; the run after it has `NEW` suppressed | loss | Failed run, old report kept. Never-seen libraries still only warn. A library lost between check and read fails too |
| 37 | SQLite | Damage past the first page of `cache.db` | Opens fine, every run aborts at the same place forever | crash loop | `PRAGMA quick_check` at open; moved aside like other corruption |
| 38 | Hardcover | Field missing or null, search backend error (`results` null or without `hits`) | Taken as "no results", cached as "no such series" for `CACHE_DAYS` | loss | `ApiError` (retried, not cached, 5 in a row abort). Error messages cut at 1,000 characters |
| 39 | ABS / Hardcover | One item with a non-string title/ASIN/ID, non-finite or huge position, impossible date | `TypeError`/`OverflowError` aborts every run | crash loop | Values coerced or that entry skipped |
| 40 | Startup check | Reply of an odd shape (`KeyError`, `TypeError`, `AttributeError`; 31 covered only some) | Traceback, restart loop | crash loop | Any exception is "check failed" (exit 1) |
| 41 | HTTP | GET redirected to another server | `Authorization` header sent along | key leak | Only same host and port, or http to https on the host |
| 42 | Env | URL with a bad port, space or `user:pass@` | Retried as a network error every interval; password in the log | dup / leak | Configuration error that doesn't echo the value |
| 43 | Env / timezone | `TZ` with a leading or trailing space | Passes validation, libc uses UTC: wrong times, release dates off by a day | loss | Stripped value applied with `tzset()` |
| 44 | List files | `Dune = 123  # see ?id=5`; a series named `#Murder` | Pin stored under a wrong name; ignore saved as a comment. No message either way | loss | First `= number` counts; `\#` escape, used by hints and `--review` |
| 45 | Hardcover | A batch matching 100 or more editions (9 only batched) | Cut silently | loss | Full reply: batch halved and repeated |
| 46 | SQLite | Every change to a series leaves its old lookup behind | `cache.db` grows without limit | growth | Expired rows deleted after a complete run |
| 47 | File I/O | Power cut while `--review` saves a pin | `Dune = 509` from `Dune = 50902`: valid pin, wrong series | loss | `fsync` after each line |
| 48 | Clock | Host suspended during the wait | Run late by the whole suspension | missed run | Remaining time also measured on the wall clock (at most an hour late) |
| 49 | Calibre file | One title that isn't valid UTF-8 | Whole library unreadable, every run fails | crash loop | Decoded with replacement |
| 50 | Env | `CONFIG_DIR` empty, or with `?`, `#`, `%` | Current folder used; schedule unreadable, so every restart runs | dup | Default used; path quoted in the SQLite URI |
| 51 | HTTP | Error responses | Socket left open until garbage collection | leak | Closed after reading the message |

Also checked: 46 × `kill -9` at random points of a run: no torn report, `cache.db` intact, reruns continue from the cache.

Not changed:
- ABS items whose files are missing on disk (`isMissing`) count as owned: when a disk isn't mounted ABS marks everything missing, so not counting them would flood the report.
- A configuration error still ends the service, also when a list file is mid-edit; the restart policy brings it back.

## Boundary audit 4 (0.6.1)

Fourth pass. Each row was reproduced with a failing test first (`tests/test_audit4.py`).

| # | Boundary | Input / event | Before | Effect | Fix |
|---|---|---|---|---|---|
| 52 | Report / list files | Title or series with "Bearer" (`Standard Bearer`, `The Bearer of ...`) | Next word masked as a credential, also in `report.json`, notifications and the `pins.txt` line to paste | loss | Only 8+ token characters with a letter and a digit are masked by shape |
| 53 | Hardcover | Outage while part of the cache is still fresh (normal since 0.6.0 spreads expiry) | Every cached series reset "5 in a row": each uncached one ran into its retries (minutes each), then the run counted as complete and replaced the report with `[ERROR]`s | loss + dup | Failures also counted across cached series; after 5, one cheap query decides: no answer aborts, an answer goes on |
| 54 | Env / file I/O | Calibre path that isn't UTF-8; half of a surrogate pair in a title | Every run aborted by an encode error | crash loop | Path passed as bytes; such characters written as escapes |
| 55 | Notify | ntfy message over 4,096 bytes (10 long or non-Latin titles) | Sent as an attachment, or refused until dropped after 3 days | loss | Cut at a line end with a note |
| 56 | Hardcover | `book_series` missing or null (38 covered the outer lists only) | Cached as "numbers none of its books" for `CACHE_DAYS` | loss | `ApiError`: not cached |
| 57 | Notify / restart | Error page with a hexadecimal request ID (Cloudflare Ray ID) | A new failure at every restart: 33 didn't apply | dup | Whole words holding a digit ignored when comparing |
| 58 | SQLite | Lookup fails in a first run (or the first with a new source), works in the next | All its books `NEW` and notified | dup | Table `unchecked`; such a series has no `NEW` the first time it is checked |
| 59 | Clock | Clock set back after `.alive` was touched | A dead loop stays "healthy" until the clock catches up | missed failure | More than 5 minutes ahead is unhealthy; a live loop touches it again within the hour |
| 60 | HTTP | Reply that trickles or never ends | Socket timeout never fires: run hangs, or memory fills | hang / crash | 10 minutes and 256 MB per reply |
| 61 | HTTP | `Retry-After: 0` | All retries used within a second, run aborted | dup | Never shorter than the normal backoff |

Not changed: a notification sent twice after a stop between delivery and the record of it (at-least-once), and everything listed under audits 2 and 3.

### Improvements (0.6.1)

- Last good result: the expired cache row under the same key (name, pin, identifiers), so a changed match never brings back the wrong series. `finish()` keeps the rows of this run's series past `CACHE_DAYS`; other expired rows are still deleted, so the cache can't grow. The abort rules (5 in a row, all failed) are unchanged.
- Unmatched list entries: `Config.typed` keeps the names as typed per source; compared with every series of the run, ignored ones included. Book IDs would need a lookup each, so they aren't checked.

Rust: not worth it. A run spends its time waiting on Hardcover's 60 requests/minute; the image has no Python dependencies to shed. It would mean rewriting about 3,000 lines and re-proving the matching rules, to save image size and part of roughly 25 MB of idle memory.

## Security check (0.6.2)

- History (every commit and pull request branch): no real credentials, only made-up ones in tests.
- `http.error_body`: error replies were cut to 300 (notifications: 200) bytes and then masked. The start of a key at the cut matched no pattern. Now up to 4 KB are read, masked, then cut.
- Workflow actions pinned by commit; Dependabot keeps them current.

## Improvements (0.6.0)

- Retry: `RETRY` in `__main__.py` (15 min, 1 h, 4 h, each capped at the interval), then the normal interval, then the cycle starts over. Only incomplete runs: exit status 1 also means "complete, some lookups failed", and repeating that would drop its `NEW` markers. Told apart by the last run recorded in `cache.db`, which also catches a one-off run that completes during the wait.
- Cache expiry: 70-100% of `CACHE_DAYS` by a hash of key and time, not ±: `CACHE_DAYS` stays the upper limit, so `CACHE_DAYS=1` still refreshes daily. No stored field, no cache version bump.
- `report.json`: `run.Outcome` plus version and finish time; `schema` for later changes. Strings are masked before encoding, because masking the finished JSON could break its quoting. A file, not a web server.
- `WANT_FORMATS`: `find_format_gaps` in `match.py`, per copy by number and title. Hardcover IDs aren't tracked per copy, so a book owned by ID while a copy in the lacking format is unplaced is left out rather than guessed. Whether the format was ever published is not checked.

## Readable report (Dec 2026, from the first real run)
- `[GAP]` renamed `[MISSING]`; `[NEW]` became a `NEW` suffix on `[MISSING]`.
- One block per series: name, author, ABS name if cleaned, owned books, Hardcover series link; book lines carry the Hardcover book link.
- `[CHECK]` lines give the exact `PINS` / `IGNORE_SERIES` text to add.
- Folder-style ABS names cleaned before matching and merged (`William Gibson-Sprawl[1-3]` -> `Sprawl`); more trailing words ignored (Sequence, Duology, ...).
- Title equal to the series name now counts as owned (Mr. Penumbra false gap); owning the collection itself is a `[CHECK]`, not N missing (Four Past Midnight).
- Cache version 3 (series slug and author, book slug).
- `--once` / `--fresh` command-line options for one-off runs; `--fresh` deletes cache.db under the run lock. A flag rather than an env var so it cannot stay on and wipe the database on every restart.

## CI / image
- Publish: unit tests gate the image; smoke builds share the GHA cache with the multi-arch push so QEMU only runs on a cache miss; prerelease tags no longer move `latest`; semver major/minor tags.
- Dockerfile: bytecode precompiled (root filesystem is read-only, so it was recompiled every start).
- Dependabot: 7-day cooldown, grouped, `chore` prefix.

## Release 0.3.0
- `__version__` 0.3.0; publish fails unless the tag, `__version__` and a `CHANGELOG.md` section agree; the release is created from that section.
- User-Agent includes the repo URL.
- Images: provenance (`mode=max`) and SBOM attestations, keyless cosign signature.
- `ruff check` in CI (version in `requirements-dev.txt`, Dependabot pip).
- Bug/wrong-match issue form; Unraid template (`99:100`, read-only, no icon to avoid implying an official ABS app).
- Docs: ABS >= 2.26.0, large-library behavior, cosign verify, Unraid.
- `main` protected: PR required, `test` and `lint` must pass.

## Release 0.3.1
- 0.3.0 tag/release locked (immutable) without an image; cosign-installer pinned to an exact version (no floating major tag); release job skips an existing release.

## Release 0.3.2
- `RUN_ON_START` (default false): skip the restart wait. An env var is fine here, unlike `--fresh`: left on, it only costs a cached extra run per restart.

- Key check (ABS /status + /api/me, Hardcover me) at the start of every run and at loop startup; rejected key = exit 2; `--check`.
- List files (`ignore-series.txt`, `ignore-books.txt`, `pins.txt`) + env, re-read each run; `--review` interactive pass (TTY only, one-off) appending to them.
- From the second real run: merge by series_key; title cleaning with number; split-book check before lookup; near-name + same-author confidence; no wrong-author guesses; separate "no series" vs "no numbered books"; `DEBUG` raw API logging; cache version 4.

## Release 0.3.3
- Progress (block headers + log-only line every 10 quiet series, ETA from average so far).
- `redact.py`: known keys (registered at config load) + credential-named JSON fields + JWT/Bearer patterns; applied to stdout/stderr (wrapper), ApiError messages, debug, report.txt.
- From a DEBUG run: redact credential fields in debug replies (ABS /api/me token leaked in 0.3.2); skip 0-book search hits; retry name without Trilogy/Series; co-authors; downgrade name matches holding none of the identified books (`confirm`); clearer "numbers none of its books"; cache version 5.

## Risks
- Catalog errors and alternate editions cause false gaps.
- Hardcover API is beta.

## Release 0.3.4

- Hourly heartbeat while loop mode waits (`_wait` in `__main__.py`): odd part of an hour slept first, so each line shows whole hours left; target time fixed at the start of the wait.
- Health: `health.py` touches `CONFIG_DIR/.alive` (loop start, each series via `run(beat=)`, each hour of waiting); `--health` handled before TZ/config validation so a bad setting cannot make the check itself fail; 2-hour limit = 1-hour heartbeat + margin. Write errors are swallowed: a stale file is then the signal.
- `SECURITY.md`; private vulnerability reporting must be turned on by the owner (Settings → Code security).

## 0.4.0: Calibre as a second source

Decisions (owner, 2026-12-14): read Calibre's `metadata.db` (read-only mount), merge with ABS into one report.

- Sources inferred from settings: ABS if `ABS_URL` is set (then `ABS_API_KEY` required), Calibre if `CALIBRE_LIBRARY` is set (`;`-separated paths, each a library folder or its `metadata.db`). At least one required.
- `calibre_source.py`: open `file:…?mode=ro` (busy timeout); fall back to `immutable=1` when a read-only mount blocks the journal check; read everything in one transaction. Books in a series with at least one file (format-less records are often wishlists: not owned). ISBN from `identifiers` (`isbn`), ASIN from `amazon`/`asin`/`mobi-asin`; authors in link order, `, `-joined; `series_index` 1.0 → "1".
- Formats: `OwnedBook.formats` ⊆ {audio, ebook}. ABS: `numAudioFiles`/`numTracks` > 0 → audio, `ebookFormat` → ebook. Calibre: M4B/MP3/M4A/AAC/OGG/OPUS/FLAC/WAV/WMA → audio, else ebook. Display only: `have:` lines get `(audio)`/`(ebook)`/`(audio+ebook)` when the run holds more than one format. MISSING still means "in no format". Not in the cache key (matching ignores it).
- Merge: `library.merge()` by `series_key` across sources; `Series.abs_names` → `raw_names`, shown as "in your library as".
- Preflight: ABS checks only when ABS is configured; Calibre: every library opens and its series/book counts are logged; missing file → configuration error (exit 2).
- Not now: a per-format "missing audiobooks only" filter (owned Hardcover IDs aren't tracked per book), content-server API.

## Release 0.4.1

- Missing Calibre library: warning while another source is left; Calibre-only with nothing found stays exit 2.
- Source changes: `sources` table (additive, no CACHE_VERSION bump) written by `finish()`; a database with runs but no table means ABS only. Loop restart with an added source skips the wait; that run sets `first_run` so no NEW flood. No cache wipe: the lookup key already includes the owned books.
- `OwnedBook.source` ("ABS"/"Calibre"); `have:` tags per copy when the run reads more than one source.

## 0.5.0: Arch line, library totals, notifications

- `Run started` line ends with `Arch: amd64|arm64` (`platform.machine()` mapped to the Docker platform name), so shared logs say which image ran.
- Key check adds a `Libraries:` block: total items per source and per library. ABS: `GET /api/libraries/{id}/items?limit=1` → `total` (every library, podcasts and libraries outside `LIBRARIES` marked "not checked"; `limit=0` means no limit in ABS, so 1). Calibre: books with at least one file, plus the existing in-series counts. Counting is cosmetic: an ABS error there is a warning, never a failed run.
- Notifications (standard library only, no Apprise package in the image): `NTFY_URL` (+`NTFY_TOKEN`), `APPRISE_URL` (Apprise API server; `APPRISE_TARGETS` for its stateless endpoint, `APPRISE_TAG` for stateful keys), `WEBHOOK_URL` (generic JSON). Any number at once.
  - `NOTIFY_ON`: `new` (default; only when a run finds `NEW` missing books), `missing` (any missing), `always` (every complete run). `NOTIFY_ERRORS` (default true): aborted runs and rejected keys.
  - Sent after `finish()`, so only complete runs notify about books. A failed delivery is a warning: never changes the exit code or the report; not retried next run.
  - `run(outcome=)` collects missing/soon books and summary counts; message: up to 10 books with Hardcover links, rest counted.
  - Webhook URL, ntfy token and Apprise targets registered as secrets (Discord-style webhook URLs carry tokens); log names targets, never URLs.
  - `--notify-test`: one test message to every target, exit 0 all delivered, 1 any failed, 2 none configured.

## 0.7.0: new books by authors, report over HTTP

- **Authors** come from the whole library (ABS `items?limit=0&minified=1`, Calibre `authors`), not only from series: following someone means owning their books. `NEW_BY_AUTHORS=N` is the switch and the threshold in one, or every anthology would add its contributors.
- One query for 25 authors at a time (`books(where: {contributions: {author: {name: {_in: ...}}}})`), halved when the reply is full, cached like the series. An extra: its failures never fail the run.
- Books of series in the library are left out, whether or not the series part reported them: there, the user has decided about them.
- Seen books go into `gaps` with a minus sign, and row 0 says that authors were checked before. No new table and no cache version bump.
- **HTTP**: a thread in loop mode with a fixed list of two files. One-off runs in the same container must not need the port. No login, like the other report files; the docs say so.
