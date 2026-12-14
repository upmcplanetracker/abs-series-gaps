# Plan: abs-series-gaps v1

One-shot CLI: list books missing from series partly owned in Audiobookshelf.

## Scope
- In: ABS book libraries (audio and ebook), Hardcover catalog, log + report.txt, cache, ignore/pin settings via environment only, one-shot or built-in interval.
- Out: web UI, Calibre, downloading, notifications, per-format gaps.

## Flow
ABS series (merged by name across libraries) -> resolve Hardcover series
(pin, then ASIN/ISBN vote, then exact name, then search) -> catalog -> diff -> report.

## Rules
- Owned: Hardcover book ID, else sequence, else normalized title.
- Low confidence is reported as CHECK, never as GAP.
- Hidden by default: compilations, unnumbered, position 0, fractional, unreleased.
- Stay under Hardcover free limits (60/min, 5,000/day).

## Risks
- Catalog errors and alternate editions cause false gaps.
- Hardcover API is beta.
