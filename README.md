# mtg-scraper

**Fetch and scrape every data source for the MTG stack.** mtg-scraper downloads
Scryfall bulk data and card images, scrapes tournament decklists from many
sites, preconstructed-deck prices, eBay listings and more, then writes the
result into the shared [mtg-db](../mtg-db) data tree. mtg-db ingests, stores and
serves it; [mtg-builder](../mtg-builder) is the web UI.

```
deck sites · Cardmarket · Scryfall · eBay          mtg-db/data          consumers
        └──────────────► mtg-scraper ─────────►   (store/serve) ────► mtg-builder
                          (fetch/scrape)                               vision
```

## Layout

- `mtg/` — the scraper library:
  - `mtg/scryfall.py` — Oracle-Cards lookup cache + API fallback used while
    parsing decks (not the bulk ingest pipeline).
  - `mtg/deck/` — `Deck` model and parsers, ~70 site scrapers
    (`mtg/deck/scrapers/`), the per-format SQLite store (`mtg/deck/db.py`) and
    path resolution (`mtg/deck/dbpaths.py`).
  - `mtg/utils/`, `mtg/yt/` — scraping helpers and YouTube metadata.
- `scryfall_fetch/` — Scryfall bulk + card-image downloader that fills
  `mtg-db/data` (it does **not** ingest).
- `scripts/` — runnable entry points (index below).
- `ebay/` — standalone eBay listing scraper (own requirements).
- `frontend/` — small local deck viewer.
- `data/`, `var/` — local caches/outputs (`var/data`, `var/output`, `var/cache`).

## Python version

Use **Python 3.13**. If your default `python3` is newer (for example 3.14 via
Homebrew), create the venv with an explicit interpreter so the pinned wheels
resolve:

```bash
python3.13 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

On macOS, install it first with `brew install python@3.13`. (`requirements.txt`
pins were refreshed so a clean install resolves on 3.13.)

## Where data goes

- Tournament decks / tournaments →
  `mtg-db/data/decks/<source>/<format>/decks.db` and
  `mtg-db/data/tournaments/...` (via `mtg/deck/dbpaths.py`; `$MTG_DATA_DIR`
  overrides, default is the sibling `../mtg-db/data`).
- Scryfall bulk archives + images → `mtg-db/data/` via `scryfall_fetch`.
- Precon catalog / Cardmarket checkpoints → `mtg-db/data/precon-source/`.
- Combo scrape → `var/output/mtgpics_combos.json`, then
  `mtg-db/data/combos/combos.db` via `mtg_artdb ingest-combos`.
- Scrape-time caches, logs and JSON exports → this repo's `var/`.

## Scryfall bulk data + images (`scryfall_fetch`)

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

## Scripts index

Run each with `--help` for the full option list.

| Script | What it does (key options) |
| --- | --- |
| `update.py` | Download the MTG Wiki species page + Scryfall Oracle Cards and set data into `var/data/` (scrape-time lookup cache; no options). |
| `scrape_mtgtop8.py` | Scrape MTGTop8 decks (`--formats`, `--limit`, `--pages`, `--max-age-days`, `--delay`, `--sqlite`). |
| `scrape_mtgtop8_tournaments.py` | Scrape the MTGTop8 tournament catalog (`--formats`, `--limit`, `--pages`, `--start-page`, `--max-age-days`, `--page-delay`, `--fetch-delay`, `--sqlite`). |
| `scrape_mtgtop8_decks.py` | Scrape every deck of the catalogued tournaments (`--formats`, `--limit`, `--delay`, `--sqlite`). |
| `scrape_mtgdecks.py` | Scrape MTGDecks.net decks (`--formats`, `--limit`, `--tournaments`, `--max-decks`, `--max-age-days`, `--force`, `--only-suspicious`, `--list-suspicious`, `--inspect-url`, `--urls-file`, `--deck`, `--login`, `--check-auth`, `--copy-profile`, `--reset-profile`, `--delay`, `--headless`, `--sqlite`). |
| `scrape_cardmarket_precons.py` | Scrape Cardmarket preconstructed availability (`--catalog-html`, `--catalog-url`, `--output`, `--browser`, `--launch-chrome`, `--chrome-cdp-url`, `--chrome-executable`, `--browser-profile`, `--headless`, `--browser-wait`, `--challenge-wait`, `--delay`, `--per-site`, `--max-expansions`, `--max-pages`, `--expansions`, `--discover-only`, `--fresh`). |
| `scrape_cardmarket_user_offers.py` | Search a Cardmarket seller's Singles offers for a wants list (`--user-url`/`--user`, `--wants-file`/`--wants`/`--card`, `--filter`, `--output`, `--max-pages`, `--delay`, `--dump-html`, plus the same browser/Cloudflare flags as the precon scraper). |
| `scrape_cardmarket_wants.py` | Export your logged-in Cardmarket wants **lists** (`--list NAME` to pick lists, default all) as `export/<list>.txt` decklists (`--url`, `--name`, `--filter`, `--output`, `--export-dir`, `--no-export`, `--max-pages`, `--delay`, plus the browser/Cloudflare/profile flags). |
| `scrape_cardmarket_offers.py` | Shopping-Wizard data collection: for each wanted card, find every expansion and store each offer (seller, country, reputation, condition, language, copies, price) in a SQLite DB (`--wants-file`/`--card`, or `--links-file` with exact Cardmarket product links, `--db`, `--filter`, `--per-site`, `--max-cards`, `--max-expansions`, `--max-age-hours`, `--top-expansions` (default 5), `--keep-plan`, `--refresh`, `--reset`, `--delay` default 2s, `--report`, plus the browser/Cloudflare/profile flags). |
| `shopping_wizard.py` | Shopping-Wizard optimisation: read the offers DB and pick the cheapest sellers for a wants list counting a flat `--shipping` (default 3 EUR) per seller (`--wants-file` or `--links-file`, `--on-top-of` a filled cart, `--shipping-from-db`, `--tracked-from`, `--tracked-shipping`, `--db`, `--shipping`, `--output`, `--languages` (default English), `--iterations`, `--patience`, `--seed`). |
| `cardmarket_cart.py` | Put a wizard plan into the Cardmarket cart of the logged-in Chrome, read the real shipping per seller into `shipping_quotes` and optionally empty the cart again (`--plan`, `--dry-run`, `--quotes-only`, `--empty-after`, `--empty-cart`, `--no-substitute`, `--max-substitute-extra`, `--new-seller-cost`, `--allow-nonempty-cart`, `--max-price-increase`, `--source`); never checks out. |
| `market_service.py` | HTTP job service that runs the two Cardmarket scrapers for the mtg-builder `/market` tab (used by the `market-scraper` Docker container). |
| `scrape_mtgwtf_precons.py` | Scrape preconstructed decklists from mtg.wtf (`--output`, `--set`, `--type`, `--deck-types-only`, `--limit`, `--delay`, `--timeout`, `--fresh`, `--index-only`). |
| `scrape_mtgpics_combos.py` | Scrape the mtgpics.com combo database (`--output`, `--query`, `--delay`, `--timeout`, `--max-pages`, `--fresh`). |
| `update_preconstructed_catalog.py` | Merge the Cardmarket availability JSON into the catalog HTML (`--availability`, `--catalog`, `--output`, `--allow-incomplete`, `--dry-run`). |
| `import_decks_to_sqlite.py` | Import exported deck JSONs into per-format SQLite (`--json-dir`, `--db`). |
| `migrate_deck_db.py` | Split a legacy single `data/decks.db` into per-format DBs (`--source`, `--data-dir`, `--overwrite`). |
| `migrate_mtgtop8_decks.py` | Move MTGTop8 decks from the catalog DBs into the paired decks DBs (`--formats`, `--keep-catalog-rows`, `--dry-run`). |
| `archive_mtgdecks.py` | Copy/empty `decks/<fmt>/decks.db` into `decks-mtgdecks.db` (archive + reset) (`--formats`). |
| `deck_stats.py` | Read-only stats for a deck DB (`--db`). |
| `scrape_tournaments.py` | Legacy/alternate JSONL exporter for tournament URLs or the Goldfish modern metagame (`--format`, `--meta`, URLs…). |
| `test.py` | Live-URL validity test for the scrapers (no DB writes). |
| `probe_mtgtop8.py` | Throwaway MTGTop8 probe into `/tmp`. |

## Combo database (mtgpics.com)

[`scripts/scrape_mtgpics_combos.py`](scripts/scrape_mtgpics_combos.py) scrapes
the curated combo database from [mtgpics.com](https://www.mtgpics.com/combos).
It walks every page of the combo search and records, per combo, the cards it
needs (with quantities and generic placeholders like "Land"), the mana colours
it uses and its classification (Win / Lock / Infinite / Threat / Synergy /
Clone / Obsolete / Does not work), plus the formats it is legal in and how many
mtgtop8 decks run it. The default query covers every classification at
`rare_sel=M`; override it with `--query` (without `page_nb`).

The scrape is a resumable JSON checkpoint (`var/output/mtgpics_combos.json`),
rewritten after every page, so an interrupted run resumes on the next page.
It is then ingested into mtg-db's `data/combos/combos.db`:

```bash
# scrape all 1900+ pages (~38k combos; resumable)
PYTHONPATH=. .venv/bin/python scripts/scrape_mtgpics_combos.py

# quick test run (first 2 pages)
PYTHONPATH=. .venv/bin/python scripts/scrape_mtgpics_combos.py --max-pages 2

# ingest the checkpoint in mtg-db
cd ../mtg-db
python3 -m mtg_artdb ingest-combos
```

## Cardmarket preconstructed-product availability

[`scripts/scrape_cardmarket_precons.py`](scripts/scrape_cardmarket_precons.py)
discovers every expansion from Cardmarket's `idExpansion` filter and records
every currently available product under the physical **Preconstructed Decks**
category. It keeps expansions with no matching product, so Commander-only
expansions are not accidentally dropped, and follows Cardmarket's `site` page
parameter when an expansion has more than 30 results.

Use the captured catalog page for expansion discovery, then scrape the filtered
expansion pages with a browser if Cardmarket rejects ordinary HTTP requests:

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precons.py \
  --catalog-html "../mtg-db/data/precon-source/cardmarket/page1/Preconstructed Decks _ Cardmarket.html" \
  --browser \
  --output var/output/cardmarket_preconstructed_decks.json
```

The browser mode launches the installed Google Chrome executable, not
Playwright's bundled test Chromium. It detects the usual macOS/Linux Chrome
locations automatically; use `--chrome-executable` to override the path.
When using `--browser-profile`, close that Chrome profile before starting the
scraper so Chrome does not hold its profile lock.

To use the exact Chrome window that is already open, start Chrome once with
remote debugging enabled, then attach with `--chrome-cdp-url`. On macOS:

```bash
osascript -e 'tell application "Google Chrome" to quit'
mkdir -p "/Users/josh_mac/personal/mtg/mtg-scraper/var/cardmarket-chrome-profile"
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --remote-debugging-port=9222 \
  --user-data-dir="/Users/josh_mac/personal/mtg/mtg-scraper/var/cardmarket-chrome-profile"
```

Recent Chrome versions require the non-default data directory for remote
debugging. This opens the installed Chrome application with a persistent
Cardmarket-specific profile, where the Cloudflare verification can be stored.

Then run the scraper with:

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precons.py \
  --browser \
  --chrome-cdp-url http://127.0.0.1:9222 \
  --browser-wait 10 \
  --challenge-wait 300 \
  --output var/output/cardmarket_preconstructed_decks.json
```

CDP mode reuses an existing non-`chrome://` tab and does not open another
Chrome instance. The scraper will navigate that tab to each expansion, so it
is visible for manual Cloudflare verification.

Alternatively, let the scraper manage its own installed Chrome session. It
launches a dedicated persistent profile, waits for Cloudflare verification,
scrapes all expansions, and closes only the Chrome process it launched:

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precons.py \
  --launch-chrome \
  --browser-wait 10 \
  --challenge-wait 300 \
  --delay 2 \
  --output var/output/cardmarket_preconstructed_decks.json
```

For a quick expansion-only inventory:

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precons.py \
  --catalog-html "../mtg-db/data/precon-source/cardmarket/page1/Preconstructed Decks _ Cardmarket.html" \
  --discover-only \
  --output var/output/cardmarket_expansions.json
```

The normal full run writes one JSON file, with one entry per expansion. Each
entry contains that expansion's products, including an empty `products` list
when no matching product is currently available:

```json
{
  "expansions": [
    {
      "id": "1718",
      "name": "Aether Revolt",
      "url": "https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks?...",
      "pages": 1,
      "products": [
        {
          "name": "\"Ajani, Valiant Protector\" Planeswalker Deck",
          "price_from": "13,00 €",
          "price_eur": 13.0,
          "available": true
        }
      ]
    }
  ]
}
```

There is no duplicate top-level product list and no separate JSON file per
expansion. Cardmarket may return HTTP 403 or a browser challenge; in that case use `--browser-profile` with a normal
Chromium profile that can open Cardmarket, and keep the request delay enabled.
The output is written as a resumable checkpoint after every expansion. Each
expansion has a `scraped` flag; rerunning the same command skips expansions
already marked `true`. Use `--fresh` to ignore the existing checkpoint.
The browser scraper waits five seconds after each expansion/page navigation
before reading the rendered product grid. Increase this when Cloudflare or
Cardmarket is slow, for example with `--browser-wait 10`.

In headed mode, if Cloudflare appears, the browser remains open for manual
verification for up to three minutes. Increase that window with
`--challenge-wait 300` if needed. Headless mode cannot complete a manual
challenge.

## Cardmarket seller offers search

[`scripts/scrape_cardmarket_user_offers.py`](scripts/scrape_cardmarket_user_offers.py)
searches one or more sellers' **Singles** offers for a wants list in a single
browser session (so the Cloudflare check is solved once) and reports, per card,
which seller has it, how many copies, and for how much. The JSON output contains
a per-card seller matrix plus a **buying plan** grouped by seller.

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_user_offers.py \
  --user-url "https://www.cardmarket.com/en/Magic/Users/cernyrytir/Offers/Singles" \
  --user-url "https://www.cardmarket.com/en/Magic/Users/SomeOtherShop/Offers/Singles" \
  --user SomeThirdShop \
  --filter idLanguages=1 --filter condition=5 --filter sortBy=price_asc \
  --wants-file wants.txt \
  --launch-chrome \
  --output var/output/cardmarket_user_offers.json
```

`--user-url` and `--user` are repeatable and can be mixed; `--users-file FILE`
reads one seller URL or username per line (`-` = stdin). The filters are exactly
the seller-page query parameters, so you can also paste a whole filtered URL with
`--user-url` and drop `--filter`. A wants file is one card per line with an
optional leading quantity (tab or spaces):

```text
3	Vines of Vastwood
1	Naturalize
	1	Archon of Falling Stars
```

`--wants` accepts the list inline and `--card "3 Vines of Vastwood"` (repeatable)
adds single entries. Cardmarket search is fuzzy, so each result is tagged with
`name_match`; the availability totals only count name matches. In the plan each
card is assigned to the cheapest seller that can cover the wanted quantity (or
the seller that covers the most when none can), and the per-seller blocks list
what to buy from each shop.

```json
{
  "sellers": ["cernyrytir", "SomeOtherShop"],
  "cards": [
    {
      "query": "Vines of Vastwood", "wanted": 3, "available": true,
      "best_seller": "cernyrytir", "best_total_eur": 5.97,
      "sellers": [
        { "seller": "cernyrytir", "available_copies": 16, "cheapest_total_eur": 5.97, "enough": true, "offers": [] },
        { "seller": "SomeOtherShop", "available_copies": 0, "cheapest_total_eur": null, "enough": false, "offers": [] }
      ]
    }
  ],
  "plan": {
    "sellers": [
      { "seller": "cernyrytir", "items": [{ "query": "Vines of Vastwood", "take": 3, "unit_eur": 1.99, "total_eur": 5.97 }], "total_eur": 5.97, "cards": 1 }
    ],
    "total_eur": 5.97, "cards_covered": 1, "cards_missing": 0
  }
}
```

The seller page is Cloudflare-protected like the precon catalog, so use
`--launch-chrome` (or `--browser-profile`) and solve the "verify you are human"
challenge in the open window. `--launch-chrome` runs on
`var/cardmarket-chrome-profile`, a **separate** profile — so it starts light and
without your cookies. To reuse your normal Chrome (dark theme, logins and any
existing Cloudflare clearance), copy that profile once:

```bash
# 1. quit Chrome completely, then copy your real profile
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_user_offers.py \
  --copy-chrome-profile
# 2. run on the copied profile (Cloudflare via --launch-chrome)
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_user_offers.py \
  --user-url "https://www.cardmarket.com/en/Magic/Users/cernyrytir/Offers/Singles" \
  --filter idLanguages=1 --filter condition=5 --filter sortBy=price_asc \
  --wants-file wants.txt --launch-chrome \
  --output var/output/cardmarket_user_offers.json
```

`--copy-chrome-profile` refuses to run while Chrome is open or if the scraper
profile already exists; use `--reset-chrome-profile` to delete it and start over.
Both commands also accept `--chrome-user-data-dir`/`--chrome-source-profile`, and
the preconstructed-product scraper supports the same two flags. Use
`--dump-html DIR` to save the rendered pages when you need to verify the
offer-row markup. The mtg-builder **/market** page wraps this scraper in a
UI.

## Cardmarket wants list

[`scripts/scrape_cardmarket_wants.py`](scripts/scrape_cardmarket_wants.py)
exports your signed-in Cardmarket **wants lists** (every list shown on
<https://www.cardmarket.com/en/Magic/Wants>) as wants files that feed directly
into the seller-offers search above — effectively Cardmarket's Shopping Wizard,
but limited to the sellers you choose.

```bash
# copy a logged-in Chrome profile once (quit Chrome first)
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_wants.py --copy-chrome-profile

# scrape every saved list; writes export/<list>.txt and one report json
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_wants.py \
  --launch-chrome --output var/output/cardmarket_wants.json

# …or only the lists named "new" and "next"
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_wants.py \
  --list new --list next --launch-chrome \
  --output var/output/cardmarket_wants.json

# then search your sellers for every wanted card in one list
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_user_offers.py \
  --user Iranoctis --user AnotherShop \
  --filter idLanguages=1 --filter condition=5 --filter sortBy=price_asc \
  --wants-file export/new.txt --launch-chrome \
  --output var/output/cardmarket_seller_search.json
```

The wants pages need a login. Use a Chrome profile that has your saved Cardmarket
password (copy your real one with `--copy-chrome-profile`): the scraper submits
the login form itself, because Chrome's password manager has already filled the
username/password fields. If nothing was saved, it opens the window and waits for
a manual login instead. It then discovers every list on the wants overview and
scrapes each list page (`/Magic/Wants/<id>`). `--list NAME` restricts the run to
the named list(s); `--name` adds a legacy `name=` filter; pass a single list URL
with `--url` to scrape just that list.

Each list is exported to `export/<list>.txt` as a decklist (`qty name` per line,
sorted by name, like `vision/itm/<id>/decklist.txt`); the file is rewritten on
every run, so it is always current. `--export-dir DIR` changes the directory and
`--no-export` skips it. `--output …json` writes the full report (per-list counts,
total cards, expansions); a non-`.json` `--output` writes the tab-separated
`qty<TAB>name` form that feeds `scrape_cardmarket_user_offers.py --wants-file`.

## Cardmarket buying workflow (list → cart)

The short version of the next three sections: scrape the market for a list,
let the wizard pick the cheapest sellers, put the plan into the Cardmarket cart,
check it in Chrome and buy (or empty the cart). Nothing is ever bought by the
scripts.

**Shortcuts** (`just` recipes calling the `Makefile` targets; run them in
`mtg-scraper/`, a list is a wants file or a links file — detected from its
content):

```bash
just add export/new2.txt     # update prices + plan + put it into the cart
just scrape export/new2.txt  # only scrape (a new list reads every printing)
just refresh export/new2.txt # only update prices (data older than 1 h)
just plan export/new2.txt    # only plan → var/output/plans/new2.json
just cart export/new2.txt    # only put that plan into the cart
just cart-status             # which lists are in the cart
just empty-cart              # empty the cart
just cart-bought             # after buying: forget the cart contents
just chrome                  # start the scraper Chrome
```

`make add LIST=export/new2.txt` etc. work the same; extra script options go
after the list (`just plan export/new2.txt --shipping 4`). Every list put into
the cart is recorded in `var/output/cart/`, and `plan` automatically prices a
list **on top of** those (sellers already in the cart ship for free; the total
is the extra cost). `empty-cart` and `cart-bought` clear that record — run one
of them after emptying or buying the cart in the browser, or plans keep
assuming the old cart. The commands below are what the recipes run.

**0. Chrome.** Every step drives one debug Chrome with its own profile
(`var/cardmarket-chrome-profile`, port 9222) — not your normal Chrome. Start it
and log in to Cardmarket once (the login is kept in that profile):

```bash
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --remote-debugging-port=9222 \
  --user-data-dir="$PWD/var/cardmarket-chrome-profile" \
  https://www.cardmarket.com/en/Magic
```

The scripts attach to it and leave it open. (`--launch-chrome` also starts it
when it is not running, but then closes it again at the end.) The cart lives
on Cardmarket's server, so it also shows in any other browser logged in to the
same account.

**1. Scrape the list** — `qty name` lines (any printing) or Cardmarket links
(exact printings, a repeated link = one more copy):

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_offers.py --wants-file export/new.txt --launch-chrome
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_offers.py --links-file export/auction.txt --launch-chrome
```

A new list reads every printing of every card (~75 cards ≈ 2 h). Running the
same command again later is a **price update**: only each card's 5 cheapest
printings are re-read (≈ 75 min), older snapshots are kept as price history.
Re-scrape shortly before filling the cart — offers sell out within hours, and
the cheapest ones first.

**2. Plan** — the cheapest set of sellers with real shipping (letter price per
country, tracked from 25 EUR, tracked-only sellers; learned from earlier carts):

```bash
PYTHONPATH=. .venv/bin/python scripts/shopping_wizard.py \
  --wants-file export/new.txt --shipping-from-db --shipping 3.5 \
  --output var/output/shopping_plan.json
```

(`--links-file export/auction.txt` instead of `--wants-file` for a links list.)

**3. Fill the cart:**

```bash
PYTHONPATH=. .venv/bin/python scripts/cardmarket_cart.py \
  --plan var/output/shopping_plan.json --output var/output/cart_fill.json
```

It refuses to start on a non-empty cart. Sold-out, short or dearer offers are
replaced from the live page where that costs at most 2 EUR more per copy; the
log lists what was replaced and what is still missing. At the end it prints
every shipment with Cardmarket's real shipping and stores those quotes (they
improve the next plan). Review the cart in Chrome and buy there.

**4. Add another list on top of the cart** (e.g. to see what more cards cost
extra): scrape it (step 1), then plan it against the filled cart — sellers
already in the cart ship for free until their order reaches 25 EUR:

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_offers.py --wants-file export/new2.txt --launch-chrome
PYTHONPATH=. .venv/bin/python scripts/shopping_wizard.py \
  --wants-file export/new2.txt --shipping-from-db --shipping 3.5 \
  --on-top-of var/output/cart_fill.json --output var/output/plan_new2.json
PYTHONPATH=. .venv/bin/python scripts/cardmarket_cart.py \
  --plan var/output/plan_new2.json --allow-nonempty-cart --output var/output/cart_fill_new2.json
```

The plan's total is the **extra** cost. To leave cards out, remove them from
the list file first. For a third list pass every cart fill so far:
`--on-top-of var/output/cart_fill.json --on-top-of var/output/cart_fill_new2.json`.

**5. Empty the cart** when you do not buy (Cardmarket dislikes carts kept
full): `PYTHONPATH=. .venv/bin/python scripts/cardmarket_cart.py --empty-cart`.

## Cardmarket offers (Shopping Wizard data)

[`scripts/scrape_cardmarket_offers.py`](scripts/scrape_cardmarket_offers.py) is
the data-collection half of a Cardmarket Shopping Wizard. For every card of a
wants file it:

1. searches Cardmarket for the card and lists **all expansions** that have it
   (Art Series products are skipped). Only the exact card counts: "Solitude"
   and "Solitude (V.2)" do, "Tempered in Solitude" does not; for a
   double-faced card the front face is compared;
2. opens each expansion's Singles page with the buyer filters
   (`sellerCountry`, `sellerType`, `sellerReputation`, `language`,
   `minCondition`);
3. clicks **Show more results** until every offer is on the page and records each
   offer — seller, seller country, seller reputation, condition, language,
   available copies and price — in a separate SQLite DB.

```bash
# one card, into the default DB (var/output/cardmarket_offers.db)
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_offers.py \
  --card "Adarkar Wastes" --launch-chrome

# every card of an exported wants list
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_offers.py \
  --wants-file export/new.txt --launch-chrome \
  --db var/output/cardmarket_offers.db

# exact printings: one Cardmarket link per line, a repeated link = one more copy
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_offers.py \
  --links-file export/auction.txt --launch-chrome
```

A `--links-file` skips the search: every `/Products/Singles/<expansion>/<card>`
link is opened directly with the buyer filters (a query string on the link, or a
`/de/` site language, is ignored). A `/Cards/<card>` link means any printing and
is searched like a wants-file name.

Requests are spaced at least `--delay` seconds apart (default **2s**) for both
page fetches and **Show more results** clicks, so the Cloudflare bot challenge
rarely appears. The DB (`cards`, `products`, `offers`) is keyed by product URL.
Every scrape of a product adds a timestamped snapshot, so price history is kept;
the wizard only reads each product's latest one. Products scraped within
`--max-age-hours` (default 12) are skipped, so an interrupted run resumes and a
run on the next day refreshes everything; `--refresh` forces a re-scrape and
`--reset` deletes the DB (and its history) first. A product the card's latest
search no longer lists is ignored by the wizard.

A rescrape does not re-read every printing: only each card's
`--top-expansions` cheapest printings (default 5, ranked by the last scrape's
cheapest English offer), printings not seen before, and the products of any
`--keep-plan plan.json`. Expensive printings keep their last snapshot; this
skips ~40% of the pages. The first scrape of a card, links files and
`--top-expansions 0` read everything.
`--max-cards`/`--max-expansions` cap a run for testing, `--filter KEY=VALUE`
overrides a buyer filter, and `--report FILE.json` writes the full scrape
report.

## Shopping Wizard (seller optimisation)

[`scripts/shopping_wizard.py`](scripts/shopping_wizard.py) is the optimisation
half. Given a wants list and the offers DB, it chooses which seller to buy each
card from so the **total** end price is minimal:

```
total = sum(card price x quantity) + shipping x (number of distinct sellers)
```

Each seller is charged a flat average shipping fee once (`--shipping`, default
3 EUR). Because of that fixed cost, buying every card from its cheapest seller is
usually wrong; the wizard consolidates onto sellers that stock many of the wanted
cards. This is the fixed-charge transportation problem (NP-hard), solved with a
greedy facility-location build (open the seller that lowers the total most, so
big multi-card shops win) followed by add/remove/swap local search
(`mtg/deck/market_wizard.py`). For a fixed seller set the per-card purchase is
separable and exact — each card is taken from the cheapest offers among the
chosen sellers, splitting across sellers/expansions when that is cheaper.

```bash
PYTHONPATH=. .venv/bin/python scripts/shopping_wizard.py \
  --wants-file export/new.txt --db var/output/cardmarket_offers.db \
  --shipping 3 --output var/output/shopping_plan.json

# exact printings from a links file (scraped with --links-file first)
PYTHONPATH=. .venv/bin/python scripts/shopping_wizard.py \
  --links-file export/auction.txt --output var/output/auction_plan.json
```

With `--links-file` each product link only buys that exact printing (two
different Path to Exile links stay two separate wants), while a `/Cards/` link
takes the cheapest printing.

It prints the buy plan grouped by seller (with per-card prices and each seller's
goods + shipping) and the goods/shipping/grand totals; `--output` also writes the
plan as JSON. On the sample `export/new.txt` (75 cards, 170 copies) it goes from
`549.92 EUR` for the naive cheapest-per-card split (140 sellers) to
`~235 EUR` over 17 sellers.

Offers whose cart button is greyed out ("the seller does not ship to your
country", or a blacklist) are stored with `buyable = 0`, and the seller is
remembered in `seller_status`; the wizard never plans with such sellers.

## Cart check (real shipping costs)

[`scripts/cardmarket_cart.py`](scripts/cardmarket_cart.py) puts a plan into the
shopping cart of the logged-in debug Chrome, reads each seller's shipment
(articles, value, shipping and method) and stores it in `shipping_quotes`. With
`--shipping-from-db` (a country needs `--min-quotes`, default 1, letter quote)
`shopping_wizard.py` uses real shipping instead of the flat
fee: the median letter price per seller country, the tracked price once an
order reaches 25 EUR (`--tracked-from`; Cardmarket only allows untracked
letters below that), and the tracked price for sellers seen shipping tracked
only. Countries without a quote use `--shipping` / `--tracked-shipping`.

Offers sell out between the scrape and the cart: when a planned offer is gone,
short or more than `--max-price-increase` dearer, the tool replaces the copies
from the live rows of the same product page — sellers already in the plan first,
a new seller only with `--new-seller-cost` added — as long as a copy costs at
most `--max-substitute-extra` (default 2 EUR) more than planned and no letter
order is pushed over 25 EUR. Nothing is ever bought; Cardmarket dislikes carts that
are kept full, so empty it again:

```bash
# fill the cart, store the shipping quotes, empty the cart again
PYTHONPATH=. .venv/bin/python scripts/cardmarket_cart.py \
  --plan var/output/shopping_plan.json --empty-after

# just empty the cart
PYTHONPATH=. .venv/bin/python scripts/cardmarket_cart.py --empty-cart
```


## Market service (for mtg-builder's /market tab)

[`scripts/market_service.py`](scripts/market_service.py) is a small HTTP wrapper
around the two Cardmarket scrapers. The mtg-builder backend proxies
`/api/market/*` to it so the whole stack can run in Docker (`docker compose up`):
the `market-scraper` container has Python + the scraper dependencies, and
attaches to a Chrome started on the host with remote debugging, because a
container cannot open the host's browser.

```bash
# run it directly (host), against a local Chrome on :9222
MARKET_CDP_URL=http://127.0.0.1:9222 \
  PYTHONPATH=. .venv/bin/python scripts/market_service.py --port 9099
```

Endpoints: `GET /health`, `GET /status`, `GET/POST /jobs`,
`GET /jobs/<id>`, `POST /jobs/<id>/cancel`, `POST /chrome-profile`. On the host
Docker side, start Chrome with
`--remote-debugging-address=0.0.0.0 --remote-debugging-port=9222` and log in to
Cardmarket once. See `Dockerfile` and `../mtg-builder/docker-compose.yml`.

## eBay MTG auctions

The optional `ebay/` addition reuses the generic eBay listing scraper and
adds an MTG-specific watchlist entry point. The starter TCG watchlist is
configured in [`ebay/watchlists.txt`](ebay/watchlists.txt):

```text
TCG https://www.ebay.de/mye/myebay/watchlist?custom_list_id=WATCH_LIST&filter=listing_status:ACTIVE,category:2536.EBAY-DE
```

Create a project virtual environment first. This avoids Homebrew's
`externally-managed-environment` restriction and keeps the eBay dependencies
out of the system Python:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r ebay/requirements.txt
python -m playwright install chromium
```

Log in once, then scrape the active TCG watchlist:

```bash
python ebay/mtg_ebay_scraper.py --login
python ebay/mtg_ebay_scraper.py
```

If you do not want to activate the environment, replace `python` above with
`.venv/bin/python`.

Each listing is kept in `ebay/data/` (JSONL/CSV + images per category) and
its photographs are published as `../vision/open/<item_id>/1.jpg`, with
`ebay.json` containing the listing metadata (including `auction_end` and
`listing_end` timestamps in UTC ISO 8601). The vision project can then
process all fetched auctions:

```bash
cd ../vision
python run_multiple_auctions.py open
```

Reruns skip listings that are already in `ebay/data/`; use
`python ebay/mtg_ebay_scraper.py --refresh` to re-scrape every currently
ACTIVE watchlist listing (for example to backfill new fields after a
scraper update). Additional labelled watchlists can be supplied with
`--watchlists FILE`; the generic entry point remains available as
`python ebay/ebay_scraper.py` for non-MTG eBay datasets. See
[`ebay/README.md`](ebay/README.md) for details.

## MTGDecks.net scraping (Cloudflare-protected)

[`scripts/scrape_mtgdecks.py`](scripts/scrape_mtgdecks.py) scrapes paper
tournament decks from [MTGDecks.net](https://mtgdecks.net) — **tabletop only**
(discovery uses the site's `platform:tabletop` filter, so MTGO/Arena events are
excluded). The site sits behind Cloudflare, so the scraper reuses a persistent
Chrome profile (`var/mtgdecks_profile/`) that holds your login session, real
browsing history and the Cloudflare clearance cookie. All commands are run from
the repo root; the script works from any directory.

Prerequisites: a virtual environment with the project dependencies
(`selenium`, `playwright`, ...) and Chrome installed:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

### One-time auth setup (in this order)

There are two ways to get an authenticated profile. **Copy-profile** (2a) is
the reliable one: Cloudflare flags freshly spawned automated browsers, so
running with a copy of your real Chrome profile (real cookies, real history)
works where the automated login often loops on the "Verify you are human"
checkbox.

#### 1. Clear any old profile (recommended before re-authenticating)

```bash
.venv/bin/python scripts/scrape_mtgdecks.py --reset-profile
```

Deletes `var/mtgdecks_profile/` so you start from a clean state.

#### 2a. Recommended: copy your real Chrome profile

1. In your **normal Chrome**: open <https://mtgdecks.net/users/users/login>,
   let any Cloudflare check pass and log in.
2. Quit Chrome completely.
3. Copy the profile into the scraper:

   ```bash
   .venv/bin/python scripts/scrape_mtgdecks.py --copy-profile
   ```

   This copies `~/Library/Application Support/Google/Chrome` (minus caches)
   into `var/mtgdecks_profile/`. The scraper then runs with your real login
   session and Cloudflare clearance.

#### 2b. Alternative: log in through the scraper

```bash
.venv/bin/python scripts/scrape_mtgdecks.py --login
```

Opens **real Chrome** (driven by Playwright, not Selenium — ChromeDriver's
automation fingerprint gets blocked) on the persistent profile, warms the
profile up by visiting regular sites (Google, Wikipedia, tagesspiegel.de,
welt.de, n-tv.de, ...), then automatically opens the MTGDecks login page.
Log in in the browser window and press Enter in the terminal to verify.

Inside the `--login` prompt:

| Input   | Action                                                                 |
|:--------|:-----------------------------------------------------------------------|
| Enter   | verify the login state; loops with hints if not logged in yet          |
| `r`     | delete the profile and reopen Chrome with a fresh browser identity     |
| `q`     | abort — any login done so far is already saved in the profile          |

If Cloudflare shows "Sorry, you have been blocked": press `r` for a fresh
identity, or wait for the block to expire and press Enter again.

#### 3. Verify the session

```bash
.venv/bin/python scripts/scrape_mtgdecks.py --check-auth
```

Opens the same real-Chrome browser that scraping uses and checks that
Cloudflare lets it through. Exit code `0` = browser passes (scraping will
work); `1` = challenge/blocked (fix per the troubleshooting section below).
The MTGDecks login itself is optional — a visible real-Chrome window passes
Cloudflare even logged out, but a logged-in session keeps Cloudflare friendlier.

### Scraping (what comes after login)

The deck databases are centralized in the sibling `mtg-db` repo — one SQLite
deck DB per format under its `data/decks/<format>/decks.db`. The scraper finds
that data dir automatically (the sibling `mtg-db/data`); set `MTG_DATA_DIR` to
override the location:

```bash
export MTG_DATA_DIR=/path/to/mtg-db/data   # optional; sibling mtg-db/data is used otherwise
```

```bash
.venv/bin/python scripts/scrape_mtgdecks.py --formats modern,commander --limit 10
```

One visible Chrome window opens and is reused for the whole run (Cloudflare
challenge-loops headless browsers, so visible is the default). With
`--formats modern,commander` the decks are split into the Modern and Commander
DB files above; running a single format only writes that format's DB. Pass an
explicit `--sqlite <path>` to use one shared DB for every format instead (or
`--sqlite none` to skip the DB and only export JSONs).

Options:

* `--formats` — comma-separated formats: `modern`, `commander`, `pioneer`,
  `legacy`, `vintage`, `pauper`, `standard`
* `--limit` — max decks per format (default 10; `0` = all decks)
* `--max-age-days` — only consider tournaments newer than this many days
  (e.g. `730` = the last 2 years; default = no cutoff)
* `--tournaments` — scrape only the first N (newest) tournaments per format,
  with all their decks (default 0 = keep going until `--limit`)
* `--max-decks` — max decks scraped per tournament. Default `0` = automatic,
  tiered by tournament size: 16 or fewer decks → all of them, then 16 (≤32
  decks), 32 (≤80), 64 (≤180), 128 (≤380), 256 (≤800), 512 (≤1500), 1024
  (2048+ deck events). Negative = no cap; positive `N` = fixed cap of N decks
* `--pages` — max tournament listing pages per format (default 0 = keep paging
  until the listing runs out or `--max-age-days` is reached)
* `--delay` — seconds to wait between deck fetches **and** when switching to
  the next tournament (default 5; raise it if Cloudflare blocks come back)
* `--headless` — run scraping without a browser window (Cloudflare may
  challenge-loop headless Chrome; use only if visible fails)
* `--deck <url>` — scrape one specific MTGDecks deck page by URL and write it
  to its format DB (repeatable). Skips tournament discovery entirely; useful for
  inspecting what the scraper sees (it prints the deck) and for repairing a deck
  whose cards were scraped wrong.
* `--force` — re-verify decks *already stored* in the DBs: re-scrape each
  mtgdecks.net deck's source URL and, if the card list differs (or is empty),
  overwrite it. This repairs decks that were scraped from a partial/empty page
  (e.g. a deck that only stored "60 Mountain"). The decks with the lowest ids are
  checked first; pass `--limit 0` to check every deck.
* `--only-suspicious` — with `--force`, only re-scrape decks that currently fail
  the card-count check (see `card_rules` below), i.e. those with too many basic
  lands or too many copies of a non-basic card.
* `--list-suspicious` — don't scrape; scan the stored decks and write the
  suspicious deck URLs to `var/output/suspicious_<format>.txt` (one per line) so
  they can be reviewed and re-scraped with `--force --only-suspicious`.
* `--urls-file <path>` — with `--force`, re-scrape exactly the deck URLs listed
  in the file (one per line, e.g. a suspicious list) instead of scanning the DB.
* `--inspect-url <url>` — look up a deck in the deck DBs by its URL and print what
  was stored (no live fetch) — the terminal equivalent of `deck-lookup`.

### Quick commands

Run from the `mtg-scraper` directory. Activate the venv once (`source .venv/bin/activate`)
and then just use `python`, **or** prefix every command with `.venv/bin/python`.

| What you want | Command |
|---|---|
| Scrape a format's decks (full) | `.venv/bin/python scripts/scrape_mtgdecks.py --formats modern --max-age-days 730 --limit 0` |
| Find + write the suspicious-deck list files | `.venv/bin/python scripts/scrape_mtgdecks.py --list-suspicious --formats modern,commander` |
| See what was **stored** for a URL | `python deck-lookup <deck-url>` |
| **Preview** a live scrape (prints only, no DB write) | `python deck-preview <deck-url>` |
| Fetch a deck from the Hareruya **source API** by id | `python hareruya-deck <hareruya-deck-id>` |
| Re-scrape the suspicious decks | `.venv/bin/python scripts/scrape_mtgdecks.py --force --only-suspicious --formats modern,commander --limit 0` |
| Re-scrape a curated URL list file | `.venv/bin/python scripts/scrape_mtgdecks.py --force --urls-file var/output/suspicious_modern.txt --formats modern` |
| Repair one specific deck | `.venv/bin/python scripts/scrape_mtgdecks.py --deck <deck-url>` |

`deck-lookup`, `deck-preview` and `hareruya-deck` are tiny helpers at the repo root. Mind
the hyphens — `deck-lookup`, `deck-preview`, `hareruya-deck` (**not** `deck lookup`, etc.).

## MTGTop8 tournament scraper (`scripts/scrape_mtgtop8_tournaments.py`)

Scrapes MTGTop8 for **paper tournaments only** — the event inventory, not the individual
decks. For every paper Modern / cEDH / Duel-Commander event it records the event
(name, date, players, level, source URL, format) into a **tournament catalog DB**, so we
later know which tournaments exist and where each one's real decklists live (the original
source, e.g. `melee.gg`, `topdeck.gg`, `sidequest.pl`, the Hareruya API). Deck lists are
**not** fetched here — that's done per tournament from the recorded source in a later pass.

Online/virtual events (MTGO, Arena, "online" hosts) are skipped; only tabletop events are kept.

```
$MTG_DATA_DIR/tournaments/mtgtop8/
    modern/tournaments.db   # Modern paper tournaments
    cedh/tournaments.db     # competitive EDH (cEDH / commander)
    edh/tournaments.db      # Duel Commander
```

Run from the `mtg-scraper` directory (`source .venv/bin/activate` first, or use `.venv/bin/python`):

```bash
# initial fill / weekly incremental — newest-first, stops at the first already-known tournament:
PYTHONPATH=. .venv/bin/python scripts/scrape_mtgtop8_tournaments.py --formats modern --max-age-days 730 --limit 0

# backfill / resume a deep sweep starting at a specific search page (won't stop on known tournaments):
PYTHONPATH=. .venv/bin/python scripts/scrape_mtgtop8_tournaments.py --formats modern --max-age-days 730 --limit 0 --start-page 373
```

### Flags

| Flag | Default | Meaning |
|---|---|---|
| `--formats` | `modern,commander` | Comma-separated formats. Recognised: `modern` (MO), `commander`/`cEDH` (cEDH), `duel` (Duel Commander / EDH). Run one format per invocation. |
| `--limit` | `10` | Max tournaments per format; `0` = all. |
| `--max-age-days` | none | Only tournaments newer than this many days (e.g. `730` = last 2 years). This is the sweep cutoff. |
| `--pages` | `0` | Max search pages per format; `0` = keep going until events run out or the age cutoff is reached. |
| `--start-page` | `1` | Search page to begin at. `1` = incremental (stops at the first already-known tournament); `>1` = backfill from that page, skipping known tournaments but continuing to the cutoff. |
| `--page-delay` | `1.0` | Base seconds between search pages. |
| `--fetch-delay` | `1.0` | Base seconds between event-page fetches. |
| `--sqlite` | catalog DB | Override to a single shared DB (or `none` to skip). |

### Adaptive rate-limit backoff

The delays are just a **base**. If a request gets rate-limited (connection reset / timeout),
the whole run slows down automatically: **1s → 2s → 4s → 6s → 8s → 10s**. If requests still
fail at 10s, the run stops gracefully ("rate-limited out — retry another day") and everything
saved so far stays in the DB. After 20 consecutive successes the delay eases back to the base.

### Resume

Discovery is DB-backed: tournaments already in the catalog table are skipped, so an
interrupted run (Ctrl+C, crash, rate-limit out) simply resumes on the next run. To continue a
deep sweep that got interrupted mid-way, pass `--start-page` close to where it stopped (it
re-walks from that page without stopping on known tournaments).

#### Outputs / companion tables

Per tournament the catalog DB stores `name`, `format`, `date`, `players`, `level`,
`status` (`open` → `in_progress` → `done`), `total_decks` (the deck count MTGTop8 lists) and
`metadata.source_url`. The `tournament_decks` table tracks per-deck progress
(`pending`/`scraped`/`failed`/`skipped`) so the deck-scraping pass (next step, from each
tournament's `source_url`) can resume per tournament and stop the current deck on interrupt.

## Why so many Commander decks look suspicious

mtgdecks.net sources some tournaments from the Hareruya deck API
(`api.deck.hareruyamtg.com`), and for a number of those (e.g. the GachiComma cEDH
events) it renders the **wrong card list** for a deck slot — a slot that is really a
Commander deck is shown as a 60-card Modern/singleton mangled list. Those get flagged by
`card_check` (they look non-singleton / too-basic-heavy) even though the *source* is a
valid Commander deck.

`hareruya-deck <id>` fetches the authoritative list from the Hareruya API so you can compare
against what's stored. E.g. for the GachiComma cEDH Command Fest 2026 Yokohama Commander
event, `python hareruya-deck 1396331` returns the real Muto Akira "Derevi, Empyrial
Tactician" Commander deck (99 singleton + Derevi), where mtgdecks.net stored a mangled
alternative.

Example — scrape one deck (prints the list and fixes the DB row):

```bash
.venv/bin/python scripts/scrape_mtgdecks.py --deck \
  https://mtgdecks.net/Modern/eldrazi-tron-decklist-by-manuel-maesano-2523389
```

Example — re-verify and repair the first 200 stored Modern decks:

```bash
.venv/bin/python scripts/scrape_mtgdecks.py --force --formats modern --limit 200
```

Example — list suspicious decks (write both list files), then only re-scrape those:

```bash
.venv/bin/python scripts/scrape_mtgdecks.py --list-suspicious --formats modern,commander
.venv/bin/python scripts/scrape_mtgdecks.py --force --only-suspicious --formats modern,commander --limit 0
```

### Modern / Commander workflow (suspicious decks → inspect → re-scrape)

All commands run from the `mtg-scraper` directory. `source .venv/bin/activate` once so
`python`/`pip` use the venv (or call `.venv/bin/python` directly).

**1. Find the suspicious decks and write the list files**

```bash
.venv/bin/python scripts/scrape_mtgdecks.py --list-suspicious --formats modern,commander
# -> var/output/suspicious_modern.txt      (deck URLs with >30 basics / >4 copies)
# -> var/output/suspicious_commander.txt   (deck URLs with >40 basics / >1 copy)
```

(You can also query the DBs directly once `card_check` is backfilled — `--list-suspicious`
backfills it automatically:

```bash
sqlite3 data/decks/modern/decks.db "SELECT id, url FROM decks WHERE json_extract(card_check,'\$.suspicious')=1;"
sqlite3 data/decks/commander/decks.db "SELECT id, url FROM decks WHERE json_extract(card_check,'\$.suspicious')=1;"
```)

**2. See what was actually scraped & stored for a specific URL** (no live fetch)

```bash
source .venv/bin/activate
python deck-lookup "https://mtgdecks.net/Modern/your-deck-url"
# prints: name, format, suspicious, then MAINDECK and SIDEBOARD as "2x Card"
```

(`deck-lookup` is a lightweight wrapper around `mtg.deck.db.deck_by_url`. Mind the hyphen —
it's `deck-lookup`, not `deck lookup`.)

**2b. Preview what the scraper WOULD scrape from a URL** (live fetch, prints but doesn't write)

```bash
python deck-preview "https://mtgdecks.net/Commander/edric-spymaster-of-trest-decklist-by-yoshida-toshiyuki-3074490"
# shows the freshly-scraped MAINDECK / SIDEBOARD + the suspicious flag, no DB write
```

Use `deck-lookup` to see what was stored, and `deck-preview` to see what scraping the
source *now* would produce — the difference is usually the corrupt stored row.

**3. Re-scrape just the suspicious decks to fix them**

```bash
# option A — re-derive the suspicious set from the DB and re-scrape those
.venv/bin/python scripts/scrape_mtgdecks.py --force --only-suspicious --formats modern,commander --limit 0

# option B — re-scrape exactly the URLs already written in a suspicious list file
.venv/bin/python scripts/scrape_mtgdecks.py --force --urls-file var/output/suspicious_modern.txt \
     --formats modern --limit 0
```

A plain full re-scrape from scratch (what you've been running) is still available and
re-scrapes every deck:

```bash
.venv/bin/python scripts/scrape_mtgdecks.py --formats modern --max-age-days 730 --limit 0
.venv/bin/python scripts/scrape_mtgdecks.py --formats commander --max-age-days 730 --limit 0
```

> Note: the Commander suspicious list is much larger than Modern: a large share of the
> previously-scraped Commander rows were stored as mangled/non-singleton lists, so a full
> Commander re-scrape (~30k decks) can take a long time at the default `--delay`.

Example — all decks of the 2 newest Modern tournaments:

```bash
.venv/bin/python scripts/scrape_mtgdecks.py --formats modern --tournaments 2 --limit 0
```

Example — all decks of the last 2 years of Modern tournaments (tiered cap each):

```bash
.venv/bin/python scripts/scrape_mtgdecks.py --formats modern --max-age-days 730 --limit 0
```

Outputs:

* `$MTG_DATA_DIR/decks/<format>/decks.db` — one SQLite deck DB (tournaments +
  decks tables) per scraped format. `--formats modern,commander` writes
  `data/decks/modern/decks.db` and `data/decks/commander/decks.db`; with an
  explicit `--sqlite <path>` everything shares that one file instead.
* `var/output/decks/` — one `.json` file per deck (metadata + decklist), e.g.
  `var/output/decks/modern_Mont_Weekly_Modern_Mont_CardShop_*.json`
* `var/output/deckdb_mtgdecks.jsonl` — one JSON line per deck (deck DB dump)

Every deck also carries a `card_rules` metadata check (`metadata.card_rules`) that
flags suspicious card amounts. It records `basic_lands`, the format's `max_copies`
(1 in Commander, 4 elsewhere) and `basic_lands_threshold`, and sets `suspicious`
(+ a human-readable `issues` list) if a deck has too many basic lands — **Modern
> 30**, **Commander > 40** — or exceeds the per-card copy limit. This survives into
the deck DB and is shown as a warning in the mtg-builder deck page.

### Troubleshooting

* `--check-auth` says "session blocked by a Cloudflare challenge" → run
  `--login` and solve the check, or redo the copy-profile flow.
* "Sorry, you have been blocked" during login or scraping → the browser's
  identity is blocked. `--reset-profile`, then redo 2a (or 2b). If it
  persists, wait for the block to expire and raise `--delay`.
* "Chrome is currently using profile ..." → a Chrome window (yours or the
  scraper's) still has the profile open — close it and retry.
* The login page never appears after warm-up / tabs close themselves →
  extensions in the copied profile are closing the automated tabs; retry,
  or disable extensions in the copied profile.

github inital project: https://github.com/mazz3rr/mtg , now forked to mtg-scraper:
### Update

TMNT almost killed this project.

### Description

This is a hobby project.

It started as a card data scraping from `MTG Goldfish`. Then, some JumpIn! packets info scraping 
was added. Then, there was some play with Limited data from [17lands](https://www.17lands.com) when 
I thought I had to bear with utter boringness of that format (before the dawn of Golden Packs on 
Arena) [_This part has been deprecated and moved to [archive](https://github.com/z33kz33k/mtg/tree/2d5eb0c758953d38ac51840ed3e49c2c25b4fe91/mtgcards/archive) package_]. Then, I discovered I 
don't need to scrape anything because [Scryfall](https://scryfall.com).

Then, I quit (Arena).

Now, the main focus is `deck` and `yt` packages (parsing data on youtubers' decks from 
YT videos descriptions).

### What works

* Scryfall data management via downloading bulk data with 
  [scrython](https://github.com/NandaScott/Scrython) and wrapping it in convenient abstractions
* Scraping YouTube channels for decklist-featuring video descriptions (or author's comments) - using 
  no less than four Python libraries to avoid bothering with Google APIs: 
    * [scrapetube](https://github.com/dermasmid/scrapetube),
    * [pytubefix](https://github.com/JuanBindez/pytubefix),
    * [youtubesearchpython](https://github.com/alexmercerind/youtube-search-python), 
    * [youtube-comment-downloader](https://github.com/egbertbouman/youtube-comment-downloader) 
* Parsing those descriptions (or author's comments) for decks:    
    * Pasted text decklists in Arena/MTGO format are parsed into Deck objects
    * Links to decklist sites are scraped into Deck objects. 43 sites are supported so far:
        * [17Lands](https://www.17lands.com)
        * [Aetherhub](https://aetherhub.com)
        * [Archidekt](https://archidekt.com)
        * [CardBoard Live](https://cardboard.live)
        * [Cardhoarder](https://www.cardhoarder.com)
        * [Cardsrealm](https://mtg.cardsrealm.com/en-us/)
        * [ChannelFireball](https://www.channelfireball.com)
        * [Deckbox](https://deckbox.org)
        * [Deckstats](https://deckstats.net)
        * [Draftsim](https://draftsim.com)
        * [EDHREC](https://edhrec.com)
        * [Flexslot](https://flexslot.gg)
        * [Goldfish](https://www.mtggoldfish.com)
        * [Hareruya](https://www.hareruyamtg.com/en/)
        * [MagicVille](https://magic-ville.com/fr/index.php)
        * [ManaBox](https://manabox.app)
        * [ManaStack](https://manastack.com/home)
        * [Manatraders](https://www.manatraders.com)
        * [Melee.gg](https://melee.gg)
        * [Moxfield](https://www.moxfield.com)
        * [MTGArena.Pro](https://mtgarena.pro)
        * [MTGAZone](https://mtgazone.com)
        * [MTGDecks.net](https://mtgdecks.net)
        * [MTGJSON](https://mtgjson.com)
        * MTGMeta.io _(defunct, scraped via Wayback Machine)_
        * [MTGSearch.it](https://mtgsearch.it)
        * [MTGStocks](https://www.mtgstocks.com)
        * [MTGOTraders](https://www.mtgotraders.com/store/index.html)
        * [MTGTop8](https://mtgtop8.com/index)
        * [MTGVault](https://www.mtgvault.com)
        * [PauperMTG](https://paupermtg.com)
        * [PennyDreadfulMagic](https://pennydreadfulmagic.com)
        * [PlayingMTG](https://playingmtg.com)
        * [Scryfall](https://scryfall.com)
        * [StarCityGames](https://starcitygames.com)
        * [Streamdecker](https://www.streamdecker.com/landing)
        * [TappedOut](https://tappedout.net)
        * [TCDecks](https://www.tcdecks.net/index.php)
        * [TCGPlayer](https://infinite.tcgplayer.com)
        * [TCGRocks](https://tcgrocks.com)
        * [TopDeck](https://topdeck.gg)
        * [TopDecked](https://www.topdecked.com)
        * [Untapped](https://mtga.untapped.gg)
    * 2 sites are only partially supported (parsing logic in place, too hostile for being scraped):
        * [LigaMagic](https://www.ligamagic.com.br/?view=home)
        * [MTGCircle](https://mtgcircle.com)
    * 4 more decklist sites in plans 
    * Both Aetherhub decklist types featured in YT videos are supported: regular deck and write-up deck
    * Both Archidekt decklist types featured in YT videos are supported: regular deck and snapshot deck
    * Both EDHREC decklist types featured in YT videos are supported: preview deck and average deck
    * Both MTGCircle decklist types featured in YT videos are supported: video deck and regular deck
    * All Untapped decklist types featured in YT videos are supported: regular, profile and meta deck
    * Both old TCGPlayer site and TCGPlayer Infinite are supported
    * Both international and native Hareruya sites are supported 
    * All those mentioned above work even if they are behind shortener links and need unshortening first
    * Sites that need it are scraped using [Selenium](https://github.com/SeleniumHQ/Selenium)
    * Link trees posted in descriptions/comments are expanded
    * Links to pastebin-like services (like [Amazonian](https://www.youtube.com/@Amazonian) does)
      , Patreon posts and Google Docs documents are expanded too and further parsed for decks
    * If nothing is found in the video's description (incl. title), then the author's comments are parsed
    * Deck's name and format are derived (from a video's title, description and keywords) if not readily available
    * Foreign cards and other that cannot be found in the downloaded Scryfall bulk data are looked 
      up with queries to the Scryfall API
    * Individual decklist URLs/HTML tags/JSON data are extracted from container pages and further processed for decks. 
      These include:
        * Aetherhub users, events and articles
        * Archidekt folders and users
        * [CardKingdom](https://blog.cardkingdom.com) articles and authors 
        * [Cardmarket](https://www.cardmarket.com/) articles and writers
        * Cardsrealm profiles, folders, tournaments, articles, authors and article searches
        * ChannelFireball players, articles and authors
        * [Commander's Herald](https://commandersherald.com) articles and authors
        * [CoolStuffInc](https://www.coolstuffinc.com) articles and authors
        * [CyclesGaming](https://cyclesgaming.com) articles
        * Deckbox users and events
        * Deckstats users
        * Draftsim articles and authors
        * EDHREC authors, articles and article searches
        * [EDHTop16](https://edhtop16.com) tournaments and commanders
        * Flexslot sideboards, articles and users
        * Goldfish tournaments, players, articles and authors
        * Hareruya events, players, articles and authors
        * LigaMagic events _(with caveats)_
        * MagicVille events and users
        * ManaStack users
        * Manatraders users
        * [Magic.gg](https://magic.gg) events
        * [MagicBlogs.de](https://magicblogs.de) articles
        * Melee.gg profiles and tournaments
        * Moxfield bookmarks, users and deck searches
        * MTGAZone articles and authors
        * MTGCircle articles
        * MTGDecks.net tournaments and articles
        * MTGMeta.io tournaments and articles _(defunct, scraped via Wayback Machine)_
        * [MTGO](https://www.mtgo.com/en/mtgo) events
        * [MTGRocks](https://mtgrocks.com) articles and authors
        * MTGStocks articles
        * MTGTop8 events
        * MTGVault users
        * [Pauperwave](https://www.pauperwave.com) articles
        * PennyDreadfulMagic competitions and users
        * PlayingMTG tournaments and articles
        * StarCityGames events, players, articles and author's decks databases
        * Streamdecker users
        * TappedOut users, folders, and user folders
        * TCDecks events
        * TCGPlayer (old-site) players
        * TCGPlayer Infinite players, authors, author searches, author deck panes, events and articles
        * TopDeck.gg brackets and profiles
        * Untapped profiles
        * [WotC (official MTG site)](https://magic.wizards.com/en) articles
    * 96 container pages in total with 22 more in plans
* Assessing the meta:
    * Goldfish
    * MGTAZone 
    * (others in plans)
* Exporting decks into [XMage](https://xmage.today) .dck format, [Forge MTG](https://github.com/Card-Forge/forge) .dck format or Arena 
  decklist saved into a .txt file - with autogenerated, descriptive filenames based on scraped deck's 
  metadata
* Importing back into a Deck from those formats
* Export/import to other formats in plans
* Dumping data to JSON
* Semi-automatic discovery of new channels
* I compiled a list of **over 2.5k** YT channels that feature decks in their descriptions and successfully 
  scraped them (at least 25 videos deep) so this data only waits to be creatively used now!

### How it looks in a Google Sheet
![Most popular channels](assets/channels.jpg)

### Scraped decks breakdown
**28th Oct 2025**
| No | Format | Count | Percentage |
|:---|:-----|------:|-----------:|
| 1  | commander       | 86842 |    36.44 % |
| 2  | standard        | 55613 |    23.33 % |
| 3  | modern          | 26632 |    11.17 % |
| 4  | pauper          | 15851 |     6.65 % |
| 5  | pioneer         | 13835 |     5.80 % |
| 6  | legacy          |  7460 |     3.13 % |
| 7  | brawl           |  7037 |     2.95 % |
| 8  | historic        |  3734 |     1.57 % |
| 9  | undefined       |  3353 |     1.41 % |
| 10 | duel            |  2553 |     1.07 % |
| 11 | explorer        |  2519 |     1.06 % |
| 12 | vintage         |  2500 |     1.05 % |
| 13 | timeless        |  2301 |     0.97 % |
| 14 | paupercommander |  2192 |     0.92 % |
| 15 | premodern       |  1658 |     0.70 % |
| 16 | irregular       |  1514 |     0.64 % |
| 17 | alchemy         |  1344 |     0.56 % |
| 18 | oathbreaker     |   408 |     0.17 % |
| 19 | penny           |   338 |     0.14 % |
| 20 | standardbrawl   |   328 |     0.14 % |
| 21 | gladiator       |   137 |     0.06 % |
| 22 | oldschool       |   108 |     0.05 % |
| 23 | future          |    60 |     0.03 % |
| 24 | predh           |    13 |     0.01 % |
|  | TOTAL           | 238330 | 100.00 %|

| No | Source | Count | Percentage |
|:---|:-----|------:|-----------:|
| 1  | moxfield.com           | 94542 |    39.67 % |
| 2  | mtgo.com               | 30335 |    12.73 % |
| 3  | arena.decklist         | 20875 |     8.76 % |
| 4  | mtggoldfish.com        | 16764 |     7.03 % |
| 5  | aetherhub.com          | 13573 |     5.70 % |
| 6  | mtgdecks.net           |  8691 |     3.65 % |
| 7  | topdeck.gg             |  8504 |     3.57 % |
| 8  | archidekt.com          |  7924 |     3.32 % |
| 9  | mtg.cardsrealm.com     |  4885 |     2.05 % |
| 10 | mtgcircle.com          |  4669 |     1.96 % |
| 11 | mtga.untapped.gg       |  4573 |     1.92 % |
| 12 | tcgplayer.com          |  4012 |     1.68 % |
| 13 | melee.gg               |  3910 |     1.64 % |
| 14 | tappedout.net          |  2051 |     0.86 % |
| 15 | streamdecker.com       |  1950 |     0.82 % |
| 16 | mtgtop8.com            |  1818 |     0.76 % |
| 17 | magic.gg               |  1783 |     0.75 % |
| 18 | hareruyamtg.com        |  1030 |     0.43 % |
| 19 | magic.wizards.com      |   772 |     0.32 % |
| 20 | mtgazone.com           |   768 |     0.32 % |
| 21 | deckstats.net          |   636 |     0.27 % |
| 22 | flexslot.gg            |   573 |     0.24 % |
| 23 | starcitygames.com      |   536 |     0.22 % |
| 24 | pauperwave.com         |   333 |     0.14 % |
| 25 | pennydreadfulmagic.com |   319 |     0.13 % |
| 26 | scryfall.com           |   294 |     0.12 % |
| 27 | cardmarket.com         |   287 |     0.12 % |
| 28 | magic-ville.com        |   227 |     0.10 % |
| 29 | topdecked.com          |   223 |     0.09 % |
| 30 | edhrec.com             |   206 |     0.09 % |
| 31 | manabox.app            |   178 |     0.07 % |
| 32 | channelfireball.com    |   171 |     0.07 % |
| 33 | coolstuffinc.com       |   134 |     0.06 % |
| 34 | paupermtg.com          |   134 |     0.06 % |
| 35 | mtgsearch.it           |   106 |     0.04 % |
| 36 | manatraders.com        |   103 |     0.04 % |
| 37 | tcdecks.net            |    80 |     0.03 % |
| 38 | mtgstocks.com          |    50 |     0.02 % |
| 39 | cyclesgaming.com       |    49 |     0.02 % |
| 40 | commandersherald.com   |    43 |     0.02 % |
| 41 | manastack.com          |    40 |     0.02 % |
| 42 | mtgmeta.io             |    38 |     0.02 % |
| 43 | deckbox.org            |    36 |     0.02 % |
| 44 | cardhoarder.com        |    25 |     0.01 % |
| 45 | mtgvault.com           |    25 |     0.01 % |
| 46 | app.cardboard.live     |    19 |     0.01 % |
| 47 | draftsim.com           |    16 |     0.01 % |
| 48 | 17lands.com            |    11 |     0.00 % |
| 49 | magicblogs.de          |     4 |     0.00 % |
| 50 | mtgarena.pro           |     3 |     0.00 % |
| 51 | mtgotraders.com        |     1 |     0.00 % |
| 52 | playingmtg.com         |     1 |     0.00 % |
|  | TOTAL                  | 238330 | 100.00 %|
