# Cardmarket preconstructed-deck scraper

For a step-by-step Mac guide with profile copy, login and troubleshooting, see
[`docs/precon-scraping.md`](docs/precon-scraping.md).

This scraper collects currently available physical products from Cardmarket's
Magic **Preconstructed Decks** category. It discovers the expansion IDs from
Cardmarket, visits each expansion page, follows pagination, and records each
product's Cardmarket URL and starting “From” price.

It does not scrape Arena-only products. The Cardmarket filter used is:

- category: `Preconstructed Decks` (`idCategory=18`)
- availability: available products only (`onlyAvailable=on`)
- order: release date, oldest first (`sortBy=date_asc`)

## Runbook: refresh precon sealed prices and load them into the app

This is the complete, repeatable procedure. Everything else in this file is
reference detail.

**What it does:** re-reads Cardmarket's *Preconstructed Decks* category (which
products exist), then opens every product page with the Shopping Wizard's buyer
filters (seller countries, seller type, reputation, English; shipping not
included) and records the cheapest offer, the median of the 3 cheapest, the
offer count, Price Trend, 30-days average and the unfiltered "From". mtg-db
then writes the prices into `data/precon/<format>/precon.db`, and the precon
pages in mtg-builder show them with source, offer count and date.

**Time:** about 8 s per product; ~820 products take roughly 2 hours. Run it on
the Mac (Cardmarket needs the real Chrome); keep the Chrome window open.

### One-time setup

1. Python environment (once): see [First-time setup](#first-time-setup).
2. **Scraper Chrome profile with your Cardmarket login.** The scraper cannot
   drive your everyday Chrome (since Chrome 136, remote control of the default
   profile is refused), so it uses its own profile
   `var/cardmarket-chrome-profile`. Give it your login once, either way:
   * **copy your normal Chrome profile** (cookies, saved passwords, history):
     find the profile in your normal Chrome under `chrome://version` →
     *Profile Path* (`…/Default` or `…/Profile 1`), **quit Chrome completely
     (Cmd+Q)**, then run (this only copies, then exits):
     ```bash
     cd ~/personal/mtg/mtg-scraper && source .venv/bin/activate
     PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py --copy-chrome-profile --chrome-profile-name "Default"
     ```
     (`--reset-chrome-profile` deletes the scraper profile first if you want a
     clean copy.)
   * **or log in once by hand** in the Chrome window the first scrape opens
     ("No saved credentials were pre-filled … Log in in the open browser").
     The scraper profile keeps the session and the saved password; later runs
     log in automatically.

### Every refresh (3 steps)

```bash
# 1) scrape: re-read the catalog from scratch, then price every product
cd ~/personal/mtg/mtg-scraper && source .venv/bin/activate
PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py --launch-chrome --refresh-catalog

# 2) load into mtg-db (stop the backend so nobody reads precon.db while it is rewritten)
cd ~/personal/mtg/mtg-builder && docker compose stop backend
cd ~/personal/mtg/mtg-db && .venv/bin/python -m mtg_artdb ingest-precon
cd ~/personal/mtg/mtg-builder && docker compose start backend

# 3) check: http://localhost:4300/precons shows the new prices with their date
```

`--refresh-catalog` re-scrapes the category with `--fresh` into a staging file
(`var/output/.cardmarket_preconstructed_decks.refresh.json`) and only replaces
`var/output/cardmarket_preconstructed_decks.json` when that refresh is
complete, so an interrupted refresh never leaves a half-empty catalog (which
`ingest-precon` also reads). If it does not finish, the run stops with an error
and the old catalog stays; running the same command again **resumes** the
refresh from the staging file.

### Variants

```bash
# continue an interrupted price run (skip products priced in the last day)
PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py --launch-chrome --max-age-days 1

# after a catalog refresh, price only products that are new or older than a day
PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py --launch-chrome --refresh-catalog --max-age-days 1

# only some products (keeps every other price)
PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py --launch-chrome --match "Counter Blitz"
```

The default `--max-age-days 0` re-prices every product. Always finish with
step 2 (`ingest-precon` + backend restart), otherwise the app keeps the old
prices.

### What you see and what to do

| Message / situation | Meaning | Action |
| --- | --- | --- |
| Chrome opens without your bookmarks | It is the scraper profile, not your everyday Chrome (Chrome 136 rule) | Expected; copy your profile once (setup) if you want your history/login in it |
| `Cardmarket asked for a login; … using the saved browser login` / `Submitting the Cardmarket login form with the saved credentials` | Auto-login with the password Chrome saved in the scraper profile | Nothing |
| `No saved credentials were pre-filled … Log in in the open browser; waiting up to 180s` | The scraper profile has no saved password yet | Log in by hand in that window; later runs log in automatically |
| Cloudflare check in the window | Bot check | Solve it in the window (bounded by `--challenge-wait`) |
| `No offers with the buyer filters: …` | Nobody sells that precon under your filters | Normal; the precon page shows "no offers with your filters" |
| `The copy refuses to run while Chrome is using the source` | Your Chrome still holds the profile | Quit Chrome (Cmd+Q) and repeat the copy |
| `The precon catalog refresh did not finish … the previous catalog is kept` | Refresh stopped (challenge, login, Ctrl+C) | Run the same command again; it resumes |

### Files

| File | Content |
| --- | --- |
| `var/output/cardmarket_preconstructed_decks.json` | catalog: every available precon product and its URL (category "From" price) |
| `var/output/.cardmarket_preconstructed_decks.refresh.json` | unfinished catalog refresh (staging; resumed on the next `--refresh-catalog`) |
| `var/output/cardmarket_precon_prices.json` | filtered prices per product (resumable) |
| `mtg-db/data/precon/<format>/precon.db` | what the app reads, written by `ingest-precon` (`price_eur`, `price_source`, dates, offer counts) |
| `var/cardmarket-chrome-profile/` | the scraper's Chrome profile with your Cardmarket session |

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

## Cardmarket login and the Chrome profile

Cardmarket needs a logged-in session. The scrapers use one persistent
scraper profile, `var/cardmarket-chrome-profile`, shared by the precon category
scrape, the precon price scrape, the Shopping Wizard/offers scrape and wants.
Copy your normal Chrome profile into it **once** (quit Chrome completely
first):

```bash
cd ~/personal/mtg/mtg-scraper
source .venv/bin/activate

# once: copy the Default profile (only copies, then exits)
PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py \
  --copy-chrome-profile --chrome-profile-name "Default"

# every run reuses the copied profile
PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py \
  --launch-chrome --refresh-catalog
```

The same `--copy-chrome-profile` / `--chrome-source-profile` /
`--chrome-profile-name Default` options exist on
`scrape_cardmarket_precons.py` (and the other Cardmarket scripts). Use
`--chrome-profile-name "Profile 1"` if your Cardmarket login lives in another
Chrome profile. The copy refuses to run while Chrome is using the source and
tells you to quit Chrome or pass another `--chrome-source-profile`.

When Cardmarket answers a page with **"Please login and retry"** (or shows the
ordinary logged-out form), the shared fetcher:

1. opens `https://www.cardmarket.com/en/`,
2. opens the header **Login** form if it is not already visible,
3. submits the username/password that **Chrome's password manager pre-filled**
   (the values are never read, stored or logged by the scraper), and
4. waits for the account marker, then retries the original URL once.

If no credentials are pre-filled, the browser stays open for a manual login,
bounded by `--challenge-wait` (`0` waits indefinitely). A login or unresolved
challenge stops the run with a clear message; the checkpoint keeps every
finished expansion/product. Requests keep the 2-second `--delay` plus a small
random jitter.

Do not try to attach to your normal running Chrome: since Chrome 136,
`--remote-debugging-port` is refused for the default user-data directory. Use
`--chrome-cdp-url` only for a Chrome you started yourself with both
`--remote-debugging-port=9222 --user-data-dir=var/cardmarket-chrome-profile`.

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
remote debugging **and the scraper profile**, attach to it instead. Chrome 136+
refuses `--remote-debugging-port` for the default user-data directory, so
start it with both flags, for example:

```bash
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --remote-debugging-port=9222 \
  --user-data-dir="$PWD/var/cardmarket-chrome-profile"
```

Then attach:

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
--copy-chrome-profile           copy the selected profile into the scraper profile and exit
--chrome-source-profile PATH    Chrome user-data directory to copy (default: the platform one)
--chrome-profile-name NAME      profile inside that directory (default: Default, e.g. Profile 1)
--reset-chrome-profile          delete the scraper profile and exit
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

## Price every product with the Shopping Wizard's buyer filters

The category scrape records each product's **unfiltered** "From" price: the
cheapest offer in any language, condition, seller country or reputation. A
dedicated command opens every product page with exactly the buyer filters the
Shopping Wizard uses, so the number shown next to a precon can be compared with
the value of its singles:

```bash
cd ~/personal/mtg/mtg-scraper
source .venv/bin/activate

# price all products, refreshing the category catalog first
PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py \
  --launch-chrome \
  --refresh-catalog
```

`just precon-prices --launch-chrome --refresh-catalog` and
`make precon-prices ARGS="--launch-chrome --refresh-catalog"` run the same
command. The filters are imported from the Shopping Wizard
(`DEFAULT_OFFER_FILTERS` in `mtg/deck/scrapers/cardmarket_shopping.py`):
seller countries `1,2,35,8,12,7,17,23,10`, seller types `0,1,2`, reputation
`4`, language `1`. For a sealed product page the condition filter is dropped
because a sealed deck has one fixed condition; every other filter is unchanged.
`--filters KEY=VALUE` (repeatable) overrides a filter for one run only.

Useful options:

```text
--catalog PATH            product URLs from this category JSON (default var/output/cardmarket_preconstructed_decks.json)
--refresh-catalog         re-scrape the category from scratch first (staging file; replaces the catalog only when complete; resumes if interrupted)
--products PATH           a file with one product URL per line (a subset)
--match TEXT              only products whose URL, name or expansion contains TEXT
--max-age-days N          skip products priced less than N days ago (0 re-reads all)
--filters KEY=VALUE       override a buyer filter for this run
--output PATH             default var/output/cardmarket_precon_prices.json
```

The browser flags are the same as the category scraper
(`--launch-chrome`, `--chrome-cdp-url`, `--browser-profile`,
`--browser-wait`, `--challenge-wait`, `--delay`). Complete a Cloudflare
challenge in the launched Chrome if Cardmarket shows one.

### Output and resume

The output has one record per canonical product URL (query string removed, any
site language normalised to `/en/`):

```json
{
  "complete": true,
  "shipping_included": false,
  "filters": {"sellerCountry": "1,2,35,8,12,7,17,23,10", "language": "1"},
  "products": {
    "https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks/...": {
      "url": "https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks/...",
      "name": "Enduring Enchantments",
      "expansion": "Commander Masters",
      "scraped_at": "2026-12-06T12:00:00+00:00",
      "filters": {"sellerCountry": "1,2,35,8,12,7,17,23,10", "language": "1"},
      "offers": 7,
      "cheapest_eur": 31.5,
      "median3_eur": 34.9,
      "seller_country": "Germany",
      "seller_language": "English",
      "seller_condition": "Near Mint",
      "trend_eur": 36.2,
      "avg30_eur": 35.1,
      "from_eur": 28.5,
      "status": "ok",
      "shipping_included": false
    }
  }
}
```

`median3_eur` is the median of the three cheapest filtered offers and is only
present with at least three offers. `status` is `ok`,
`no-offers-with-filters`, `challenge` or `error` (with a `message`).
**Shipping is not included in any price.**

The file is rewritten atomically after every product, so an interrupted run
continues where it stopped; `--max-age-days` also skips recent products. A
subset run (`--products`/`--match`) keeps every previous record and leaves
`complete` false. `complete` only becomes true after a full run with no
challenge or error, so an incomplete run never masquerades as a fresh price
list.

### Refresh sequence

See [Runbook: refresh precon sealed prices and load them into the app](#runbook-refresh-precon-sealed-prices-and-load-them-into-the-app)
at the top of this file (one-time setup, the 3 steps, variants, messages).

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
