# Configuration

Images are published for `linux/amd64` and `linux/arm64`.

## Tokens

- **Audiobookshelf:** Settings > API Keys. Create the key for a non-admin user that can see your book libraries.
- **Hardcover:** account settings > API. New key with the `read:catalog` scope. If a run aborts with `insufficient_scope`, add the scope named in the error. Keys expire.

```bash
read -rs T && printf %s "$T" | podman secret create abs_api_key - ; unset T
read -rs T && printf %s "$T" | podman secret create hardcover_token - ; unset T
```

## Install (rootless Podman, Quadlet)

```bash
mkdir -p ~/abs-series-gaps ~/.config/containers/systemd
cp quadlet/abs-series-gaps.container ~/.config/containers/systemd/
cp config.example.toml ~/abs-series-gaps/config.toml
systemctl --user daemon-reload
systemctl --user start abs-series-gaps          # runs now, then every interval
journalctl --user -u abs-series-gaps -n 200
```

Check `Network=` and `ABS_URL=` in the `.container` file against your Audiobookshelf setup (`podman ps`, `podman network ls`). To use a published port instead, remove `Network=` and set `ABS_URL=http://<host-ip>:<port>`.

## Schedule

| `RUN_INTERVAL_HOURS` | Behavior |
|---|---|
| unset or `0` | Run once and exit |
| `24` | Daily (default in the unit file) |
| `168` | Weekly |
| `N` | Run at start, then `N` hours after each run ends |

Restarting the service runs a check immediately. Hardcover results are cached for `cache_days`, so frequent runs see ABS changes quickly but new releases only after the cache expires.

For one-shot use, remove the `RUN_INTERVAL_HOURS` line and the `[Install]` section, and replace `[Service]` with `Type=oneshot` and `TimeoutStartSec=30min`.

## Environment

| Variable | Meaning |
|---|---|
| `ABS_URL` | Audiobookshelf base URL |
| `ABS_API_KEY` or `ABS_API_KEY_FILE` | ABS API key |
| `HARDCOVER_TOKEN` or `HARDCOVER_TOKEN_FILE` | Hardcover API key |
| `RUN_INTERVAL_HOURS` | See Schedule |
| `TZ` | Time zone for report times and release dates |
| `CONFIG_DIR` | Default `/config`; holds `config.toml`, `cache.db`, `report.txt` |

Preferences go in `config.toml`; see [config.example.toml](../config.example.toml).

## Report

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

- Hardcover free plan: 60 requests/minute, 5,000/day. A first run uses about 2-4 requests per series; results are cached for `cache_days`.
- Hardcover's API is beta and may change. Catalog errors can cause false gaps.
