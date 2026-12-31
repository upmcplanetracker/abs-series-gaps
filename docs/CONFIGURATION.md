# Configuration

Images are published for `linux/amd64` and `linux/arm64`, signed with cosign, with provenance and SBOM attestations.

## Requirements

- Audiobookshelf **2.26.0** or later (API keys were added in 2.26.0), and/or a [Calibre](#calibre) library folder.
- A Hardcover account and API key (free).

Verify an image (optional):

```bash
cosign verify ghcr.io/upmcplanetracker/abs-series-gaps:latest \
  --certificate-identity-regexp '^https://github.com/upmcplanetracker/abs-series-gaps/' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

## Tokens

- **Audiobookshelf:** Settings > API Keys. Create the key for a non-admin user that can see your book libraries.
- **Hardcover:** account settings > API. New key with the `read:catalog` scope. If a run aborts with `insufficient_scope`, add the scope named in the error. Keys expire.

Install: [Docker](DOCKER.md), [Podman](PODMAN.md) or [Unraid](UNRAID.md).

## User

The container runs as `1000:1000`, not root. Named volumes work as is. A host directory mounted on `/config` must be writable by UID 1000 (Docker: `sudo chown 1000:1000 DIR`; the Quadlet unit maps it to your own user).

## Environment

Everything is set by environment variables. Compose reads them from `.env` ([.env.example](../.env.example)); Quadlet from `Environment=` and `Secret=` lines.

| Variable | Default | Meaning |
|---|---|---|
| `ABS_URL` | required without Calibre | Audiobookshelf base URL, starting with `http://` or `https://`; no `user:password@`. A redirect to another server is refused (it would get your key): use the address it names |
| `ABS_API_KEY` or `ABS_API_KEY_FILE` | required with `ABS_URL` | ABS API key |
| `CALIBRE_LIBRARY` | none | Calibre library folder(s) inside the container, `;` separated, e.g. `/calibre` ([Calibre](#calibre)) |
| `HARDCOVER_TOKEN` or `HARDCOVER_TOKEN_FILE` | required | Hardcover API key |
| `RUN_INTERVAL_HOURS` | `0` | `0` runs once; `N` (up to `8760`) repeats `N` hours after each complete run; an incomplete run is retried sooner ([Failures](#failures-and-restarts)) |
| `RUN_ON_START` | `false` | `true` runs at every container start instead of resuming the schedule (see below) |
| `DEBUG` | `false` | `true` logs every API request and raw reply to stderr (shortened; credential fields are redacted) |
| `TZ` | `UTC` | IANA name such as `America/New_York`; used for log times and release dates |
| `LIBRARIES` | all | ABS book library names, `;` separated |
| `IGNORE_SERIES` | none | Series names, `;` separated; or [`ignore-series.txt`](#lists) |
| `IGNORE_BOOKS` | none | Hardcover book IDs, `;` or `,` separated; or [`ignore-books.txt`](#lists) |
| `PINS` | none | `Series name=ID;Other series=ID`; or [`pins.txt`](#lists) |
| `INCLUDE_FRACTIONAL` | `false` | Prequels (#0) and novellas (#1.5) |
| `INCLUDE_UPCOMING` | `true` | `[SOON]` lines |
| `WANT_FORMATS` | none | `audio`, `ebook` or both: also list books you own, but not in that format ([Formats](#formats)) |
| `NEW_BY_AUTHORS` | `0` | `N`: also list new books by every author you have at least `N` titles of; `0` is off ([New books by authors](#new-books-by-authors-you-have)) |
| `IGNORE_AUTHORS` | none | Author names for `NEW_BY_AUTHORS` to leave out, `;` separated; or [`ignore-authors.txt`](#lists) |
| `CACHE_DAYS` | `7` | Longest time a Hardcover result is reused; each expires after 70-100% of it, so they don't all come due in one run |
| `NTFY_URL` | none | ntfy topic URL, e.g. `https://ntfy.sh/my-books` ([Notifications](#notifications)) |
| `NTFY_TOKEN` or `NTFY_TOKEN_FILE` | none | ntfy access token, for a protected topic |
| `APPRISE_URL` | none | Apprise API endpoint: `http://apprise:8000/notify/KEY` (saved config) or `http://apprise:8000/notify` with `APPRISE_TARGETS` |
| `APPRISE_TARGETS` or `APPRISE_TARGETS_FILE` | none | Apprise URLs for the stateless endpoint, space or comma separated |
| `APPRISE_TAG` | none | Tag(s) to notify in a saved Apprise config |
| `WEBHOOK_URL` or `WEBHOOK_URL_FILE` | none | Any URL that takes a JSON `POST` |
| `NOTIFY_ON` | `new` | `new`: only when a run finds `NEW` books; `missing`: whenever anything is missing; `always`: every complete run |
| `NOTIFY_ERRORS` | `true` | Also notify when a run is aborted or a key is rejected |
| `WEB_PORT` | none | Serve `report.json` and `report.txt` on this port (1024 or higher), for [Homepage](#on-a-dashboard) and scripts. No login. Only in loop mode |
| `CONFIG_DIR` | `/config` | Holds `cache.db`, `report.txt`, `report.json`, the lists, the run lock `.lock` and `.failures` (failures already notified); must be local disk (file locks) |

In a Quadlet unit, quote the whole assignment if it has spaces: `Environment="PINS=Some Series=123"`. For more than a few entries, use the list files below.

## Notifications

Optional. Set one or more targets; each complete run then sends one message, as `NOTIFY_ON` says. With the default `new`, you hear only about books that appeared since the last run (the same ones marked `NEW` in the report, with `NEW_BY_AUTHORS` also those by your authors); the first run, and the first run with a new source, mark nothing `NEW`, so they stay quiet.

```text
abs-series-gaps: 2 new missing books in 2 series
Sprawl · #3 Mona Lisa Overdrive (1988-10-01)
https://hardcover.app/books/mona-lisa-overdrive
A Court of Thorns and Roses · #6 A Court of Splintered Harmony (2026-05-05)
https://hardcover.app/books/...

Summary: 287 series, 241 complete, 14 missing books in 9 series, ...
```

Up to 10 books are listed with their Hardcover links; the rest are counted ("and 4 more in report.txt"). For ntfy the message is cut to its 4,096-byte limit.

| Target | Setting | Notes |
|---|---|---|
| ntfy | `NTFY_URL=https://ntfy.sh/my-books` | Self-hosted too (`http://ntfy:80/books`). Protected topic: `NTFY_TOKEN=tk_...`. Failures are sent with high priority. |
| Apprise | `APPRISE_URL=http://apprise:8000/notify/abs` | Needs an [Apprise API](https://github.com/caronc/apprise-api) container; reaches everything Apprise supports (Discord, Telegram, Pushover, Gotify, email, ...). Use a saved config key, optionally `APPRISE_TAG`, or `APPRISE_URL=http://apprise:8000/notify` plus `APPRISE_TARGETS=discord://...`. |
| Webhook | `WEBHOOK_URL=https://...` | JSON `POST`: `source`, `version`, `event` (`new`, `missing`, `complete`, `error`, `test`), `title`, `message`, `summary` (counts) and `books` (each with `kind` `missing`/`soon`/`format`/`author`, `new`, `series`, `author`, `position`, `title`, `release_date`, `hardcover_id`, `url`). Home Assistant, n8n, Node-RED. |

- Errors: an aborted run or a rejected key sends `abs-series-gaps: run failed` with the reason, unless `NOTIFY_ERRORS=false`. The same failure is sent at most once a day until a run completes, so a container that restarts over and over on an expired key doesn't send a message each time.
- A target that can't be reached is retried twice, then logged as a warning (`warning: ntfy notification failed: HTTP 403`). It never fails the run or changes the report. The message stays queued in `cache.db` and is tried once at the start of each later run; it is dropped after at least 3 runs and 3 days.
- A run's message is queued in the same step that records its `NEW` books, so stopping the container before it goes out doesn't lose it: it is sent at the next run. At worst a message arrives twice. `--fresh` drops queued messages.
- A target URL that redirects (an `http://` URL whose proxy sends it to `https://`) is a failure, not followed: the warning names where it points, use that URL. Following it would turn the message into an empty `GET` that looks delivered.
- `NTFY_TOKEN`, `APPRISE_TARGETS` and `WEBHOOK_URL` (Discord-style webhook URLs hold a token) are treated like API keys: masked in all output. The log names the target, not its URL (`Notified: ntfy, webhook (new)`).
- Test the setup: `podman exec systemd-abs-series-gaps python -m abs_series_gaps --notify-test` (or `docker compose run --rm abs-series-gaps --notify-test`). Exit 0 all delivered, 1 any failed, 2 none configured.
- The container must reach the target: same network as your ntfy/Apprise container, or a URL it can resolve.

## Calibre

Calibre libraries are read straight from their `metadata.db`; Calibre doesn't need to be running and its content server isn't used. Mount the library folder read-only and point `CALIBRE_LIBRARY` at it:

```text
Volume=/path/to/Calibre Library:/calibre:ro      # Quadlet
- /path/to/Calibre Library:/calibre:ro           # compose
CALIBRE_LIBRARY=/calibre
```

- Use Audiobookshelf, Calibre or both. With both, series are merged by name into one report: a book counts as owned if it is in either, and `have:` shows where each copy is.
- Adding a source later: after the restart, loop mode runs at once instead of waiting for the schedule (`New source since the last run (Calibre /calibre): running now`). That run shows no `NEW` markers, so a whole new library isn't flagged as new; later runs mark new gaps as usual. Series that didn't change are still served from the cache.
- Only books with at least one file count; a record with no file (often a wishlist entry) is not owned.
- ISBNs and Amazon IDs from Calibre's identifiers are used for matching, which helps a lot; series number comes from the series index.
- The folder must be readable by the container user (UID 1000, Unraid 99). Several libraries: `CALIBRE_LIBRARY=/calibre;/calibre2` with one mount each.
- A library with no `metadata.db` (wrong mount or path) is skipped with a warning while another source is left; with nothing left to read it is a configuration error (exit 2). The mount target and `CALIBRE_LIBRARY` must be the same path.
- A library that the last complete run did read, but that has no `metadata.db` now (usually not mounted yet), fails the run instead: the old report stays, rather than listing every book only Calibre has as `[MISSING] NEW`. If the library is gone for good, remove it from `CALIBRE_LIBRARY`.
- The file is never written. If Calibre is saving at that moment, the read waits up to 10 seconds; a run that still can't read it fails and is retried. So does one that finds a write Calibre never finished (`metadata.db-journal`); open the library in Calibre once to repair it.

## Lists

Ignores and pins can also live in plain text files in the config folder (`/config`; with the Quadlet unit, `~/abs-series-gaps/`). One entry per line, no quoting; spaces, commas and quotes in names are fine; lines starting with `#` are comments (write a series named `#Murder` as `\#Murder`; `[CHECK]` hints and `--review` do that for you). They are read at the start of every run, so edits need no restart, and are combined with the environment variables (for a pin in both, the file wins).

| File | Line format | Example |
|---|---|---|
| `ignore-series.txt` | Series name (cleaned or as in your library) | `Golden State` |
| `ignore-books.txt` | Hardcover book ID, optional `# note` | `430559  # A Court of Splintered Harmony` |
| `pins.txt` | `Series name = Hardcover series ID`, optional `# note` | `DUNE: The Schools of Dune Trilogy = 50902` |
| `ignore-authors.txt` | Author name, for `NEW_BY_AUTHORS` | `James Patterson` |

Every `[CHECK]` prints the exact line to add. `--review` adds them for you.

Series names in the lists (and in `PINS` and `IGNORE_SERIES`) that match no series of the run are named above the summary: `warning: pins.txt: no such series in your library: "Dnue"`. Usually a typo, a series that was renamed, or one in a library left out by `LIBRARIES`. Book IDs aren't checked.

## Review

`--review` does one run, then goes through each `[CHECK]` and asks:

```text
[3/13] Juveniles · Robert A. Heinlein
   have: Between Planets, Citizen of the Galaxy, Farmer in the Sky, Have Space Suit—Will Travel (+9 more)
   [CHECK]   unsure match: Hardcover "Heinlein's Juveniles" by Robert A. Heinlein  https://hardcover.app/series/heinleins-juveniles
   (P)in to 75924, (E)nter a Hardcover series ID, (I)gnore series, (S)kip, (Q)uit [S]:
```

- **P** adds the suggested pin to `pins.txt`, **I** adds the series to `ignore-series.txt`, Enter skips, **Q** (or Ctrl+C) stops; what was saved stays.
- **E** takes a Hardcover series ID (the number from a series page's `[CHECK]` line or from the site), shows its name, author and book count, and pins it after you confirm.
- Choices apply from the next run (`--once` to see them now). It needs a terminal: use `-it` with `exec`/`run`.

| Setup | Command |
|---|---|
| Quadlet | `podman exec -it systemd-abs-series-gaps python -m abs_series_gaps --review` |
| Docker Compose | `docker compose run --rm abs-series-gaps --review` |
| Podman Compose | `podman compose -f podman-compose.yaml run --rm abs-series-gaps --review` |
| Unraid | `docker exec -it abs-series-gaps python -m abs_series_gaps --review` |

With a named volume (the compose files), `--review` is also the easy way to edit the lists, since the files are inside the volume.

Hardcover results are cached for `CACHE_DAYS`, so frequent runs see ABS changes quickly but new releases only after the cache expires.

`RUN_INTERVAL_HOURS=0` is for `run --rm` and Quadlet `Type=oneshot` only. With `up -d` the restart policy starts the finished container again, so it runs over and over.

## Report

Each run is stamped with local date, time and zone at start and finish; loop mode also logs the next run time, and while it waits it logs a line every hour (`Waiting: next run in 23 hours, at 2026-12-15 15:31 EST`) so the log shows the container is still alive. Each series block header shows progress (`[12/287 · 0:41 elapsed · ETA 15:31, 9 min left]`), and every 10 series with nothing to report a `-- 20/287 · ...` line goes to the log (not to `report.txt`). The ETA settles once uncached series start; cached ones are almost instant. Series with something to report get a block: name and author, the library's own name for it if it was cleaned up, the books you have, the Hardcover series link, then one line per finding. Fully owned series are only counted in the summary.

When the library holds both audiobooks and ebooks, or both Audiobookshelf and Calibre are read, the `have:` line says what you have and where. If every title in the series is the same kind it says so once: `have (ABS audio): #1 ..., #2 ...`. Otherwise each title is tagged: `#1 Virtual Light (Calibre ebook), #2 Idoru (ABS audio + Calibre ebook)`. A book you own in either format or source is never `[MISSING]`. With one format and one source, the tags are left out.

| Tag | Meaning |
|---|---|
| `[MISSING]` | Released and not in your library; `NEW` at the end = first seen this run |
| `[SOON]` | Has a future release date |
| `[CHECK]` | Needs you; the next line says what to add to `pins.txt` or `ignore-series.txt` (or use `--review`). Kinds: unsure match; no series by this name and author (often a standalone book that ABS has as a series); matched series has no numbered books; you own the collection itself; all items share one title, apart from "Part 1" and the like (one book in parts, or a narrator in the title field) |
| `[FORMAT]` | You own it, but not in a format named in `WANT_FORMATS` ([Formats](#formats)) |
| `[AUTHOR]` | New or announced, by an author you have ([New books by authors](#new-books-by-authors-you-have)) |
| `[ERROR]` | Lookup failed for this series. If an earlier result is cached, its findings follow with the date they are from; the series counts as failed, not complete. Not after you changed its books or its pin: then the old match may be wrong |

`[MISSING]` and `[SOON]` lines end with the book's Hardcover page; the `[number]` before it is the ID for `ignore-books.txt`.

Exit code: 0 ok, 1 incomplete or skipped run, 2 bad configuration, rejected key or unknown option. With [notifications](#notifications) set, a complete run can also send a message.

### Formats

A book you own in any format is never `[MISSING]`. To also see which ones you lack as an audiobook, set `WANT_FORMATS=audio` (or `ebook`, or `audio;ebook` for both):

```text
   [FORMAT]  #2 Idoru (1996-09-01) [430561]  no audio, have ebook  https://hardcover.app/books/idoru
```

- It covers every series, also those you only collect in the other format. Hide single books with `ignore-books.txt` or whole series with `ignore-series.txt`.
- It doesn't check that the book was ever published in that format.
- A copy is recognized by its number or title. One that fits neither may be the copy in question, so then nothing is reported.
- A series that only lacks formats still counts as complete. `[FORMAT]` books never cause a notification and are never `NEW`.

### New books by authors you have

Series only tell you about the next book in a series. With `NEW_BY_AUTHORS=2`, the end of the report also lists new books by every author you have at least two titles of, anywhere in the library:

```text
== New by authors you have   (143 with at least 2 titles; last 180 days and announced)
   [AUTHOR]  A Standalone Book · Ann Author (2026-11-03) [812345]  NEW  https://hardcover.app/books/...
   [AUTHOR]  First of Another Series (Another Series #1) · Ann Author (2027-02-10) [812346]  https://hardcover.app/books/...
```

- Released in the last 180 days, or announced (not with `INCLUDE_UPCOMING=false`).
- Not listed: books you have, books already reported above, and books of any series in your library or on your ignore list.
- Hide a book with `ignore-books.txt`, an author with `ignore-authors.txt`.
- `NEW` marks a book the first time it is seen, and [notifications](#notifications) name it with the new missing books. The first run with this setting marks nothing. Lowering the number later adds authors, and their books do count as `NEW` once.
- Authors are found by name. `J.K.` and `J. K.` are both tried; a pen name or another spelling isn't.
- Costs one request to Hardcover per 25 authors, every `CACHE_DAYS`. If it fails, the report says so and the rest of the run isn't affected.

### report.json

The findings of the last complete run, for dashboards and scripts. Replaced together with `report.txt`:

```json
{
  "schema": 1,
  "version": "0.7.0",
  "finished": "2026-12-22T08:06:01-05:00",
  "summary": {"series": 287, "complete": 241, "missing": 14, "series_with_missing": 9, "soon": 5,
              "lacking_format": 0, "review": 6, "failed": 0, "by_authors": 2},
  "books": [{"kind": "missing", "new": true, "series": "Sprawl", "author": "William Gibson", "position": 3.0,
             "title": "Mona Lisa Overdrive", "release_date": "1988-10-01", "hardcover_id": 3,
             "url": "https://hardcover.app/books/mona-lisa-overdrive"}]
}
```

- `kind` is `missing`, `soon`, `format` or `author`; `format` books also have `have` and `lacking` lists. For `author` books, `series` and `position` can be empty and `null`.
- Check `finished` for freshness: a failed run leaves the file as it was.

### On a dashboard

`WEB_PORT=8765` serves `/report.json` and `/report.txt`, and nothing else from the config folder. There is no login: whoever reaches the port can read which books you have series of. The keys are never in there.

A dashboard in the same container network needs no published port. For [Homepage](https://gethomepage.dev/widgets/services/customapi/), in `services.yaml`:

```yaml
- Missing books:
    icon: mdi-book-search
    widget:
      type: customapi
      url: http://systemd-abs-series-gaps:8765/report.json   # the container's name
      refreshInterval: 600000
      mappings:
        - field: summary.missing
          label: Missing
          format: number
        - field: summary.soon
          label: Coming soon
          format: number
        - field: summary.by_authors   # with NEW_BY_AUTHORS
          label: By authors
          format: number
        - field: finished
          label: Checked
          format: relativeDate
```

Or the books themselves:

```yaml
      display: dynamic-list
      mappings:
        items: books
        name: title
        label: series
        limit: 10
        target: "{url}"
```

From elsewhere, publish the port: `PublishPort=8765:8765` in the Quadlet, `ports: ["8765:8765"]` in Compose. Before the first complete run the answer is 404.

## Key check

Every run starts by checking each source and Hardcover, before reading the library:

```text
Run started 2026-12-15 11:20 EST (abs-series-gaps 0.7.0, Arch: amd64)
Audiobookshelf 2.33.1 at http://audiobookshelf:13378: key OK (user abs-gaps)
Hardcover: key OK (user jane)
Libraries: 1,709 items (Audiobookshelf 1,297, Calibre 412)
   Audiobookshelf / Audiobooks: 1,234 items
   Audiobookshelf / Ebooks: 56 items
   Audiobookshelf / Podcasts: 7 items (podcast library, not checked)
   Calibre /calibre: 412 books (380 in 96 series)
Audiobookshelf: 287 books in 21 series
Both sources merged: 112 series to check
```

- `Arch:` is the image's platform (`amd64` or `arm64`); include the first lines when reporting a problem.
- `Libraries:` is the size of each library: every item, in a series or not. Podcast libraries and book libraries left out by `LIBRARIES` are listed but marked "not checked". A Calibre book counts if it has at least one file. If Audiobookshelf won't give the counts, a warning replaces them; the run goes on. The same Calibre library added to Audiobookshelf is counted in both.
- `Audiobookshelf: 287 books in 21 series` comes after the check, once the library has been read: only books that belong to a series are read.

- A rejected, expired or under-scoped key stops with a configuration error (exit 2) that names the setting. A `CALIBRE_LIBRARY` with no `metadata.db` only warns, unless it was the only source. In loop mode that ends the service, so it shows up in `systemctl`/`docker ps` instead of failing quietly every day.
- An unreachable service is a normal failed run (exit 1), retried after 15 minutes; the message says to check `ABS_URL` and the port.
- After a restart, loop mode checks the keys at once, even when the next run is hours away.
- Audiobookshelf older than 2.26.0 gets a warning.
- `--check` runs only this test, without a run or touching the cache: `podman exec systemd-abs-series-gaps python -m abs_series_gaps --check` (exit 0 ok, 1 unreachable, 2 key rejected).

## Health check

The loop touches `.alive` in the config folder when it starts, before each series and before each hour of waiting. `python -m abs_series_gaps --health` exits `0` if that happened in the last 2 hours and `1` if not, so a hung or dead loop is reported as unhealthy, not just "running".

- The image has a `HEALTHCHECK` (every 5 minutes) for Docker and Unraid; the Quadlet (`HealthCmd=`) and both compose files set the same check.
- Status: `docker ps` / `podman ps` (`healthy` / `unhealthy`), or `podman healthcheck run systemd-abs-series-gaps`. (Without `ContainerName=`, Quadlet names the container `systemd-abs-series-gaps`.)
- To restart an unhealthy container automatically, uncomment `HealthOnFailure=kill` in the Quadlet; `Restart=on-failure` then starts it again.
- Right after the container starts there is no `.alive` yet; the 2-minute start period covers that. It also stays unhealthy if the config folder is not writable, which breaks runs anyway.

## Failures and restarts

- `report.txt` is replaced, and missing books are recorded for `NEW`, only after a complete run. A run is not complete if it was stopped, Hardcover rejected the key (expired, missing scope) or hit its quota, 5 lookups in a row failed (series served from the cache don't count; if some are in between, Hardcover is asked once more whether it answers at all), or every lookup failed. Then the old report stays and loop mode tries again after 15 minutes, 1 hour and 4 hours (never later than the interval), then at the next interval. A complete run in which some lookups failed is not repeated early. If a one-off run completes while a retry is waiting, the interval counts from that run.
- Each finished lookup is cached at once, so a retry continues where the last run stopped.
- After a restart (reboot, image update, `.env` change) loop mode does not run at once: it waits for the rest of the interval since the last complete run and logs when that is. To see a change now, do a one-shot run, or set `RUN_ON_START=true` to run at every start. That is safe to leave on: a restart then costs one extra run, mostly served from the cache.
- Only one run at a time uses `CONFIG_DIR`. A one-shot run started while the service is in the middle of a run is skipped (exit 1); while the service is waiting, it runs normally. `--review` asks its questions after its run has released the lock, so an open prompt never makes the service skip a run.
- A run that finds no series at all (often the API key's user can't see the book libraries) is not complete: the old report stays and nothing is recorded.
- `cache.db` locked by another program (an open `sqlite3` shell, a backup tool) is a failed run, retried after 15 minutes; it doesn't stop the service.
- A key with a line break or non-ASCII character (a second line in a `*_FILE`, a stray character from copying) is a configuration error naming the setting. A byte-order mark at the start of a `*_FILE` is ignored.
- A damaged `cache.db` is renamed to `cache.db.corrupt-<time>` and a new one is started (queued notifications in it are lost); the next run is treated as a first run, so it shows no `NEW`.
- An upgrade that changes the cache format clears cached lookups once; seen gaps are kept.

## Debugging

`DEBUG=true` logs each request (method, URL, GraphQL query and variables) and the raw reply, cut at 4,000 characters. Credentials are replaced with `[redacted]` in everything the program writes (log, tracebacks, error messages, debug output, `report.txt`): your `ABS_API_KEY` and `HARDCOVER_TOKEN` wherever they appear, JSON fields named like credentials (such as the user token in Audiobookshelf's `/api/me`), and anything shaped like a JWT or a `Bearer` token (8 or more characters with letters and digits). Still read a log before posting it publicly. Cached lookups are not repeated, so to see the replies for every series, combine it with a one-off fresh run:

```bash
podman exec -e DEBUG=true systemd-abs-series-gaps python -m abs_series_gaps --fresh 2>&1 | tee debug.log
```

## Starting over

`--fresh` deletes `cache.db` (cached Hardcover lookups and the record of books already reported as missing), then does one run. It is a command-line option, not a setting, so it never stays on: the service keeps its schedule and its next run is a normal one.

| Setup | Command |
|---|---|
| Quadlet | `podman exec systemd-abs-series-gaps python -m abs_series_gaps --fresh` |
| Docker Compose | `docker compose run --rm abs-series-gaps --fresh` |
| Podman Compose | `podman compose -f podman-compose.yaml run --rm abs-series-gaps --fresh` |

- After it, nothing is marked `NEW` until the following run, as on a first run.
- It is skipped (exit 1) if the service is in the middle of a run; try again when it finishes.
- Not needed after changing pins, ignores or ABS metadata: affected series are looked up again by themselves. Use it after Hardcover fixes a catalog entry you were waiting on (instead of waiting `CACHE_DAYS`), or to clear the `NEW` history.
- `--once` runs one pass now without deleting anything.

## Matching

- Folder-style ABS series names are cleaned first: `William Gibson-Sprawl[1-3]` becomes `Sprawl`, `Robert A. Heinlein-Juveniles-#6-The Rolling Stones` becomes `Juveniles`, `Harry Potter (Full-Cast Editions)` becomes `Harry Potter`. ABS series that clean to the same name are merged. Calibre series names are cleaned the same way, and series from both sources that clean to the same name are merged. `PINS` and `IGNORE_SERIES` accept the cleaned name or the name as in your library.
- Trailing words like Series, Trilogy and Sequence are ignored when comparing names, so `Sprawl Trilogy Series` matches Hardcover's `Sprawl`, and ABS series differing only by them are merged.
- Folder-style titles are cleaned (`Bridge, Book 2 - Idoru` becomes *Idoru*), and their number is used when ABS has no sequence.
- With the same author, a Hardcover name that contains yours or is contained in it counts as a match (`Juveniles` / `Heinlein's Juveniles`). A Hardcover series by a different author is never offered as a guess. Every author and co-author of your books counts.
- A name ending in Trilogy, Series and similar is also looked up without it (`Bridge Trilogy` → `Bridge`). Search results with no books are skipped.
- A series found by name that contains none of your books that Hardcover identified (by ASIN/ISBN) is reported for review instead, suggesting the series those books are actually in.
- A series is identified by the ASIN/ISBN of your books, then exact name plus author, then search plus author.
- A book counts as owned if its Hardcover ID, series number or title matches. Audio or ebook both count.
- A subtitle that only one side has is ignored (*Idoru* is *Idoru: A Novel*). If both have one and they differ, the part before the colon may be a franchise (*Star Wars: Heir to the Empire*, *Star Wars: Dark Force Rising*), so it only counts when no other book shares it.
- Series with the same name in different libraries are merged.
- Books without a release date, omnibuses and unnumbered entries are never reported.
- If you own a book with the series' own name that Hardcover doesn't list in it (e.g. *Four Past Midnight*), it is reported as a likely collection instead of listing every part as missing.

## Limits

- Hardcover free plan: 60 requests/minute, 5,000/day. A first run uses about 2-4 requests per series and takes about a minute per 20 series; results are cached for `CACHE_DAYS`.
- Large libraries: above roughly 1,200 series the first run can hit the daily limit. It then stops with a 429 error and keeps nothing from that run, but every finished lookup is cached, so each following run gets further and the report appears once one run completes. Expect this to take a day or two; later runs are small. Setting `RUN_INTERVAL_HOURS=24` and `CACHE_DAYS` of at least `7` keeps it under the limit afterwards.
- Hardcover's API is beta and may change. Catalog errors can cause false gaps.
