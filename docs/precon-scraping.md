# Scraping Cardmarket preconstructed-deck prices

This is the step-by-step guide for the precon scraper. It covers the one-time
Chrome-profile copy, normal refreshes, the Shopping-Wizard price scrape, and the
errors you are most likely to hit on a Mac.

The scraper has two parts:

| Command | Output | What it does |
| --- | --- | --- |
| `scripts/scrape_cardmarket_precons.py` | `var/output/cardmarket_preconstructed_decks.json` | Category listing: every available precon product and its unfiltered "From" price. |
| `scripts/scrape_cardmarket_precon_prices.py` | `var/output/cardmarket_precon_prices.json` | Opens every product page with the Shopping Wizard's buyer filters and records the filtered price, trend, 30-day average and unfiltered From. |

`--refresh-catalog` on the second command runs the first one before pricing, so
a normal refresh is one command.

> Cardmarket needs a logged-in browser. The scrapers use the persistent profile
> `var/cardmarket-chrome-profile`, shared by the precon, offers/Shopping Wizard
> and wants scrapers. Copy your normal Chrome profile into it once.

## 1. One-time setup

```bash
cd ~/personal/mtg/mtg-scraper
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Log in to Cardmarket in your **normal Chrome** (the profile you actually use),
then **quit Chrome completely** (`Cmd+Q`, not just closing the window).

Copy that profile into the scraper profile:

```bash
PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py \
  --launch-chrome --copy-chrome-profile
```

Wait for:

```text
Profile copied to var/cardmarket-chrome-profile; use --launch-chrome to run on it
```

The copy command **copies and exits**; it does not start the scrape. If your
Cardmarket login is not in Chrome's `Default` profile, name the profile:

```bash
PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py \
  --launch-chrome --copy-chrome-profile --chrome-profile-name "Profile 1"
```

If Chrome's user-data directory is somewhere else, pass it with
`--chrome-source-profile "/path/to/Chrome"`. The path is the directory that
contains `Default`, `Profile 1`, etc. — not the `Default` directory itself.

## 2. Scrape

After the profile copy, run the scrape:

```bash
cd ~/personal/mtg/mtg-scraper
source .venv/bin/activate

PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py \
  --launch-chrome --refresh-catalog
```

`--refresh-catalog` first re-runs the category scrape, then prices every
product. A later run can reuse the existing catalog:

```bash
PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py \
  --launch-chrome
```

The scrape is resumable and writes atomically after every product. If it is
interrupted, run the same command again; finished products are kept.

### Subsets

```bash
# price one product by name
PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py \
  --launch-chrome --match "Enduring Enchantments"

# price URLs listed one per line
PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py \
  --launch-chrome --products /tmp/precon-urls.txt

# re-read only products older than 14 days
PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py \
  --launch-chrome --max-age-days 14
```

A subset run keeps the previous prices of products it did not visit and leaves
`complete: false` in the JSON. Only a full run with no login/challenge errors
sets `complete: true`.

### Useful options

```text
--catalog PATH            product URLs from this category JSON
                          (default var/output/cardmarket_preconstructed_decks.json)
--refresh-catalog         refresh the category first and update mtg-db after a complete full run
--no-ingest               save the JSON files only
--products PATH           one product URL per line
--match TEXT              only URL/name/expansion containing TEXT
--max-age-days N          skip products priced less than N days ago
--filters KEY=VALUE       override a buyer filter for one run
--launch-chrome           launch installed Chrome and close it at the end
--chrome-user-data-dir    scraper profile (default var/cardmarket-chrome-profile)
--challenge-wait N        seconds to wait for a Cloudflare/manual login (0 = forever)
--delay N                 minimum seconds between requests (default 2)
```

`just precon-prices ...` and `make precon-prices ARGS="..."` are thin wrappers
around the same script.

## 3. Ingest into mtg-db

A complete full run with `--refresh-catalog` updates the sibling `mtg-db`
SQLite databases that the precon pages read. Reload the page after the command
finishes. Use `--no-ingest` to save only JSON. To load saved checkpoints
directly, run this from `mtg-db`:

```bash
python3 -m mtg_artdb ingest-precon --update-cardmarket
```

`ingest-precon` reads the price file by default and matches products to decks
by normalized Cardmarket URL before name. The UI shows the chosen price with
its source, filters, offer count and scrape date.

## 4. Login behaviour

When a page says **"Please login and retry"** (or shows the ordinary login
form), the scraper:

1. opens `https://www.cardmarket.com/en/`,
2. opens the header Login form if it is not visible,
3. submits the username/password that Chrome's password manager pre-filled
   (the scraper never stores or logs them), and
4. retries the original page once.

If Chrome has no saved credentials, the browser stays open for a manual login;
the scraper waits up to `--challenge-wait` seconds (`0` waits indefinitely). A
login or unresolved Cloudflare challenge stops the run with a clear message and
keeps the checkpoint.

## 5. Troubleshooting

### `Chrome is currently using /Users/.../Google/Chrome`

Your normal Chrome is still running (or a stale lock looks alive). Quit Chrome
completely and check:

```bash
pgrep -fl "Google Chrome"     # should print nothing
```

Then retry the copy. Closing the window is not enough; use `Cmd+Q`.

If Chrome is definitely not running but the message persists, the
`SingletonLock` is stale. Check it, then remove it only while Chrome is closed:

```bash
ls -l "$HOME/Library/Application Support/Google/Chrome/SingletonLock"
rm "$HOME/Library/Application Support/Google/Chrome/SingletonLock"
```

### `var/cardmarket-chrome-profile already exists`

`--copy-chrome-profile` is one-shot and never overwrites an existing profile.
Either the copy already succeeded (skip to the scrape), or the directory is an
old scraper profile. To replace it:

```bash
# close every Chrome window first
PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py --reset-chrome-profile

PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py \
  --launch-chrome --copy-chrome-profile
```

Then run the scrape again.

### Chrome opens but looks fresh / not logged in

The scraper is using an old or empty `var/cardmarket-chrome-profile`; it is not
a copy of your Chrome. Close all Chrome windows, reset and copy again:

```bash
PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py --reset-chrome-profile

PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py \
  --launch-chrome --copy-chrome-profile

PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py \
  --launch-chrome --refresh-catalog
```

If it still looks fresh, your login is in another profile. List the profiles:

```bash
ls "$HOME/Library/Application Support/Google/Chrome"
```

Then copy the one you use:

```bash
PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py --reset-chrome-profile

PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py \
  --launch-chrome --copy-chrome-profile --chrome-profile-name "Profile 1"
```

Do not copy or commit the profile directory itself; it contains cookies and
saved passwords.

### `--chrome-cdp-url` / attaching to your normal Chrome

Since Chrome 136, `--remote-debugging-port` is refused for the default
user-data directory. To attach to a manually started Chrome, start it with
**both** flags and the scraper profile:

```bash
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --remote-debugging-port=9222 \
  --user-data-dir="$PWD/var/cardmarket-chrome-profile"
```

Then use:

```bash
PYTHONPATH=. python scripts/scrape_cardmarket_precon_prices.py \
  --browser --chrome-cdp-url http://127.0.0.1:9222
```

You cannot attach to the Chrome you already use normally.

### Cloudflare challenge

If Cardmarket shows "verify you are human", solve it in the Chrome window the
scraper opened. The scrape waits `--challenge-wait` seconds (default 180, `0`
waits forever) and continues automatically. Repeat unresolved challenges stop
the run instead of hammering the site; the checkpoint is kept.

## 6. Files and safety

- `var/output/cardmarket_preconstructed_decks.json` — category catalog.
- `var/output/cardmarket_precon_prices.json` — filtered prices.
- `var/cardmarket-chrome-profile/` — copied Chrome profile: cookies, history and
  saved passwords. Never commit it.
- Prices exclude shipping. `price_eur` is the median of the three cheapest
  filtered offers when there are at least three, otherwise the cheapest.
- `secrets.json` and `var/` are local-only; never commit either.
