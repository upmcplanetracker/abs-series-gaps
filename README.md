# abs-series-gaps

Lists books you are missing from series you partly own in [Audiobookshelf](https://github.com/advplyr/audiobookshelf) and/or [Calibre](https://calibre-ebook.com), using [Hardcover](https://hardcover.app) as the catalog. Runs once or every N hours; the report goes to the log, with optional ntfy, Apprise or webhook notifications, and as JSON for [a dashboard](docs/CONFIGURATION.md#on-a-dashboard) such as Homepage. Can also list [new books by authors you have](docs/CONFIGURATION.md#new-books-by-authors-you-have). Read-only; downloads nothing.

```text
== A Court of Thorns and Roses · Sarah J. Maas   [1/43 · 0:02 elapsed · ETA 16:26, 2 min left]
   have: #1 A Court of Thorns and Roses, #2 A Court of Mist and Fury, #3 A Court of Wings and Ruin, #4 A Court of Frost and Starlight (+1 more)
   Hardcover: A Court of Thorns and Roses  https://hardcover.app/series/a-court-of-thorns-and-roses
   [MISSING] #6 A Court of Splintered Harmony (2026-05-05) [430559]  https://hardcover.app/books/...
   [SOON]    #7 A Court of Forgotten Melody (2027-01-12) [2472931]  https://hardcover.app/books/...

== Four Past Midnight · Stephen King   [2/43 · 0:04 elapsed · ETA 16:26, 2 min left]
   have: Four Past Midnight
   Hardcover: Four Past Midnight  https://hardcover.app/series/four-past-midnight
   [CHECK]   you have "Four Past Midnight" itself; Hardcover splits it into 4 books, so it is probably a collection
             to hide it, add this line to ignore-series.txt: Four Past Midnight

== Sprawl · William Gibson   [43/43 · 1:34 elapsed]
   have: #1 Neuromancer, #2 Count Zero
   Hardcover: Sprawl  https://hardcover.app/series/sprawl
   [MISSING] #3 Mona Lisa Overdrive (1988-10-01) [123]  NEW  https://hardcover.app/books/mona-lisa-overdrive

== New by authors you have   (42 with at least 2 titles; last 180 days and announced)
   [AUTHOR]  A Standalone Book · Ann Author (2026-11-03) [812345]  NEW  https://hardcover.app/books/...
   [AUTHOR]  First of Another Series (Another Series #1) · Ann Author (2027-02-10) [812346]  https://hardcover.app/books/...

Summary: 43 series, 40 complete, 2 missing books in 2 series, 1 coming soon, 2 new by your authors, 1 need review, 0 failed, 89 Hardcover requests
```

Pretend library, real output of v0.7.0 (book links shortened). The last block needs `NEW_BY_AUTHORS`.

Needs Audiobookshelf 2.26.0 or later and/or a Calibre library folder, and a free [Hardcover](https://hardcover.app) account.

Setup: [Docker](docs/DOCKER.md) · [Podman](docs/PODMAN.md) · [Unraid](docs/UNRAID.md) · [Settings](docs/CONFIGURATION.md) · [Changelog](CHANGELOG.md) · [Security](SECURITY.md)

**AI warning:** written with heavy use of Claude. Review before you run it.

Hobby project, not for sale, no money made from it. No thanks needed. [MIT](LICENSE).
