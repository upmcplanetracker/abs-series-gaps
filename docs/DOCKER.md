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
| Run now (one-shot) | `docker compose run --rm -e RUN_INTERVAL_HOURS=0 abs-series-gaps` |
| Apply `.env` changes | `docker compose up -d` (takes effect at the next scheduled run; run now to see it at once) |
| Update | `docker compose pull && docker compose up -d` |
| Read report file | `docker compose cp abs-series-gaps:/config/report.txt .` |
| Stop | `docker compose down` (`-v` also deletes the cache) |

A one-shot run is skipped if the service is in the middle of a run. Keep `RUN_INTERVAL_HOURS` above `0` in `.env`: with `0`, `up -d` restarts the finished container endlessly.

## docker run (one-shot)

```bash
docker run --rm --env-file .env -e RUN_INTERVAL_HOURS=0 -v abs-series-gaps:/config \
  ghcr.io/upmcplanetracker/abs-series-gaps:latest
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
