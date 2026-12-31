# abs-series-gaps

Lists books you are missing from series you partly own in [Audiobookshelf](https://github.com/advplyr/audiobookshelf) and/or [Calibre](https://calibre-ebook.com), using [Hardcover](https://hardcover.app) as the catalog. Runs once or every N hours; the report goes to the log, with optional ntfy, Apprise or webhook notifications, and as JSON for [a dashboard](docs/CONFIGURATION.md#on-a-dashboard) such as Homepage. Can also list [new books by authors you have](docs/CONFIGURATION.md#new-books-by-authors-you-have). Read-only; downloads nothing.

```text
== A Court of Thorns and Roses · Sarah J. Maas
   have: #1 A Court of Thorns and Roses, #2 A Court of Mist and Fury, ... (+3 more)
   Hardcover: A Court of Thorns and Roses  https://hardcover.app/series/a-court-of-thorns-and-roses
   [MISSING] #6 A Court of Splintered Harmony (2026-05-05) [430559]  https://hardcover.app/books/...
   [SOON]    #7 A Court of Forgotten Melody (2027-01-12) [2472931]  https://hardcover.app/books/...

== Four Past Midnight · Stephen King
   have: Four Past Midnight
   [CHECK]   you have "Four Past Midnight" itself; Hardcover splits it into 4 books, so it is probably a collection
             to hide it, add this line to ignore-series.txt: Four Past Midnight
```

Needs Audiobookshelf 2.26.0 or later and/or a Calibre library folder, and a free [Hardcover](https://hardcover.app) account.

Setup: [Docker](docs/DOCKER.md) · [Podman](docs/PODMAN.md) · [Unraid](docs/UNRAID.md) · [Settings](docs/CONFIGURATION.md) · [Changelog](CHANGELOG.md) · [Security](SECURITY.md)

**AI warning:** written with heavy use of Claude. Review before you run it.

Hobby project, not for sale, no money made from it. No thanks needed. [MIT](LICENSE).
