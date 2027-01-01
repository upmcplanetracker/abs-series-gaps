# Changelog

Release notes for each tag are taken from the matching section below.

## 0.7.1

Nothing changes in the program.

- The base image is pinned to a digest, so a new build can't pick up a changed one unnoticed. Dependabot looks for updates every week.

## 0.7.0

No setting has to change.

- **New books by authors you have** (`NEW_BY_AUTHORS=2`, off by default): also standalone books and series you don't collect, with a notification. [Details](https://github.com/upmcplanetracker/abs-series-gaps/blob/main/docs/CONFIGURATION.md#new-books-by-authors-you-have)
- **On your dashboard** (`WEB_PORT`, off by default): serves `report.json` and `report.txt`, with an example for Homepage. [Details](https://github.com/upmcplanetracker/abs-series-gaps/blob/main/docs/CONFIGURATION.md#on-a-dashboard)
- Notifications about more than one series said "2 seriess".

## 0.6.7

- Series named after their folder ("Jane Smith-Jones - Spider-Man") lose the author's
  name also when it has a hyphen. Before, the whole text was searched for on Hardcover,
  so the series could end up as `[CHECK]`.
- The examples in the docs use made-up user names.

## 0.6.6

The app works as before.

- A weekly Trivy scan of the dependencies and the image now runs on GitHub, so new vulnerabilities are noticed between releases.

## 0.6.5

Fixes:

- **Series whose titles start with a franchise name hid their missing books.** Only the part before the colon was compared, so owning *Star Wars: Heir to the Empire* counted as owning every *Star Wars: ...* in the series, and it was reported complete. With two or more owned, the series was reported as one book in parts. Subtitles are compared now. Expect new `[MISSING]` lines for series like these, marked `NEW`.
- A series named like its books (*Halo: The Flood* in *Halo*): a book without a number in your library was reported as missing although its full title matched.

Unraid: the template has `NOTIFY_ERRORS` and `APPRISE_TAG`.

## 0.6.4

Fixes:

- A Calibre book in a less common audio format, such as Audible's AAX, OGA, AIFF or MKA, counted as an ebook. Every type Audiobookshelf plays is now an audiobook here as well.

## 0.6.3

Security:

- Text from Hardcover, Audiobookshelf and Calibre is reduced to one harmless line. Anyone can edit titles on Hardcover, and one with a line break or terminal codes could fake lines of the report, clear or rewrite the terminal that shows the log, and put the same into notifications.

## 0.6.2

Security:

- An error reply that quotes a key is masked before it is shortened. Before, a key that sat right where the message was cut off could show its first characters in the log and in the failure notification.
- The GitHub Actions that build, sign and publish the image are pinned to exact commits, so a moved tag can't change what they run.

## 0.6.1

New:

- A series whose lookup fails keeps its last result in the report, below the `[ERROR]` line and with its date. Before, its missing books dropped out until a lookup worked. Applies as long as the books you own in it and its pin are unchanged.
- Entries in `pins.txt`, `ignore-series.txt`, `PINS` and `IGNORE_SERIES` that match no series in your library are listed above the summary; a typo had no effect and no message.

Fixes from a fourth pass over everything the tool reads and writes (plan.md, boundary audit 4). `cache.db` gets one more table, added in place.

- A title or series with the word "Bearer" lost its next word to the credential filter (`Standard Bearer [redacted] 50902`), in the report, in notifications and in the line to paste into `pins.txt`. If you pinned such a series from a `[CHECK]` hint, check the line.
- An outage of Hardcover is recognized when some series are still cached. Before, the run went through every other series, minutes each, then replaced the report with one full of `[ERROR]`.
- A series whose lookup failed in the very first run no longer shows (and notifies) all its missing books as `NEW` in the second.
- A long ntfy message (over 4,096 bytes) is shortened instead of turned into an attachment or refused.
- A Hardcover series that arrives without its book list is an `[ERROR]` that is retried, instead of "numbers none of its books" cached for `CACHE_DAYS`.
- A Calibre path that isn't valid UTF-8 works; before, every run failed.
- An error page with a changing request ID no longer sends a failure notification at every restart.
- The health check no longer calls a dead service healthy after the clock was set back.
- A server that keeps a reply trickling can't hang a run: 10 minutes at most per reply. `Retry-After: 0` no longer uses up all retries at once.

## 0.6.0

New:

- An incomplete run is retried after 15 minutes, 1 hour and 4 hours, then at the next interval. Before, one failed connection cost a whole `RUN_INTERVAL_HOURS`.
- `WANT_FORMATS` (`audio`, `ebook` or both) also lists books you own, but not in that format, as `[FORMAT]`. Off by default.
- `report.json` next to `report.txt`: summary numbers and books of the last complete run.
- Cached lookups expire after 70-100% of `CACHE_DAYS`, so they no longer all come due in the same run.

Fixes from a third pass over everything the tool reads and writes (plan.md, boundary audit 3).

Check before upgrading: `ABS_URL`, `NTFY_URL`, `APPRISE_URL` and `WEBHOOK_URL` with `user:password@`, an invalid port or a space are now configuration errors (they never worked). An `ABS_URL` that redirects to another server or port is refused; use the final address.

- Security: a redirect from Audiobookshelf to another server was followed with the API key attached. Redirects are now followed only on the same server, or to its `https://` side. A password in a URL could show up in the log.
- A container restarting over and over on an expired key sent a notification at every restart. The same failure is now sent at most once a day until a run completes.
- A queued notification could be dropped after 2 runs, or within minutes in a restart loop. It is now tried once per run and kept for at least 3 runs and 3 days.
- Calibre: a library locked by Calibre was read anyway, half-saved state included. It now waits, then fails the run, as documented. The same goes for a write Calibre never finished.
- Calibre: a library that was read before and is suddenly not there (mount not ready) fails the run, instead of reporting every book only it has as `[MISSING] NEW`.
- A Hardcover reply without the requested data, or a failed search, is an `[ERROR]` that is retried, instead of "no series by this name" cached for `CACHE_DAYS`.
- Damage inside `cache.db` is found at the start and repaired, instead of aborting every run at the same place.
- One malformed book, title, number or reply costs that entry, not every run; the restart check can't crash the service.
- `TZ` with a stray space (kept by env files) silently meant UTC.
- `pins.txt`: a note containing `=` made the pin apply to nothing. A series name starting with `#` can be listed as `\#Name`; `--review` and the `[CHECK]` hints write it that way.
- Identifier lookups that fill Hardcover's row limit are split and repeated instead of being cut.
- Expired lookups are removed from `cache.db`, which only ever grew.
- Time the host spends suspended counts towards the interval.

## 0.5.3

The image build scans for HIGH and CRITICAL vulnerabilities with Trivy before publishing. A false positive from the setuptools version listed in pip's vendor file (CVE-2025-47273) is ignored in `.trivyignore`; the image installs no setuptools. No code changes.

## 0.5.1

Fixes from a second pass over everything the tool reads and writes (plan.md, boundary audit 2).

- Notifications are queued in `cache.db` together with the run that produced them and removed once delivered. A container stopped right after a run, or a target that was down, no longer loses the message: it is sent at the start of the next run (up to 3 runs).
- A notification or Hardcover request answered with a redirect is reported as a failure instead of being re-sent as an empty `GET` that looked delivered (common with an `http://` ntfy URL behind a proxy that redirects to `https://`).
- `--review` asks its questions after releasing the run lock, so leaving a prompt open no longer makes the service skip its scheduled run. A list file it can't read or write stops the review with the reason instead of reporting the completed run as aborted.
- A run that finds no series at all keeps the previous `report.txt` instead of replacing it with an empty one.
- `cache.db` locked by another program is a failed run, retried next interval, instead of a configuration error that stopped the service.
- Hardcover books without an integer ID are skipped (they could be recorded under a wrong ID), and release dates that aren't `YYYY-MM-DD` count as no date instead of failing that series on every run.
- A key with a line break or non-ASCII character is a configuration error naming the setting, instead of a network error retried every interval; a byte-order mark in a `*_FILE` is ignored.
- The restart check no longer crashes the service on an unexpected value from a source, and a non-numeric Calibre series index is ignored.
- Runs recorded while the clock was ahead no longer make every restart run at once.

## 0.5.0

- Notifications: ntfy (`NTFY_URL`, optional `NTFY_TOKEN`), an Apprise API server (`APPRISE_URL`; `APPRISE_TARGETS` for its stateless endpoint, `APPRISE_TAG` for a saved config) and a generic JSON webhook (`WEBHOOK_URL`). Any of them, or all at once. `NOTIFY_ON=new` (default) sends a message when a run finds `NEW` missing books; `missing` whenever anything is missing; `always` after every complete run. Aborted runs and rejected keys are sent too unless `NOTIFY_ERRORS=false`. A failed delivery is a warning in the log and never fails the run. `--notify-test` sends a test message.
- The `Run started` line shows the image architecture: `(abs-series-gaps 0.5.0, Arch: amd64)`.
- The key check lists how big each library is: `Libraries: 1,646 items (Audiobookshelf 1,234, Calibre 412)`, then one line per Audiobookshelf library (podcast libraries and libraries left out by `LIBRARIES` are marked "not checked") and per Calibre library (all books with a file, and how many are in a series).

## 0.4.2

- `have:` lines tag the source and format once when every title in the series is the same kind (`have (ABS audio): ...`) instead of after each title; mixed series still tag each title.

## 0.4.1

- A Calibre library with no `metadata.db` (wrong mount or path) is skipped with a warning instead of stopping the service, as long as Audiobookshelf or another library is left. Calibre only with nothing found is still a configuration error.
- Adding a source (Calibre to an ABS setup, or the reverse): each complete run records the sources it read. After a restart with a new source, loop mode runs at once instead of waiting for the schedule, and that run shows no `NEW` markers (`First run with Calibre /calibre`). Older cache files count as ABS only. No cache reset needed: series whose books changed are looked up again anyway.
- After reading Audiobookshelf the log says how much it found (`Audiobookshelf: 287 books in 21 series`); with both sources also `Both sources merged: N series to check`.
- With both sources, the `have:` line shows where each copy is: `#2 Idoru (ABS audio + Calibre ebook)`.

## 0.4.0

- Calibre: set `CALIBRE_LIBRARY` to a Calibre library folder mounted read-only (`/calibre`). Its `metadata.db` is read directly; Calibre doesn't need to run. Use Audiobookshelf, Calibre or both: series are merged by name into one report, and a book counts as owned if it is in either. Calibre's ISBNs and Amazon IDs are used for matching. Books with no file (wishlist entries) don't count.
- `ABS_URL` and `ABS_API_KEY` are only required when Calibre isn't set.
- When the library holds both audiobooks and ebooks, the `have:` line tags each title `(audio)`, `(ebook)` or `(audio+ebook)`. A book owned in either format is never `[MISSING]`.
- The key check logs each Calibre library (`Calibre library /calibre: 412 books in 96 series`); a missing `metadata.db` is a configuration error.
- "in ABS as" is now "in your library as".

## 0.3.4

- Loop mode logs a line every hour while it waits: `Waiting: next run in 23 hours, at 2026-12-15 15:31 EST`. A quiet log no longer looks like a hung container.
- Health check: the loop touches `CONFIG_DIR/.alive` at start, before each series and before each hour of waiting. `--health` exits 1 when that file is more than 2 hours old. The image `HEALTHCHECK`, the Quadlet (`HealthCmd=`) and both compose files use it, so Docker, Podman, Unraid and monitors show a hung or dead loop as unhealthy.
- `SECURITY.md`: how to report a vulnerability privately.
- The `Run started` line shows the version, so shared logs say which release they came from.

## 0.3.3

Upgrading: the first run looks every series up on Hardcover again (matching changed).

- Progress: each series block shows `[12/287 · 0:41 elapsed · ETA 15:31, 9 min left]`; every 10 series without anything to report, a progress line goes to the log (not to `report.txt`).
- Security: `DEBUG` printed the Audiobookshelf user token contained in the `/api/me` reply. All output is now redacted: the configured `ABS_API_KEY` and `HARDCOVER_TOKEN` values wherever they appear, JSON fields named like credentials, anything shaped like a JWT or a `Bearer` value. This covers the log (stdout and stderr, tracebacks included), API error messages, debug output and `report.txt`. If you shared a 0.3.2 debug log, regenerate that token in Audiobookshelf.
- Search results with no books (empty duplicates such as "Bridge Trilogy" by William Gibson) are skipped, and a name ending in Trilogy/Series/... is also looked up without it ("Bridge").
- Co-authors count when comparing authors ("Brian Herbert, Kevin J. Anderson").
- A series found by name that contains none of your books Hardcover could identify is reported for review, suggesting the series those books are in ("The Dune Sequence").
- "No numbered books" checks say gaps can't be checked and how to hide them.

## 0.3.2

Upgrading: the first run looks every series up on Hardcover again (matching changed).

- `RUN_ON_START=true` runs as soon as the container starts, instead of waiting for the rest of the interval since the last complete run. Default `false`.
- Every run starts with a key check (Audiobookshelf version, user, Hardcover user) before reading the library; a rejected or expired key is a configuration error (exit 2) naming the setting to fix. In loop mode the keys are also checked at startup, not only when the next run is due. `--check` tests the URL and both keys without a run.
- `DEBUG=true` logs every API request and raw reply (shortened, never the keys).
- ABS series that differ only by words like "Trilogy" or "Series" are merged (`Sprawl` and `Sprawl Trilogy Series`).
- Folder-style titles are cleaned and their number used when ABS has none (`Bridge, Book 2 - Idoru` is #2 *Idoru*).
- A series whose items all share one title (a book split into parts, or a narrator in the title field) is reported as such without a Hardcover lookup; repeated titles show once with `×N`.
- A Hardcover series with the same author and a name containing yours (or contained in it) is a confident match (`Juveniles` / `Heinlein's Juveniles`).
- Guesses by a different author are no longer offered (`Golden State` by Ben H. Winters is not Mary Connealy's *Golden State Treasure*).
- List files in the config folder: `ignore-series.txt`, `ignore-books.txt`, `pins.txt`, one entry per line (no quoting or `;`), read every run. Environment variables still work and are combined.
- `--review`: after a run, go through each `[CHECK]` and pin, enter another ID, ignore or skip; answers are saved to the list files.
- `[CHECK]` hints name the line to add to the list files.
- `[CHECK]` now separates "no series by this name and author" from "matched series has no numbered books".

## 0.3.1

Same features as 0.3.0, which has no image: its publish run failed while signing, and its release cannot be changed.

- Fixed: image signing step referred to a cosign installer version that does not exist.
- The release job leaves a release made by hand in place instead of failing.

## 0.3.0

Upgrading: the first run looks every series up on Hardcover again (cache format changed). Tag names changed: `[GAP]` is now `[MISSING]`, and `[NEW]` is a `NEW` suffix on that line.

- Readable report: one block per series with author, the books you have, the Hardcover series link, and the Hardcover book link on every `[MISSING]` and `[SOON]` line.
- `[CHECK]` lines say exactly what to add to `PINS` or `IGNORE_SERIES`.
- Folder-style ABS series names are cleaned and merged before matching (`William Gibson-Sprawl[1-3]` becomes `Sprawl`); `PINS` and `IGNORE_SERIES` accept either name.
- Trailing words such as Series, Trilogy and Sequence are ignored when comparing names.
- Fixed: a book titled like its series was reported missing; owning a collection (e.g. *Four Past Midnight*) listed every part as missing.
- `--once` runs one pass now; `--fresh` deletes the cache and runs once.
- User-Agent names the project and links to it.
- Images are signed with cosign and carry provenance and SBOM attestations.
- Docs: minimum Audiobookshelf version, large-library behavior, Unraid template.

## 0.2.0

- Every external boundary hardened: no silent data loss, crash or duplicate work from bad responses, dropped connections, expired Hardcover keys, a corrupt cache, clock changes, restarts or two runs at once.
- After a restart, loop mode waits for the rest of its interval instead of running again.
- `report.txt` is replaced only by a complete run.
- Settings come only from environment variables; Docker and Podman compose files; Quadlet unit; runs as `1000:1000`; local time in logs.
- CI: tests gate publishing; images build only on new tags.

## 0.1.0

- First release: lists books missing from Audiobookshelf series using Hardcover, once or on an interval; `amd64` and `arm64` images.
