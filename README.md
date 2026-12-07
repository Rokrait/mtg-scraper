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

Run every command from `mtg-scraper/`. Detailed documentation lives in
[`docs/`](docs); each section below links to it.

## Setup

```bash
python3.13 -m venv .venv
.venv/bin/pip install -r requirements.txt
source .venv/bin/activate          # optional; then plain `python` works
```

`requirements.txt` is pinned for **Python 3.13**. On macOS:
`brew install python@3.13`.

## Cardmarket buying (scrape → plan → cart)

```bash
just chrome                  # start the scraper Chrome once, log in
just scrape export/new3.csv  # scrape offers -> SQLite DB
just refresh export/new3.csv # price update (data older than 1 h)
just plan export/new3.csv    # pick the cheapest sellers -> plan JSON
just cart export/new3.csv    # put the plan into the cart, compare plan vs real
just add export/new3.csv     # refresh + plan + cart
just best export/new3.csv    # plan + fill in up to 3 rounds, keep the cheapest real cart
just replan export/new3.csv  # empty cart, plan with the shipping just learned, fill
just history                 # planned vs real of every cart fill (--run N: details)
just shipping                # shipping seen per country (--sellers --country Austria)
just wants-profile           # one-time: copy your Chrome login (quit Chrome first)
just wishlist                # export the "Wishlist" wants list -> export/<DDMMYY>/Wishlist.json
just wants                   # export every wants list -> export/<DDMMYY>/<list>.json
just wants new next          # export only the named wants lists
just add export/<DDMMYY>/new.json   # buy a scraped wants list (limited-expansion wants included)
just cart-status             # what is in the cart
just empty-cart              # empty the cart
just --list                  # all recipes
```

  
`make` has the same targets: `make scrape LIST=export/new3.csv`,
`make plan LIST=...`, `make cart LIST=...`, `make add LIST=...`, etc. Extra
script options go after the list: `just plan export/new3.csv --shipping 4`.

Every recipe takes the JSON lists `just wants` writes, e.g.
`just add export/051126/new.json`. Plans and cart fills are named after the list,
with its folder as a prefix (`var/output/plans/051126-new.json`), so lists of
different days never overwrite each other; lists directly in `export/` keep their
plain name (`export/new3.csv` -> `new3`).

A list is a **wants file** (`qty name` lines, `qty;name[;link]` rows, or a
`.json` list with optional alternative `printings`) or a **links file** (one
Cardmarket URL per line). A link pins one printing, no link means every
expansion, and several `printings` may cover the same copies in any mix.
`just`/`make` detect the kind automatically.

Direct equivalents (default `--db var/output/cardmarket_offers.db`):

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_offers.py \
  --wants-file export/new3.csv --launch-chrome
PYTHONPATH=. .venv/bin/python scripts/shopping_wizard.py \
  --wants-file export/new3.csv --shipping-from-db --shipping 3.5
PYTHONPATH=. .venv/bin/python scripts/cardmarket_cart.py \
  --plan var/output/plans/new3.json
```

Details: [`docs/cardmarket.md`](docs/cardmarket.md).

## Buying preconstructed decks with the wizard

A Cardmarket deck link (`/Products/Preconstructed-Decks/...`) is an exact
product just like a Singles printing, so the whole wizard (scrape, cheapest
sellers incl. shipping, cart) works on decks. `export/precon-all.csv` lists the
candidate decks as `qty;name;link`; pick the ones to buy and run the normal
recipes:

```bash
PYTHONPATH=. .venv/bin/python scripts/pick_precons.py --list
PYTHONPATH=. .venv/bin/python scripts/pick_precons.py \
  --deck "Enduring Enchantments" --deck "Virtue and Valor"   # -> export/precon-pick.csv
just add export/precon-pick.csv     # or: just scrape / plan / cart
```

Scraping `export/precon-all.csv` once stores every seller's offers, so any
subset (`precon-pick.csv`) can be re-planned without scraping again. Decks are
read without the condition filter (sealed products have none).

## Cardmarket preconstructed decks

Step-by-step Mac guide (profile copy, login, troubleshooting):
[`docs/precon-scraping.md`](docs/precon-scraping.md).

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precons.py \
  --catalog-html "../mtg-db/data/precon-source/cardmarket/page1/Preconstructed Decks _ Cardmarket.html" \
  --browser --output var/output/cardmarket_preconstructed_decks.json
```

`--discover-only` lists expansions; `--launch-chrome` or `--chrome-cdp-url`
drive the logged-in browser. All Cardmarket scrapers share the persistent
profile `var/cardmarket-chrome-profile`. The first run should copy your normal
Chrome profile into it (quit Chrome first); later runs reuse it. If Cardmarket
answers "Please login and retry", the shared fetcher opens the start page,
submits the credentials Chrome pre-filled and retries the page; with no saved
credentials it waits for a manual login. Details:
[`CARDMARKET_PRECON_SCRAPER.md`](CARDMARKET_PRECON_SCRAPER.md#cardmarket-login-and-the-chrome-profile).

```bash
# once, after quitting Chrome: copy your profile (only copies, then exits)
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precons.py \
  --copy-chrome-profile --chrome-profile-name "Default"

# every run
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precons.py \
  --launch-chrome --output var/output/cardmarket_preconstructed_decks.json
```

**Refreshing precon prices for the app:** follow the
[runbook](CARDMARKET_PRECON_SCRAPER.md#runbook-refresh-precon-sealed-prices-and-load-them-into-the-app)
for Chrome setup and the refresh command. A completed full run with
`--refresh-catalog` updates the sibling `mtg-db` checkout automatically.

### Precon prices with the Shopping Wizard's buyer filters

The category scrape above stores only each product's unfiltered "From" price.
`scrape_cardmarket_precon_prices.py` opens every product page with exactly the
Shopping Wizard's buyer filters (seller country/type/reputation, language;
sealed products have no condition) and adds the page's Price Trend, 30-days
average and unfiltered "From". It is resumable and writes atomically:

```bash
# first run only, after quitting Chrome: copy your normal Chrome profile
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precon_prices.py \
  --launch-chrome --copy-chrome-profile --refresh-catalog

# later runs reuse the profile
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precon_prices.py \
  --launch-chrome --refresh-catalog          # or: just precon-prices --launch-chrome --refresh-catalog

# a subset, e.g. after checking a few suspicious pages
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precon_prices.py \
  --launch-chrome --match "Enduring Enchantments"
```

`var/output/cardmarket_precon_prices.json` is consumed by
`mtg-db ingest-precon --prices ...`; prices exclude shipping. A subset run keeps
the previous prices of products it did not visit, and `complete` is only true
after a full run with no challenges/errors. Full details:
[`CARDMARKET_PRECON_SCRAPER.md`](CARDMARKET_PRECON_SCRAPER.md#price-every-product-with-the-shopping-wizards-buyer-filters).

## Cardmarket seller offers and wants lists

```bash
# export your saved Cardmarket wants lists to export/<list>.txt
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_wants.py \
  --launch-chrome --output var/output/cardmarket_wants.json

# search chosen sellers for one wants list
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_user_offers.py \
  --user Iranoctis --user AnotherShop \
  --wants-file export/new.txt --launch-chrome \
  --output var/output/cardmarket_seller_search.json
```

Details: [`docs/cardmarket.md`](docs/cardmarket.md).

## Scryfall bulk data and images

```bash
python3 -m scryfall_fetch fetch-manifest
python3 -m scryfall_fetch resolve --bulk default_cards
python3 -m scryfall_fetch test-download --bulk default_cards --max-bytes 1m
python3 -m scryfall_fetch download-bulk --bulk default_cards
python3 -m scryfall_fetch update --images
python3 -m scryfall_fetch update-images --kind art,normal,printing
python3 -m scryfall_fetch download --kind art,normal,printing
python3 -m scryfall_fetch verify --fix
```

`TYPE` is `unique_artwork`, `default_cards`, `all_cards`, `oracle_tags` or
`art_tags`. Details: [`docs/scryfall.md`](docs/scryfall.md).

## Combo database (mtgpics.com + EDHREC)

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_mtgpics_combos.py
PYTHONPATH=. .venv/bin/python scripts/scrape_edhrec_combos.py --colors colorless
PYTHONPATH=. .venv/bin/python scripts/scrape_edhrec_combos.py   # all 32 colours

cd ../mtg-db && python3 -m mtg_artdb refresh-combos
```

Every command and option (what each does, defaults, run times): the command reference in
[`docs/combo-database.md`](docs/combo-database.md#command-reference-what-does-what).

## eBay MTG auctions

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r ebay/requirements.txt
python -m playwright install chromium

python ebay/mtg_ebay_scraper.py --login
python ebay/mtg_ebay_scraper.py
python ebay/mtg_ebay_scraper.py --refresh
python ebay/mtg_ebay_scraper.py --browser firefox --headful --retries 3
```

Details: [`docs/ebay.md`](docs/ebay.md) and [`ebay/README.md`](ebay/README.md).

## MTGDecks.net (Cloudflare-protected)

```bash
# one-time login (copy-profile is the reliable route; quit Chrome first)
.venv/bin/python scripts/scrape_mtgdecks.py --reset-profile
.venv/bin/python scripts/scrape_mtgdecks.py --copy-profile
.venv/bin/python scripts/scrape_mtgdecks.py --login
.venv/bin/python scripts/scrape_mtgdecks.py --check-auth

# scrape
.venv/bin/python scripts/scrape_mtgdecks.py --formats modern --max-age-days 730 --limit 0
.venv/bin/python scripts/scrape_mtgdecks.py --formats modern --tournaments 2 --limit 0

# repair / inspect
.venv/bin/python scripts/scrape_mtgdecks.py --list-suspicious --formats modern,commander
.venv/bin/python scripts/scrape_mtgdecks.py --force --only-suspicious --formats modern,commander --limit 0
.venv/bin/python scripts/scrape_mtgdecks.py --force --urls-file var/output/suspicious_modern.txt --formats modern
.venv/bin/python scripts/scrape_mtgdecks.py --deck "<deck-url>"
.venv/bin/python scripts/scrape_mtgdecks.py --inspect-url "<deck-url>"

# helpers (repo root)
python deck-lookup "<deck-url>"    # what is stored
python deck-preview "<deck-url>"   # what a live scrape would store
python hareruya-deck <deck-id>     # authoritative Hareruya list
```

Details: [`docs/mtgdecks.md`](docs/mtgdecks.md).

## MTGTop8 tournaments and decks

```bash
# paper tournament catalog (incremental, newest first)
PYTHONPATH=. .venv/bin/python scripts/scrape_mtgtop8_tournaments.py \
  --formats modern --max-age-days 730 --limit 0

# backfill from a specific search page
PYTHONPATH=. .venv/bin/python scripts/scrape_mtgtop8_tournaments.py \
  --formats modern --max-age-days 730 --limit 0 --start-page 373

# scrape decks (standalone)
PYTHONPATH=. .venv/bin/python scripts/scrape_mtgtop8.py --formats modern --limit 20
# scrape every deck of the catalogued tournaments
PYTHONPATH=. .venv/bin/python scripts/scrape_mtgtop8_decks.py --formats modern --limit 0
```

Details: [`docs/mtgtop8-tournaments.md`](docs/mtgtop8-tournaments.md).

## Deck DB maintenance

```bash
PYTHONPATH=. .venv/bin/python scripts/import_decks_to_sqlite.py --json-dir var/output/decks
PYTHONPATH=. .venv/bin/python scripts/migrate_deck_db.py --source data/decks.db
PYTHONPATH=. .venv/bin/python scripts/migrate_mtgtop8_decks.py --formats modern,commander
PYTHONPATH=. .venv/bin/python scripts/archive_mtgdecks.py --formats modern,commander
PYTHONPATH=. .venv/bin/python scripts/deck_stats.py --db ../mtg-db/data/decks/modern/decks.db
```

## Diagnostics

```bash
PYTHONPATH=. .venv/bin/python scripts/test.py
PYTHONPATH=. .venv/bin/python scripts/probe_mtgtop8.py
PYTHONPATH=. .venv/bin/python scripts/scrape_tournaments.py --help
```

## Tests

```bash
just test
# or
PYTHONPATH=. .venv/bin/python -m pytest -q tests --deselect tests/test_bulk.py::test_download
```

## Scripts index

Run any script with `--help` for all options. The full option table is in
[`docs/scripts-index.md`](docs/scripts-index.md).

| Script | What it does |
| --- | --- |
| `scryfall_fetch` | Download/verify Scryfall bulk data and card images. |
| `scrape_cardmarket_precons.py` | Cardmarket preconstructed-deck availability. |
| `scrape_cardmarket_user_offers.py` | Search chosen Cardmarket sellers' Singles offers. |
| `scrape_cardmarket_wants.py` | Export your Cardmarket wants lists. |
| `scrape_cardmarket_offers.py` | Scrape every offer for a wants list into the Shopping-Wizard DB. |
| `shopping_wizard.py` | Pick the cheapest sellers, counting shipping. |
| `cardmarket_cart.py` | Fill the Cardmarket cart from a wizard plan and read real shipping. |
| `cardmarket_best_cart.py` | Plan + fill the cart in rounds, re-planning after shipping surprises; keeps the cheapest real cart. |
| `cart_history.py` | Planned vs real cart history; shipping seen per seller and country. |
| `market_service.py` | HTTP job service for mtg-builder's `/market` tab. |
| `scrape_mtgdecks.py` | Scrape MTGDecks.net tournament decks. |
| `scrape_mtgtop8.py` | Scrape MTGTop8 decks. |
| `scrape_mtgtop8_tournaments.py` | Build the MTGTop8 paper-tournament catalog. |
| `scrape_mtgtop8_decks.py` | Scrape every deck of the catalogued tournaments. |
| `scrape_mtgwtf_precons.py` | Scrape preconstructed decklists from mtg.wtf. |
| `scrape_mtgpics_combos.py` | Scrape the mtgpics.com combo database. |
| `scrape_edhrec_combos.py` | Scrape the EDHREC Commander combo database from `json.edhrec.com` (32 colour identities, per-colour completeness check). |
| `update_preconstructed_catalog.py` | Merge Cardmarket availability into the precon catalog. |
| `import_decks_to_sqlite.py` | Import exported deck JSONs into per-format SQLite. |
| `migrate_deck_db.py` | Split a legacy single deck DB into per-format DBs. |
| `migrate_mtgtop8_decks.py` | Move MTGTop8 decks into the paired decks DBs. |
| `archive_mtgdecks.py` | Archive/empty a format's deck DB. |
| `deck_stats.py` | Read-only stats for a deck DB. |
| `scrape_tournaments.py` | Legacy tournament / Goldfish metagame JSONL exporter. |
| `test.py` | Live-URL validity test for the scrapers (no DB writes). |
| `probe_mtgtop8.py` | Throwaway MTGTop8 probe into `/tmp`. |
| `update.py` | Refresh the wiki species + Scryfall lookup caches. |

## Data layout

- Tournament decks/tournaments → `mtg-db/data/decks/<source>/<format>/decks.db`
  and `mtg-db/data/tournaments/...` (`$MTG_DATA_DIR` overrides; default is the
  sibling `../mtg-db/data`).
- Scryfall bulk + images → `mtg-db/data/`.
- Precon catalog / Cardmarket checkpoints → `mtg-db/data/precon-source/`.
- Combo scrapes → `var/output/mtgpics_combos.json` and
  `var/output/edhrec_combos.json`, then `mtg-db/data/combos/combos.db`.
- Caches, logs and JSON exports → this repo's `var/`.

## Detailed documentation

- [`docs/cardmarket.md`](docs/cardmarket.md) — buying workflow, offers DB,
  filters, precons, seller search, wants export, cart.
- [`docs/scryfall.md`](docs/scryfall.md) — bulk types, downloads, images.
- [`docs/combo-database.md`](docs/combo-database.md) — combo scraper and ingest.
- [`docs/ebay.md`](docs/ebay.md) — eBay watchlist scraper.
- [`docs/mtgdecks.md`](docs/mtgdecks.md) — auth setup, flags, repairs,
  suspicious-deck workflow, troubleshooting.
- [`docs/mtgtop8-tournaments.md`](docs/mtgtop8-tournaments.md) — tournament
  catalog, backoff and resume.
- [`docs/scripts-index.md`](docs/scripts-index.md) — every script and its
  options.
- [`docs/project.md`](docs/project.md) — project background, supported sites,
  deck statistics.
