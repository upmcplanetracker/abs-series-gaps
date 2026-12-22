# Docker

Settings and tokens: [CONFIGURATION.md](CONFIGURATION.md).

## Compose

```bash
git clone https://github.com/upmcplanetracker/abs-series-gaps && cd abs-series-gaps
cp .env.example .env && chmod 600 .env   # then edit
docker compose up -d
docker compose logs -f
```

| Task | Command |
|---|---|
| Run now (one-shot) | `docker compose run --rm abs-series-gaps --once` |
| Test URL and keys | `docker compose run --rm abs-series-gaps --check` |
| Test notifications | `docker compose run --rm abs-series-gaps --notify-test` ([setup](CONFIGURATION.md#notifications)) |
| Review checks | `docker compose run --rm abs-series-gaps --review` ([how](CONFIGURATION.md#review)) |
| Start over | `docker compose run --rm abs-series-gaps --fresh` ([what it deletes](CONFIGURATION.md#starting-over)) |
| Apply `.env` changes | `docker compose up -d` (takes effect at the next scheduled run, or at once with `RUN_ON_START=true`) |
| Update | `docker compose pull && docker compose up -d` |
| Read report file | `docker compose cp abs-series-gaps:/config/report.txt .` (or `report.json`) |
| Stop | `docker compose down` (`-v` also deletes the cache) |

Calibre: uncomment the Calibre volume in `compose.yaml` and set `CALIBRE_LIBRARY=/calibre` ([details](CONFIGURATION.md#calibre)).

A one-shot run is skipped if the service is in the middle of a run. Keep `RUN_INTERVAL_HOURS` above `0` in `.env`: with `0`, `up -d` restarts the finished container endlessly.

## docker run (one-shot)

```bash
docker run --rm --env-file .env -v abs-series-gaps:/config \
  ghcr.io/upmcplanetracker/abs-series-gaps:latest --once
```

## Reaching Audiobookshelf

`ABS_URL` with host IP and published port works everywhere. To use the container name instead, attach this service to Audiobookshelf's network:

```yaml
services:
  abs-series-gaps:
    networks: [abs]
networks:
  abs:
    external: true
    name: your_abs_network   # docker network ls
```
