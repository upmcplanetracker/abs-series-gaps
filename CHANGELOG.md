# Changelog

Release notes for each tag are taken from the matching section below.

## 0.3.2

- `RUN_ON_START=true` runs as soon as the container starts, instead of waiting for the rest of the interval since the last complete run. Default `false`.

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
