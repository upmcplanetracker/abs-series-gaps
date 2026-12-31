# Podman (rootless)

Settings and tokens: [CONFIGURATION.md](CONFIGURATION.md). Use Quadlet for a service that survives reboots; use Compose for quick runs.

## Quadlet

Store tokens as Podman secrets:

```bash
read -rs T && printf %s "$T" | podman secret create abs_api_key - ; unset T
read -rs T && printf %s "$T" | podman secret create hardcover_token - ; unset T
```

```bash
mkdir -p ~/abs-series-gaps ~/.config/containers/systemd
cp quadlet/abs-series-gaps.container ~/.config/containers/systemd/
# edit Network=, ABS_URL= (add :PORT if ABS doesn't listen on 80) and any optional settings
systemctl --user daemon-reload
systemctl --user start abs-series-gaps
journalctl --user -u abs-series-gaps -n 200
loginctl enable-linger "$USER"   # run without being logged in
```

- Calibre: uncomment the Calibre `Volume=` and `CALIBRE_LIBRARY` lines in the unit ([details](CONFIGURATION.md#calibre)). Calibre only: also delete `ABS_URL` and the `abs_api_key` secret line.
- Report file: `~/abs-series-gaps/report.txt`.
- After editing the unit: `daemon-reload`, then `restart`. The new settings apply at the next scheduled run (the log shows when), or at once with `Environment=RUN_ON_START=true`.
- Test the URL and both keys: `podman exec systemd-abs-series-gaps python -m abs_series_gaps --check`. Test notifications: `--notify-test` instead of `--check`.
- Run now with the unit's own settings: `podman exec systemd-abs-series-gaps python -m abs_series_gaps --once`. Go through `[CHECK]`s: `podman exec -it ... --review` ([how](CONFIGURATION.md#review)). Lists: `~/abs-series-gaps/pins.txt`, `ignore-series.txt`, `ignore-books.txt`, `ignore-authors.txt` ([format](CONFIGURATION.md#lists)). Start over: `--fresh` instead of `--once` (see [Starting over](CONFIGURATION.md#starting-over)). Both are skipped if the service is in the middle of a run. The container name is `systemd-<unit>` unless the unit sets `ContainerName=`.
- One-shot: remove `RUN_INTERVAL_HOURS` and `[Install]`, and replace `[Service]` with `Type=oneshot` and `TimeoutStartSec=30min`.

Health: `podman ps` shows `healthy`/`unhealthy`; see [Health check](CONFIGURATION.md#health-check).

## Compose

```bash
git clone https://github.com/upmcplanetracker/abs-series-gaps && cd abs-series-gaps
cp .env.example .env && chmod 600 .env   # then edit
podman compose -f podman-compose.yaml up -d
podman compose -f podman-compose.yaml logs -f
systemctl --user enable podman-restart.service   # restart after reboot
```

| Task | Command |
|---|---|
| Run now (one-shot) | `podman compose -f podman-compose.yaml run --rm abs-series-gaps --once` |
| Test URL and keys | `podman compose -f podman-compose.yaml run --rm abs-series-gaps --check` |
| Review checks | `podman compose -f podman-compose.yaml run --rm abs-series-gaps --review` |
| Start over | `podman compose -f podman-compose.yaml run --rm abs-series-gaps --fresh` |
| Apply `.env` changes | `podman compose -f podman-compose.yaml up -d --force-recreate` (takes effect at the next scheduled run, or at once with `RUN_ON_START=true`) |
| Stop | `podman compose -f podman-compose.yaml down` |

A one-shot run is skipped if the service is in the middle of a run. Keep `RUN_INTERVAL_HOURS` above `0` in `.env`: with `0` and `restart: always`, the finished container is started again endlessly.

## podman run (one-shot)

```bash
podman run --rm --env-file .env -v abs-series-gaps:/config \
  ghcr.io/upmcplanetracker/abs-series-gaps:latest --once
```
