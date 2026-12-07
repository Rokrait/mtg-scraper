# Scripts index (detailed)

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
| `shopping_wizard.py` | Shopping-Wizard optimisation: read the offers DB and pick the cheapest sellers for a wants list counting a flat `--shipping` (default 3 EUR) per seller (`--wants-file` or `--links-file`, `--on-top-of` a filled cart, `--shipping-from-db`, `--tracked-from`, `--tracked-shipping`, `--exclude-seller`, `--no-tracked-only-risk`, `--db`, `--shipping`, `--output`, `--languages` (default English), `--iterations`, `--patience`, `--seed`). |
| `cardmarket_cart.py` | Put a wizard plan into the Cardmarket cart of the logged-in Chrome, read the real shipping per seller into `shipping_quotes` and optionally empty the cart again (`--plan`, `--dry-run`, `--quotes-only`, `--empty-after`, `--empty-cart`, `--no-substitute`, `--max-substitute-extra`, `--new-seller-cost`, `--allow-nonempty-cart`, `--max-price-increase`, `--source`, `--list`, `--surprise`, `--retry-wait`); checks the cart against the list (pinned printings, copies), compares the plan with the real cart and stores it as a cart run; never checks out. |
| `cardmarket_best_cart.py` | Plan (`shopping_wizard.py`) and fill (`cardmarket_cart.py`) the cart in up to `--rounds` rounds from an empty cart; a seller whose real shipping is `--surprise` above the plan triggers another round (re-planned, or without the surprise sellers when the plan repeats); the cheapest complete real cart is refilled and copied to `--plans-dir/<name>.json` (`--wants-file`/`--links-file`, `--db`, `--shipping`, `--name`, `--cart-dir`, `--chrome-cdp-url`; other options go to the wizard). |
| `cart_history.py` | Planned vs real of every stored cart run (`[list]`, `--run`, `--limit`) and the shipping seen per seller country or seller (`--shipping`, `--sellers`, `--country`, `--tracked-from`); read-only, no browser. |
| `pick_precons.py` | Pick decks out of `export/precon-all.csv` into `export/precon-pick.csv` for the Shopping Wizard (`--list`, `--deck NAME[=COPIES]`, `--source`, `--output`). |
| `market_service.py` | HTTP job service that runs the two Cardmarket scrapers for the mtg-builder `/market` tab (used by the `market-scraper` Docker container). |
| `scrape_mtgwtf_precons.py` | Scrape preconstructed decklists from mtg.wtf (`--output`, `--set`, `--type`, `--deck-types-only`, `--limit`, `--delay`, `--timeout`, `--fresh`, `--index-only`). |
| `scrape_mtgpics_combos.py` | Scrape the mtgpics.com combo database (`--output`, `--query`, `--delay`, `--timeout`, `--max-pages`, `--fresh`). |
| `scrape_edhrec_combos.py` | Scrape the EDHREC Commander combo database from `json.edhrec.com` (`--output`, `--colors`, `--delay`, `--timeout`, `--max-pages`, `--fresh`, `--verbose`); prints a per-colour completeness summary. |
| `scrape_edhrec.py` | Scrape EDHREC card, tag and list pages from `json.edhrec.com` (`--card`/`--tag`/`--page`, `--variants`, `--db-cards`, `--all-tags`, `--sitemap-only`, `--status`, `--limit`, `--shuffle`, `--refresh`, `--retry-missing`, `--raw`, `--delay`, `--timeout`, `--output-dir`, `--artdb`, `--links-tsv`, `--verbose`). See [`docs/edhrec/scrape.md`](edhrec/scrape.md) and the `just edhrec-*` recipes. |
| `export_edhrec_report.py` | Build a Markdown report plus CSV from scraped EDHREC list/tag pages (`--dir`, `--tag`, `--top`, `-n`, `--min-decks`, `--min-synergy`, `--no-colors`, `--out`). |
| `update_preconstructed_catalog.py` | Merge the Cardmarket availability JSON into the catalog HTML (`--availability`, `--catalog`, `--output`, `--allow-incomplete`, `--dry-run`). |
| `import_decks_to_sqlite.py` | Import exported deck JSONs into per-format SQLite (`--json-dir`, `--db`). |
| `migrate_deck_db.py` | Split a legacy single `data/decks.db` into per-format DBs (`--source`, `--data-dir`, `--overwrite`). |
| `migrate_mtgtop8_decks.py` | Move MTGTop8 decks from the catalog DBs into the paired decks DBs (`--formats`, `--keep-catalog-rows`, `--dry-run`). |
| `archive_mtgdecks.py` | Copy/empty `decks/<fmt>/decks.db` into `decks-mtgdecks.db` (archive + reset) (`--formats`). |
| `deck_stats.py` | Read-only stats for a deck DB (`--db`). |
| `scrape_tournaments.py` | Legacy/alternate JSONL exporter for tournament URLs or the Goldfish modern metagame (`--format`, `--meta`, URLs…). |
| `test.py` | Live-URL validity test for the scrapers (no DB writes). |
| `probe_mtgtop8.py` | Throwaway MTGTop8 probe into `/tmp`. |

Run each script with `--help` for the full option list.
