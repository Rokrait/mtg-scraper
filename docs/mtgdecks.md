# MTGDecks.net scraping (Cloudflare-protected)

[`scripts/scrape_mtgdecks.py`](../scripts/scrape_mtgdecks.py) scrapes paper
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
