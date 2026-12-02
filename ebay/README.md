# MTG eBay scraper

`ebay/` contains two cooperating entry points for scraping eBay MTG
auctions:

- `ebay_scraper.py` — the **generic** eBay listing scraper. Scrapes the
  listing page for title, price, condition, seller, description, image
  gallery and end timestamps; downloads the photos and stores records as
  JSONL + CSV per category plus a SQLite database.
- `mtg_ebay_scraper.py` — the **MTG adapter**. Collects the item ids from
  your watchlist(s), scrapes every ACTIVE listing with the generic scraper
  and publishes each auction into the vision pipeline input layout under
  `../vision/open/<item_id>/`.

All commands below run from the `mtg-scraper` project root with the virtual
environment active (`.venv/bin/python` instead of `python` works too).

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r ebay/requirements.txt
python -m playwright install chromium
```

The venv is required with Homebrew Python because its system interpreter is
externally managed.

### Browser selection

The eBay requirements pin Playwright 1.65.2, including Firefox 159.
After updating an existing environment, install the matching browser again:

```bash
python -m pip install -r ebay/requirements.txt
python -m playwright install firefox
```

Chrome remains the default. It now runs with Chromium sandboxing enabled,
without the old navigator-property overrides or custom automation flags.
If Chrome's listing pages return 403 while Firefox works manually, try the
Firefox option:

```bash
python -m playwright install firefox
python ebay/mtg_ebay_scraper.py --browser firefox --login
python ebay/mtg_ebay_scraper.py --browser firefox --headful --retries 3
```

Sign in once in the Firefox window opened by the login command. It uses
Playwright's Firefox build and a separate `ebay/browser_profile_firefox/`
profile; it does not reuse your desktop Firefox installation or login.
Chrome keeps `ebay/browser_profile/`. Both entry points accept `--browser`
and an optional `--profile DIR`; a profile cannot be shared between engines.
`--copy-profile` supports Chrome only. Browser selection does not guarantee
eBay will accept automated requests; verified watchlist access and listing
access can differ.

Playwright documents its [Firefox build requirements](https://playwright.dev/python/docs/browsers#firefox)
and [Chromium sandbox option](https://playwright.dev/python/docs/api/class-browsertype#browser-type-launch-persistent-context).

### eBay login

eBay requires a logged-in session for watchlists. Either copy your normal
Chrome profile once or log in through the scraper:

```bash
# recommended: close Chrome, then copy its login state
python ebay/mtg_ebay_scraper.py --copy-profile

# alternative: open real Chrome and log in interactively
python ebay/mtg_ebay_scraper.py --login
```

Both Chrome login methods store the session in `ebay/browser_profile/`. Close Chrome windows
using that profile while scraping — a running Chrome keeps the profile
locked and the scraper aborts with a clear message. If the eBay session
expires, the run stops with a "session expired" error; re-run `--login`.

Once your watchlist is visible in the Chrome window opened by `--login`,
press Enter in the terminal. The scraper opens a verification tab using
the same session, reports the watchlist HTTP status and URL, then closes
Chrome to save the profile. Old sign-in tabs do not prevent verification.
If eBay shows a challenge or returns HTTP 403, complete the check in that
Chrome window and press Enter again. A blocked verification request is
reported separately from an expired login. Query parameters are omitted
from diagnostic URLs.

## Daily run

```bash
python ebay/mtg_ebay_scraper.py
```

This:

1. Walks every page of the default TCG watchlist (also stored in
   `ebay/watchlists.txt`) and collects item ids. It follows eBay's Next
   control and collects cards throughout scrolling, including cards that
   disappear from the DOM as later cards render.
2. Scrapes each listing that does **not** already have a row in the local
   dataset (`ebay/data/`), downloads its photos and stores the record.
3. Publishes each record to the vision input folder
   `../vision/open/<item_id>/`.

Items already scraped are skipped, so a plain rerun only picks up new
watchlist entries. Interrupted runs are safe: completed listings stay
saved and the next run continues.

Collection and listing scraping share one browser session. The browser
uses the selected browser's native user agent. If Next fails to load new items or
`--max-pages` cuts off the list, collection exits with an error instead of
silently treating a partial list as complete.

If listings still fail after retries, successful listings are saved and
published, failed URLs are written to `ebay/data/failed_urls.txt`, and the
command exits with status 1. Rerun the usual command to retry those still
on the watchlist; completed listings are skipped. The report is removed
after a subsequent run completes without listing failures.

### Forcing a re-scrape

To re-scrape every listing that is currently ACTIVE on the watchlist — e.g.
after a scraper update so that existing records gain newly added fields
such as `auction_end`/`listing_end`:

```bash
python ebay/mtg_ebay_scraper.py --refresh
```

`--refresh` and `--force` are equivalent on the adapter: either disables
the skip of already-scraped listings, so every listing that is ACTIVE on
the watchlist is scraped again. `--refresh` only prints an extra
"refresh: re-scraping all N active watchlist listing(s)" note; combining
both flags changes nothing. Without either flag, already-scraped listings
are skipped. Ended listings that dropped out of the ACTIVE watchlist are
not touched by a refresh.

`--force` is the original flag of the generic entry point
`ebay_scraper.py`, where it re-scrapes the items you hand it directly
(URLs, `--file`, or a watchlist) even when they already have a row in the
dataset. `--refresh` is a clearer-named alias added on the MTG adapter for
this refresh use case.

## Output

The adapter keeps the resumable dataset under `ebay/data/`, one folder per
category/label, and publishes each listing to the vision input layout:

```text
ebay/data/TCG/                        ebay/data dataset
├── items.csv
├── items.jsonl
└── images/<item_id>/
    ├── 001.jpg
    └── ...

../vision/open/<item_id>/             vision handoff
├── 1.jpg, 2.jpg, ...                 images, densely renumbered
├── ebay.json                         full record + vision paths
├── description.html                  only when eBay provides one
└── description.txt                   only when eBay provides one
```

The hidden `.auction-vision/` directory, if present, is deliberately left
in place so the vision pipeline can keep its own outputs; only old source
images are replaced when a listing is re-published.

### Record fields

Every record (JSONL row, CSV column, `ebay.json`, SQLite row) contains:

| Field | Meaning |
|---|---|
| `item_id`, `url`, `site` | eBay item id, canonical `/itm/<id>` URL, host |
| `title`, `price`, `currency` | listing title and current price |
| `condition`, `condition_schema` | rendered condition text and its schema.org URI |
| `category` | watchlist label (e.g. `TCG`), else the breadcrumb from the page |
| `seller` | `{username, feedback, profile_url}` |
| `image_urls`, `images` | gallery URLs and downloaded file paths |
| `description_html`, `description_text` | listing description |
| `scraped_at` | when the page was scraped (UTC ISO 8601) |
| `auction_end` | **end of the bidding countdown** for timed/auction listings (UTC ISO 8601); for an auction that already shows "Beendet" the past end date is still recorded. `null` for non-auction listings |
| `listing_end` | end date of the current listing as embedded by eBay (UTC ISO 8601). Also present on time-limited fixed-price (Buy-It-Now) offers; `null` when eBay embeds no end date |

eBay only renders a countdown in the DOM ("Endet in 5 T 4 Std" plus weekday
and time); the absolute UTC timestamps are extracted from the JSON payloads
eBay embeds on the page (`TimerModel` for the auction countdown,
`listingLifecycle.endDate` for the listing expiry).

The vision `ebay.json` additionally carries `source_images`, the published
`images` list and `vision_directory`.

### SQLite

`ebay/data/ebay.db` mirrors the dataset (`listings` + `images` tables) and
is created/upgraded automatically on every run; a run with `--db none`
skips the database entirely.

## Watchlists

`ebay/watchlists.txt` holds one labelled watchlist per line; blank lines
and `#` comments are ignored:

```text
TCG https://www.ebay.de/mye/myebay/watchlist?custom_list_id=WATCH_LIST&filter=listing_status:ACTIVE,category:2536.EBAY-DE
```

The label becomes the `category` and the folder name in the dataset.
Numbered or dashed list formatting is tolerated (`1.`, `-`). Use another
file with:

```bash
python ebay/mtg_ebay_scraper.py --watchlists ebay/watchlists.txt
python ebay/mtg_ebay_scraper.py --watchlist URL --label TCG   # one-off list
```

## Adapter options (`mtg_ebay_scraper.py`)

| Option | Meaning |
|---|---|
| `--watchlist URL`, `--watchlists [FILE]` | scrape these list(s); default is the starter TCG list |
| `--label NAME` | category label for `--watchlist` entries (default `TCG`) |
| `--out DIR` | local dataset directory (default `ebay/data`) |
| `--vision-out DIR` | vision input parent (default `../vision/open`) |
| `--db PATH` | SQLite database (default `ebay/data/ebay.db`; `none` disables) |
| `--profile DIR` | persistent profile; defaults to `ebay/browser_profile` for Chrome and `ebay/browser_profile_firefox` for Firefox |
| `--browser chrome\|firefox` | select the browser for login, collection, listing pages and debugging; Firefox defaults to `ebay/browser_profile_firefox` |
| `--delay SEC`, `--retries N`, `--max-pages N` | pacing and retries; per-listing retry after failures |
| `--max-images N` | cap the number of images per listing |
| `--headful` | show a real browser window (useful when eBay blocks) |
| `--force` | re-scrape listings that are already in the dataset |
| `--refresh` | re-scrape every currently ACTIVE watchlist listing |
| `--login`, `--copy-profile` | authentication, see above |
| `--dump-watchlist FILE` | save the raw first watchlist page HTML and exit (debugging) |
| `--capture-ajax` | save watchlist AJAX responses under `ebay/debug/ajax` (debugging) |

## Generic entry point (`ebay_scraper.py`)

For a general eBay dataset without the vision handoff:

```bash
python ebay/ebay_scraper.py https://www.ebay.de/itm/123456789012
python ebay/ebay_scraper.py --file urls.txt --out data
python ebay/ebay_scraper.py --watchlist "https://www.ebay.de/mye/myebay/watchlist?..." --label Tokina
python ebay/ebay_scraper.py --watchlists --out data        # uses ./watchlists.txt
```

It supports the same scraping, resume, `--force`, `--db`, `--profile`,
`--login`/`--copy-profile`, `--max-images`, `--headful` and debug flags;
run `python ebay/ebay_scraper.py --help` for the full list. Without
`--out`/`--db` it writes to `./data` relative to the current directory.

## Troubleshooting

- **"Chrome is currently using profile ..."** — close the Chrome window
  that holds `ebay/browser_profile/` (or your normal Chrome for
  `--copy-profile`) and retry.
- **"session expired or not logged in"** — run `python
  ebay/mtg_ebay_scraper.py --login` again.
- **eBay bot protection / intermittent 403** — the scraper gives the page
  up to 15 seconds to resolve to a listing before retrying. HTTP 403/429
  retries wait at least 15 seconds, doubling between attempts. Persistent
  blocks are reported as failures; try `--headful` to inspect the page and
  `--browser firefox` when Chrome consistently fails. Use `--login` when
  the browser actually shows a sign-in or security-check page. A tab closing
  after a 403 preserves the longer block retry delay.
- **Chrome warns about an unsupported `--no-sandbox` flag** — current
  scraper launches enable Chromium sandboxing, removing that default flag.
  Restart the scraper's Chrome window after updating. This warning alone
  does not establish the cause of an eBay block.
- **Firefox says "Your Firefox profile cannot be loaded" on macOS** —
  older Playwright Firefox builds, including Firefox 153 bundled with
  Playwright 1.62, can fail when macOS blocks access to Firefox's shared
  application-data directory. A custom `--profile` does not avoid that
  lookup. The [upstream report](https://github.com/microsoft/playwright/issues/42768)
  identifies the fix in Firefox 158, shipped in the Playwright 1.65 line.
  Install the current eBay requirements and matching Firefox binary using
  the commands above, then retry `--browser firefox --login`. Existing
  profiles can be retained. The scraper reports an upgrade instruction
  before launching affected Playwright versions on macOS.
- **"Next did not load new items"** — pagination stalled; use `--headful`
  to inspect the list. `--dump-watchlist FILE` saves the initial page HTML
  for investigating changes in eBay's layout.
- **"nothing to scrape: watchlists are empty"** — no item ids found on the
  watchlist pages; verify the login state and try `--headful`.

## Tests

```bash
python -m unittest ebay.test_ebay_scraper ebay.test_mtg_ebay_scraper -v
```

Local Chromium fixtures also verify virtualized cards, client-side Next
navigation and a 403 page resolving to a listing. They use no eBay session:

```bash
python -m playwright install chromium
EBAY_BROWSER_TESTS=1 python -m unittest ebay.test_ebay_browser -v
```

To run the same fixtures in Firefox and verify profile persistence:

```bash
python -m playwright install firefox
EBAY_BROWSER_TESTS=1 EBAY_FIREFOX_TESTS=1 python -m unittest ebay.test_ebay_browser -v
```
