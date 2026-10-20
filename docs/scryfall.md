# Scryfall bulk data + images

Downloads Scryfall data into `mtg-db/data` for mtg-db to ingest. Standard
library only, so plain `python3` works. Run from this repo.

| Command | What it does |
| --- | --- |
| `python3 -m scryfall_fetch fetch-manifest [--out P]` | Cache the bulk-data manifest to `data/bulk-manifest.json`. |
| `python3 -m scryfall_fetch resolve --bulk TYPE [--manifest P]` | Print a bulk type's download URI, size and encoding. |
| `python3 -m scryfall_fetch test-download --bulk TYPE [--uri U] [--max-bytes 1m] [--rate 0] [--keep] [--manifest P]` | Range-fetch a small chunk to verify the CDN and rate limit. |
| `python3 -m scryfall_fetch download-bulk --bulk TYPE [--uri U] [--out P] [--rate 0] [--chunk 1m] [--manifest P]` | Full download with rate limiting; resumes `.part` files. |
| `python3 -m scryfall_fetch update [--rate 8m] [--skip-artwork] [--ingest] [--images] [--delay 0.1]` | One-shot Scryfall refresh: fetch the manifest, download `unique_artwork` + `all_cards`, and — with `--ingest`/`--images` — run `mtg_artdb ingest` and fetch `art,normal,printing` images. Skips bulk files already downloaded. |
| `python3 -m scryfall_fetch update-images [--kind art,normal,printing] [--delay 0.1] [--workers 16] [--force] [--limit N] [--fix] [--db P]` | Download every image kind and then verify each file is on disk in one step (download + `verify`). |
| `python3 -m scryfall_fetch download [--kind art,normal,printing] [--workers 16] [--delay 0.5] [--force] [--limit N] [--db P]` | Download card images from the Scryfall CDN and record their local paths. `printing` fetches the exact full card for each printing (keyed by scryfall_id, recorded in `printings.normal_path`) so reprints sharing artwork — World Championship decks, promos — show their own frame. |
| `python3 -m scryfall_fetch verify [--kind art,normal,printing] [--fix] [--db P]` | Check every artwork/printing has its file on disk (`--fix` clears stale paths). |

`TYPE` is one of `unique_artwork`, `default_cards`, `all_cards`, `oracle_tags`,
`art_tags`. Output defaults to `$MTG_DATA_DIR` (sibling `../mtg-db/data`).
Ingest afterwards in mtg-db: `python3 -m mtg_artdb ingest <file>`,
`ingest-tags`, or `ingest-precon`.
