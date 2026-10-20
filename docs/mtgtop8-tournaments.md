# MTGTop8 tournament catalog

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
