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
| `ABS_URL` | required | Audiobookshelf base URL |
| `ABS_API_KEY` or `ABS_API_KEY_FILE` | required | ABS API key |
| `HARDCOVER_TOKEN` or `HARDCOVER_TOKEN_FILE` | required | Hardcover API key |
| `RUN_INTERVAL_HOURS` | `0` | `0` runs once; `N` repeats `N` hours after each run ends |
| `TZ` | `UTC` | IANA name such as `America/New_York`; used for log times and release dates |
| `LIBRARIES` | all | ABS book library names, `;` separated |
| `IGNORE_SERIES` | none | Series names, `;` separated |
| `IGNORE_BOOKS` | none | Hardcover book IDs, `;` or `,` separated |
| `PINS` | none | `Series name=ID;Other series=ID` |
| `INCLUDE_FRACTIONAL` | `false` | Prequels (#0) and novellas (#1.5) |
| `INCLUDE_UPCOMING` | `true` | `[SOON]` lines |
| `CACHE_DAYS` | `7` | How long Hardcover results are reused |
| `CONFIG_DIR` | `/config` | Holds `cache.db` and `report.txt` |

In a Quadlet unit, quote the whole assignment if it has spaces: `Environment="PINS=Some Series=123"`.

Hardcover results are cached for `CACHE_DAYS`, so frequent runs see ABS changes quickly but new releases only after the cache expires.

## Report

Each run is stamped with local date, time and zone at start and finish; loop mode also logs the next run time.

| Tag | Meaning |
|---|---|
| `[GAP]` | Released and not owned |
| `[NEW]` | Gap not seen on an earlier run |
| `[SOON]` | Has a future release date |
| `[CHECK]` | Match unsure or not found; pin or ignore it |
| `[ERROR]` | Lookup failed for this series |

Exit code: 0 ok, 1 incomplete run, 2 bad configuration. `report.txt` is replaced only when a run reaches the end.

## Matching

- A series is identified by the ASIN/ISBN of your books, then exact name plus author, then search plus author.
- A book counts as owned if its Hardcover ID, series number or title matches. Audio or ebook both count.
- Series with the same name in different libraries are merged.
- Books without a release date, omnibuses and unnumbered entries are never reported.

## Limits

- Hardcover free plan: 60 requests/minute, 5,000/day. A first run uses about 2-4 requests per series; results are cached for `CACHE_DAYS`.
- Hardcover's API is beta and may change. Catalog errors can cause false gaps.
