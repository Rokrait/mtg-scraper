# Cardmarket preconstructed-deck scraper

This scraper collects currently available physical products from Cardmarket's
Magic **Preconstructed Decks** category. It discovers the expansion IDs from
Cardmarket, visits each expansion page, follows pagination, and records each
product's Cardmarket URL and starting “From” price.

It does not scrape Arena-only products. The Cardmarket filter used is:

- category: `Preconstructed Decks` (`idCategory=18`)
- availability: available products only (`onlyAvailable=on`)
- order: release date, oldest first (`sortBy=date_asc`)

## Where to run it

Run every command from the scraper repository root:

```text
/Users/josh_mac/personal/mtg/mtg-scraper
```

In a new terminal:

```bash
cd /Users/josh_mac/personal/mtg/mtg-scraper
```

## First-time setup

The repository already has a virtual environment at `.venv`. If it does not
exist, create it first with **Python 3.13** (`brew install python@3.13` on
macOS), so the pinned wheels resolve:

```bash
python3.13 -m venv .venv
```

Activate it and install the repository dependencies:

```bash
source .venv/bin/activate
python -m pip install -r requirements.txt
```

The scraper uses the installed Google Chrome application, so the bundled
Playwright Chromium browser is not required for the automatic mode.

## Recommended command: launch and close Chrome automatically

From the repository root, with the virtual environment activated, run:

```bash
PYTHONPATH=. python scripts/scrape_cardmarket_precons.py \
  --launch-chrome \
  --browser-wait 10 \
  --challenge-wait 300 \
  --delay 2 \
  --output var/output/cardmarket_preconstructed_decks.json
```

If you do not want to activate the virtual environment, use its Python
executable directly:

```bash
cd /Users/josh_mac/personal/mtg/mtg-scraper

PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precons.py \
  --launch-chrome \
  --browser-wait 10 \
  --challenge-wait 300 \
  --delay 2 \
  --output var/output/cardmarket_preconstructed_decks.json
```

`--launch-chrome` launches the installed Google Chrome with the persistent
profile `var/cardmarket-chrome-profile`. When the scrape finishes, the script
closes only the Chrome process that it launched. It does not close a separate
Chrome session that was already running.

## Cloudflare verification

The automatic mode opens a visible Chrome window. If Cardmarket presents a
Cloudflare challenge:

1. Complete the “verify you are human” step in the visible Chrome window.
2. Leave the scraper running.
3. The scraper waits up to 300 seconds, then reads the rendered page.

The relevant timing options are:

- `--browser-wait 10`: wait 10 seconds after each expansion/page navigation
  before reading the product grid.
- `--challenge-wait 300`: wait up to five minutes for manual verification.
- `--challenge-wait 0`: wait indefinitely for manual verification.
- `--delay 2`: wait two seconds between Cardmarket requests.

If Cardmarket is slow, increase `--browser-wait` or `--challenge-wait`. Use
`--challenge-wait 0` when you want the process to remain open until you solve
the challenge yourself.
Do not use `--headless` when manual verification is required.

## Output

The full run creates exactly one file:

```text
var/output/cardmarket_preconstructed_decks.json
```

There is one entry per expansion. Products are nested inside that expansion;
there is no duplicate top-level product list and no separate JSON file per
expansion:

```json
{
  "expansions": [
    {
      "id": "1718",
      "name": "Aether Revolt",
      "url": "https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks?...",
      "pages": 1,
      "scraped": true,
      "scraped_at": "2026-09-29T12:58:34+00:00",
      "products": [
        {
          "name": "\"Ajani, Valiant Protector\" Planeswalker Deck",
          "display_name": "Aether Revolt: \"Ajani, Valiant Protector\" Planeswalker Deck",
          "expansion_id": "1718",
          "expansion_name": "Aether Revolt",
          "url": "https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks/Aether-Revolt-Ajani-Valiant-Protector-Planeswalker-Deck",
          "price_from": "13,00 €",
          "price_eur": 13.0,
          "available": true
        }
      ]
    }
  ]
}
```

After each expansion, the log reports the number of available decks and
overall progress, for example:

```text
INFO Scraped 2 available decks from Aether Revolt (1718) [1/213]
INFO Scraped 4 available decks from Alara Reborn (108) [2/213]
```

Expansions with no available products remain in the file with
`"products": []`. This keeps the complete Cardmarket expansion inventory,
including expansions that currently have only Commander products or no
matching products.

The file is a resumable checkpoint. Before scraping begins, it contains every
discovered expansion with `"scraped": false`. After each expansion finishes,
the scraper atomically rewrites the same JSON file and marks that expansion
with `"scraped": true`. If the program crashes or is interrupted, run the
same command again: completed expansions are skipped and the next incomplete
expansion continues. Only an explicit `"scraped": true` flag can cause a skip;
expansion metadata alone is never treated as a completed product scrape. Use
`--fresh` when you intentionally want to scrape every expansion again.

The `complete` field at the top level is `false` while any expansion remains
unfinished and becomes `true` when all expansions have been scraped.

## Test one expansion first

Before running all expansions, Aether Revolt can be tested with its known
Cardmarket ID:

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precons.py \
  --launch-chrome \
  --browser-wait 10 \
  --challenge-wait 300 \
  --expansions "1718:Aether Revolt" \
  --max-pages 1 \
  --output var/output/cardmarket_aether_revolt.json
```

The expected available products are:

- `Aether Revolt: "Ajani, Valiant Protector" Planeswalker Deck`
- `Aether Revolt: "Tezzeret, Master of Metal" Planeswalker Deck`

## Use an already-running debug-enabled Chrome

Normally, `--launch-chrome` is simpler. If Chrome was already started with
remote debugging, attach to it instead:

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precons.py \
  --browser \
  --chrome-cdp-url http://127.0.0.1:9222 \
  --browser-wait 10 \
  --challenge-wait 300 \
  --delay 2 \
  --output var/output/cardmarket_preconstructed_decks.json
```

The CDP URL must be plain text. Do not include Markdown brackets such as
`[http://127.0.0.1:9222](http://127.0.0.1:9222)` in the shell command.

## Useful options

```text
--launch-chrome                 launch installed Chrome and close it afterward
--chrome-user-data-dir PATH     persistent profile for automatic Chrome mode
--chrome-executable PATH        override the detected Chrome executable
--browser-wait SECONDS          post-navigation render wait
--challenge-wait SECONDS        manual Cloudflare wait limit
--delay SECONDS                 minimum delay between requests
--max-expansions N              test only the first N expansions
--max-pages N                   test only the first N pages per expansion
--expansions ID:NAME,...        scrape specific expansions only
--discover-only                 export expansion IDs without product scraping
--fresh                         ignore the existing checkpoint and start over
--verbose                       show detailed scraper logging
```

Press `Ctrl+C` to stop a run. The automatic Chrome session is cleaned up by
the scraper when it handles the interruption.

Chrome may emit background-service messages such as `DEPRECATED_ENDPOINT` or
`QUOTA_EXCEEDED`. These are Chrome's Google messaging-service logs, not
Cardmarket scraper errors; automatic Chrome mode suppresses those messages so
the scraper log stays focused on scraping progress.

## Update the HTML catalog after scraping

Wait until the JSON contains:

```json
"complete": true
```

Then first run a dry-run from the scraper repository root:

```bash
PYTHONPATH=. .venv/bin/python scripts/update_preconstructed_catalog.py \
  --availability var/output/cardmarket_preconstructed_decks.json \
  --catalog "../mtg-db/data/precon-source/preconstructed-60-catalog.html" \
  --dry-run
```

The dry-run reports how many catalog decks match an available Cardmarket
product and how many are currently unavailable. If those numbers look right,
run the same command without `--dry-run`:

```bash
PYTHONPATH=. .venv/bin/python scripts/update_preconstructed_catalog.py \
  --availability var/output/cardmarket_preconstructed_decks.json \
  --catalog "../mtg-db/data/precon-source/preconstructed-60-catalog.html"
```

The updater creates a `.bak` backup, adds Cardmarket availability and starting
price data to every deck, adds Available/Not available filtering, and adds a
Cardmarket product link when one exists. Unmatched decks keep empty price and
URL fields and are marked not currently available. It refuses incomplete
Cardmarket JSON by default; `--allow-incomplete` exists only for diagnostic
testing and should not be used for the final catalog update.
