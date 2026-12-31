# Unraid

Settings and tokens: [CONFIGURATION.md](CONFIGURATION.md). Not in Community Apps yet; install the template by hand.

```bash
# Unraid terminal
wget -O /boot/config/plugins/dockerMan/templates-user/my-abs-series-gaps.xml \
  https://raw.githubusercontent.com/upmcplanetracker/abs-series-gaps/main/unraid/abs-series-gaps.xml
```

Docker > Add Container > Template: **abs-series-gaps**. Fill in `ABS_URL`, `ABS_API_KEY` and `HARDCOVER_TOKEN`, then Apply. For Calibre, set **Calibre library** to your library share and `CALIBRE_LIBRARY` to `/calibre` (both under Show more settings); for Calibre only, leave the ABS fields empty ([details](CONFIGURATION.md#calibre)). The report is in the container log (Docker > abs-series-gaps > Logs) and in `/mnt/user/appdata/abs-series-gaps/report.txt`.

- Runs as `99:100` (nobody:users), which owns appdata. `--read-only`, `--cap-drop ALL` and `no-new-privileges` are in Extra Parameters.
- Keep `RUN_INTERVAL_HOURS` above `0`: Unraid starts a container again after it exits.
- Lists: `/mnt/user/appdata/abs-series-gaps/pins.txt`, `ignore-series.txt`, `ignore-books.txt`, `ignore-authors.txt` ([format](CONFIGURATION.md#lists)). Go through `[CHECK]`s: `docker exec -it abs-series-gaps python -m abs_series_gaps --review`.
- Test the URL and both keys: `docker exec abs-series-gaps python -m abs_series_gaps --check`. Test notifications: `--notify-test` instead of `--check`.
- Run now: `docker exec abs-series-gaps python -m abs_series_gaps --once`. Start over: `--fresh` ([what it deletes](CONFIGURATION.md#starting-over)).
