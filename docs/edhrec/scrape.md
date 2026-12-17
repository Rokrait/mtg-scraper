# EDHREC card and tag metadata

EDHREC is a Next.js site, but its card, tag and list pages are backed by static
JSON under `json.edhrec.com/pages/`. These scrapers read that JSON directly — no
browser, HTML parsing, login or Cloudflare handling. The result is one small,
stable document per page that mtg-db can ingest later.

Run every command from `mtg-scraper/`.

## Commands

| Command | What it scrapes | Output | Rough size |
| --- | --- | --- | --- |
| `just edhrec-cards` | Every Commander-legal card in the mtg-db (`--db-cards`). The EDHREC slug is built from the card name, e.g. `Talisman of Creativity` → `talisman-of-creativity`. | `var/output/edhrec/cards/<slug>.json` | ~32,200 cards |
| `just edhrec-tags` | Every tag page in `mtg-db/docs/implementation/edhrec/edhrec-links.tsv`: base tags, colour variants and budget/expensive variants (`--all-tags`), plus the extra card-list tags `all-mana-rocks` (`top/mana-artifacts`, https://edhrec.com/mana-rocks) and `game-changers` (`top/game-changers`, https://edhrec.com/game-changers). | `var/output/edhrec/tags/<path>.json` | ~44,850 paths |
| `just edhrec-tags-sitemap` | Only the tag pages EDHREC lists in its sitemap (`--all-tags --sitemap-only`); skips generated/unverified URLs. Also includes `all-mana-rocks` and `game-changers`. | Same as `edhrec-tags` | ~10,500 paths |
| `just edhrec-extra-tags` | Only the two extra card-list tags `all-mana-rocks` (https://edhrec.com/mana-rocks) and `game-changers` (https://edhrec.com/game-changers) (`--extra-tags`). No limit by default; `-f` forces a fresh re-scrape. | Same `tags/` files | 2 pages |
| `just edhrec-status` | No scrape: shows total / done / missing / remaining for cards and tags. | Terminal output | — |

All bulk runs are **resumable**: a page with an existing file is skipped, and
pages EDHREC does not have are recorded and skipped on later runs. Stop with
`Ctrl-C` at any time; each page is written atomically, so nothing is lost.

### Quick checks and samples

```bash
just edhrec-cards --limit 25 --shuffle 1   # scrape 25 random cards
just edhrec-tags --limit 25 --shuffle 1    # scrape 25 random tag pages
just edhrec-tags-sitemap --limit 25         # 25 sitemap tag pages
just edhrec-status

# only the two extra card tags (mana rocks and game changers), no limit by default:
just edhrec-extra-tags
# fresh re-scrape of both (-f/--refresh), still no limit:
just edhrec-extra-tags -f
# direct equivalent:
PYTHONPATH=. .venv/bin/python scripts/scrape_edhrec.py --extra-tags -f
```

The two extra tags are ingested as `edhrec:all-mana-rocks` (the strict
mana-rock list) and `edhrec:game-changers`. They are separate from the existing
`tags/mana-rocks` page (`edhrec:mana-rocks`), which is EDHREC's broader theme
page for decks playing mana rocks. Without `-f` existing files are skipped
(resumable); `--limit N` is optional and absent by default (scrapes both).

`--limit` counts pages that are actually requested; already-finished and
known-missing pages do not count against it.

## Output

```
var/output/edhrec/
├── cards/
│   ├── <card-slug>.json
│   └── _missing.jsonl              # oracle_id + name + slugs tried
├── tags/
│   ├── <tag-path>.json
│   └── _missing.jsonl              # tag paths with no EDHREC page
├── pages/                          # only --page (ad-hoc mode)
│   └── <page-path>.json
├── raw/                            # only --raw
│   ├── cards/<card-slug>.json      # untouched EDHREC payload
│   ├── tags/<tag-path>.json
│   └── pages/<page-path>.json
├── cards.log                       # `just edhrec-cards` (tee -a)
├── tags.log                        # `just edhrec-tags` / `-sitemap` (tee -a)
└── enchantments-report.md/.csv     # export_edhrec_report.py, when used
```

The normalised documents look like this (all include `provider`, `kind`,
`slug`, `source_url`, `fetched_at` and `lists`):

- **Card** (`kind: "card"`): the card's EDHREC `num_decks`/`potential_decks`/
  `inclusion`, salt, colour identity and prices; `similar` names; decks per
  colour identity; average card-type counts; the recommendation lists.
- **Tag** (`kind: "tag"`): the tag header and budget counts, the colour
  breakdown, and the recommendation lists.
- **List page** (`kind: "list"`, only with `--page`): the page header, bracket
  counts and the recommendation lists.

`lists` keys the EDHREC recommendation lists (`typal`, `highsynergy`,
`topcards`, …); each has a `header`, an `anchor`/`url` and its `cards` with
`name`, `num_decks`, `potential_decks`, `inclusion` and, where EDHREC provides
it, `lift`/`synergy`/`trend_zscore`.

## How it runs

- One sequential process with one `requests.Session`; no concurrency.
- Default delay **1 second between requests** (`--delay`), per-request timeout
  **30 seconds** (`--timeout`).
- Network errors, HTTP 429 and 5xx retry up to 4 attempts with exponential
  backoff (2, 4, 8, 16 s). A 403/404 with a small body means “EDHREC has no such
  page” and is logged as missing instead of retried.
- Card pages and tag/list pages are fetched from
  `https://json.edhrec.com/pages/<path>.json`.

The card list is read from the mtg-db `printings` table (one row per
`oracle_id`, English, Commander legal/restricted/banned). The tag list is read
from `mtg-db/docs/implementation/edhrec/edhrec-links.tsv`; `--sitemap-only`
keeps only rows whose `source` is `sitemap`.

## Options

Both bulk modes accept:

| Option | Meaning |
| --- | --- |
| `--limit N` | Request at most N pages in this run (skipped pages do not count; optional, no limit by default). |
| `--shuffle SEED` | Visit pages in a random but repeatable order; ideal with `--limit` for test runs. |
| `--refresh` / `-f` | Re-scrape pages that already have an output file. |
| `--extra-tags` | Scrape only the extra card-list tags (`all-mana-rocks`, `game-changers`); supports `-f`, `--limit` and the other bulk options. |
| `--retry-missing` | Retry pages recorded in `_missing.jsonl`. |
| `--delay SECONDS` | Seconds between requests (default `1.0`). |
| `--timeout SECONDS` | Per-request timeout (default `30`). |
| `--raw` | Also keep EDHREC's untouched JSON under `raw/`. |
| `--output-dir DIR` | Write elsewhere (default `var/output/edhrec`). |
| `--artdb PATH` | Card database (default `../mtg-db/data/scryfall-images/artdb.sqlite`). |
| `--links-tsv PATH` | Tag link list (default `../mtg-db/docs/implementation/edhrec/edhrec-links.tsv`). |
| `--sitemap-only` | With `--all-tags`: only sitemap-listed tag pages. |
| `--verbose` | Debug logging. |

Ad-hoc modes (not exposed through `just`; call the script directly):

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_edhrec.py \
  --card garruks-uprising \
  --tag tokens/mono-white/budget \
  --page top/enchantments --variants
```

- `--card URL_OR_SLUG` / `--tag URL_OR_PATH` / `--page URL_OR_PATH` are
  repeatable and scrape exactly those pages (no resume logic).
- `--variants` expands `--page top/enchantments` to its brackets and
  week/month variants, and a `--tag` to budget/expensive plus the 32 colour
  identities.
- `--status` prints the same progress as `just edhrec-status`.

## Related: report export

`scripts/export_edhrec_report.py` reads scraped `pages/` and `tags/` files and
writes a Markdown report plus a CSV of every row. It needs the pages and tags to
be scraped first; see its module docstring for the enchantment example.

## Troubleshooting

- **Interrupted run:** run the same `just` command again. Finished pages are
  skipped; `_missing.jsonl` prevents repeating “no such page” requests.
- **Progress:** `just edhrec-status` reads the same output dir and link list.
- **Logs:** `just edhrec-cards` appends to `cards.log`; `just edhrec-tags` and
  `just edhrec-tags-sitemap` append to `tags.log`.
- **Different source data:** pass `--artdb`/`--links-tsv` directly to
  `scripts/scrape_edhrec.py`, or `--output-dir` to keep a separate crawl.
