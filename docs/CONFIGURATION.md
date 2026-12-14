# Configuration

Images are published for `linux/amd64` and `linux/arm64`.

## Tokens

- **Audiobookshelf:** Settings > API Keys. Create the key for a non-admin user that can see your book libraries.
- **Hardcover:** account settings > API. New key with the `read:catalog` scope. If a run aborts with `insufficient_scope`, add the scope named in the error. Keys expire.

Install: [Docker](DOCKER.md) or [Podman](PODMAN.md).

## User

The container runs as `1000:1000`, not root. Named volumes work as is. A host directory mounted on `/config` must be writable by UID 1000 (Docker: `sudo chown 1000:1000 DIR`; the Quadlet unit maps it to your own user).

## Environment

Everything is set by environment variables. Compose reads them from `.env` ([.env.example](../.env.example)); Quadlet from `Environment=` and `Secret=` lines.

| Variable | Default | Meaning |
|---|---|---|
| `ABS_URL` | required | Audiobookshelf base URL, starting with `http://` or `https://` |
| `ABS_API_KEY` or `ABS_API_KEY_FILE` | required | ABS API key |
| `HARDCOVER_TOKEN` or `HARDCOVER_TOKEN_FILE` | required | Hardcover API key |
| `RUN_INTERVAL_HOURS` | `0` | `0` runs once; `N` (up to `8760`) repeats `N` hours after each complete run |
| `TZ` | `UTC` | IANA name such as `America/New_York`; used for log times and release dates |
| `LIBRARIES` | all | ABS book library names, `;` separated |
| `IGNORE_SERIES` | none | Series names, `;` separated |
| `IGNORE_BOOKS` | none | Hardcover book IDs, `;` or `,` separated |
| `PINS` | none | `Series name=ID;Other series=ID` |
| `INCLUDE_FRACTIONAL` | `false` | Prequels (#0) and novellas (#1.5) |
| `INCLUDE_UPCOMING` | `true` | `[SOON]` lines |
| `CACHE_DAYS` | `7` | How long Hardcover results are reused |
| `CONFIG_DIR` | `/config` | Holds `cache.db`, `report.txt` and the run lock `.lock`; must be local disk (file locks) |

In a Quadlet unit, quote the whole assignment if it has spaces: `Environment="PINS=Some Series=123"`.

Hardcover results are cached for `CACHE_DAYS`, so frequent runs see ABS changes quickly but new releases only after the cache expires.

`RUN_INTERVAL_HOURS=0` is for `run --rm` and Quadlet `Type=oneshot` only. With `up -d` the restart policy starts the finished container again, so it runs over and over.

## Report

Each run is stamped with local date, time and zone at start and finish; loop mode also logs the next run time. Series with something to report get a block: name and author, the ABS name if it was cleaned up, the books you have, the Hardcover series link, then one line per finding. Fully owned series are only counted in the summary.

| Tag | Meaning |
|---|---|
| `[MISSING]` | Released and not in your library; `NEW` at the end = first seen this run |
| `[SOON]` | Has a future release date |
| `[CHECK]` | Match unsure, not found, or you own the collection itself; the next line says what to add to `PINS` or `IGNORE_SERIES` |
| `[ERROR]` | Lookup failed for this series |

`[MISSING]` and `[SOON]` lines end with the book's Hardcover page; the `[number]` before it is the ID for `IGNORE_BOOKS`.

Exit code: 0 ok, 1 incomplete or skipped run, 2 bad configuration or unknown option.

## Failures and restarts

- `report.txt` is replaced, and missing books are recorded for `NEW`, only after a complete run. A run is not complete if it was stopped, Hardcover rejected the key (expired, missing scope) or hit its quota, 5 lookups in a row failed, or every lookup failed. Then the old report stays and the next run retries.
- Each finished lookup is cached at once, so a retry continues where the last run stopped.
- After a restart (reboot, image update, `.env` change) loop mode does not run at once: it waits for the rest of the interval since the last complete run and logs when that is. To see a change now, do a one-shot run.
- Only one run at a time uses `CONFIG_DIR`. A one-shot run started while the service is in the middle of a run is skipped (exit 1); while the service is waiting, it runs normally.
- A damaged `cache.db` is renamed to `cache.db.corrupt-<time>` and a new one is started; the next run is treated as a first run, so it shows no `NEW`.
- An upgrade that changes the cache format clears cached lookups once; seen gaps are kept.

## Starting over

`--fresh` deletes `cache.db` (cached Hardcover lookups and the record of books already reported as missing), then does one run. It is a command-line option, not a setting, so it never stays on: the service keeps its schedule and its next run is a normal one.

| Setup | Command |
|---|---|
| Quadlet | `podman exec systemd-abs-series-gaps python -m abs_series_gaps --fresh` |
| Docker Compose | `docker compose run --rm abs-series-gaps --fresh` |
| Podman Compose | `podman compose -f podman-compose.yaml run --rm abs-series-gaps --fresh` |

- After it, nothing is marked `NEW` until the following run, as on a first run.
- It is skipped (exit 1) if the service is in the middle of a run; try again when it finishes.
- Not needed after changing `PINS`, `IGNORE_*` or ABS metadata: affected series are looked up again by themselves. Use it after Hardcover fixes a catalog entry you were waiting on (instead of waiting `CACHE_DAYS`), or to clear the `NEW` history.
- `--once` runs one pass now without deleting anything.

## Matching

- Folder-style ABS series names are cleaned first: `William Gibson-Sprawl[1-3]` becomes `Sprawl`, `Robert A. Heinlein-Juveniles-#6-The Rolling Stones` becomes `Juveniles`, `Harry Potter (Full-Cast Editions)` becomes `Harry Potter`. ABS series that clean to the same name are merged. `PINS` and `IGNORE_SERIES` accept the cleaned or the ABS name.
- Trailing words like Series, Trilogy and Sequence are ignored when comparing names, so `Sprawl Trilogy Series` matches Hardcover's `Sprawl`.
- A series is identified by the ASIN/ISBN of your books, then exact name plus author, then search plus author.
- A book counts as owned if its Hardcover ID, series number or title matches. Audio or ebook both count.
- Series with the same name in different libraries are merged.
- Books without a release date, omnibuses and unnumbered entries are never reported.
- If you own a book with the series' own name that Hardcover doesn't list in it (e.g. *Four Past Midnight*), it is reported as a likely collection instead of listing every part as missing.

## Limits

- Hardcover free plan: 60 requests/minute, 5,000/day. A first run uses about 2-4 requests per series; results are cached for `CACHE_DAYS`.
- Hardcover's API is beta and may change. Catalog errors can cause false gaps.
