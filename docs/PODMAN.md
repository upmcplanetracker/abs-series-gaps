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
# edit Network=, ABS_URL= and any optional settings
systemctl --user daemon-reload
systemctl --user start abs-series-gaps
journalctl --user -u abs-series-gaps -n 200
loginctl enable-linger "$USER"   # run without being logged in
```

- Report file: `~/abs-series-gaps/report.txt`.
- After editing the unit: `daemon-reload`, then `restart`.
- One-shot: remove `RUN_INTERVAL_HOURS` and `[Install]`, and replace `[Service]` with `Type=oneshot` and `TimeoutStartSec=30min`.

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
| One-shot | `podman compose -f podman-compose.yaml run --rm -e RUN_INTERVAL_HOURS=0 abs-series-gaps` |
| Apply `.env` changes | `podman compose -f podman-compose.yaml up -d --force-recreate` |
| Stop | `podman compose -f podman-compose.yaml down` |

## podman run (one-shot)

```bash
podman run --rm --env-file .env -e RUN_INTERVAL_HOURS=0 -v abs-series-gaps:/config \
  ghcr.io/upmcplanetracker/abs-series-gaps:latest
```
