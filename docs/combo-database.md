# Combo database (mtgpics.com + EDHREC)

Two scrapers feed the Commander combo database in mtg-db
(`data/combos/combos.db`):

- [`scripts/scrape_mtgpics_combos.py`](../scripts/scrape_mtgpics_combos.py)
  walks the curated [mtgpics.com](https://www.mtgpics.com/combos) search
  (~38k combos: cards with quantities and generic placeholders, mana, formats,
  mtgtop8 deck count and classification).
- [`scripts/scrape_edhrec_combos.py`](../scripts/scrape_edhrec_combos.py)
  walks the 32 colour-identity pages of
  [edhrec.com/combos](https://edhrec.com/combos) (~72k Commander combos with
  deck counts, results and the Commander Spellbook variant id).

Both scrapes are resumable JSON checkpoints (`var/output/mtgpics_combos.json`
and `var/output/edhrec_combos.json`), rewritten atomically after every page.
An interrupted run resumes on the next page; `--fresh` starts over.

## Command reference (what does what)

| Goal | Command | Network | Writes |
| --- | --- | --- | --- |
| Everything: scrape both (resume) and rebuild the DB | `cd mtg-db && python3 -m mtg_artdb refresh-combos` | yes | both checkpoints, `combos.db` |
| Everything from scratch | `… refresh-combos --fresh` | yes | same |
| Only EDHREC (some colours) + ingest | `… refresh-combos --sources edhrec --colors azorius,simic` | yes | EDHREC checkpoint, `combos.db` |
| Only mtgpics + ingest | `… refresh-combos --sources mtgpics` | yes | mtgpics checkpoint, `combos.db` |
| Rebuild the DB from the saved checkpoints | `… refresh-combos --ingest-only` (or `ingest-combos`) | no | `combos.db` |
| Ingest one source only | `… ingest-combos --source edhrec` | no | `combos.db` (that source only) |
| Scrape EDHREC without ingest | `cd mtg-scraper && PYTHONPATH=. .venv/bin/python scripts/scrape_edhrec_combos.py` | yes | `var/output/edhrec_combos.json` |
| Scrape mtgpics without ingest | `cd mtg-scraper && PYTHONPATH=. .venv/bin/python scripts/scrape_mtgpics_combos.py` | yes | `var/output/mtgpics_combos.json` |
| Quick smoke test | `… refresh-combos --sources edhrec --colors colorless` (~825 combos, < 1 min) | yes | as above |

Note: `ingest-combos --source edhrec` builds a DB with only the EDHREC rows; use the default (`all`) to keep both.

### `refresh-combos` (mtg-db)

| Option | Effect | Default |
| --- | --- | --- |
| `--sources mtgpics,edhrec` | which scrapers run (and are ingested) | both |
| `--colors S` | EDHREC colour identities, comma-separated slugs (`colorless`, `mono-white` … `five-color`) | all 32 |
| `--fresh` | ignore both checkpoints and scrape everything again | resume |
| `--ingest-only` | skip scraping, rebuild `combos.db` from the checkpoints | off |
| `--max-pages N` | at most N pages per scraper this run | until done |
| `--delay S` / `--timeout S` | seconds between requests / per-request timeout | 1.0 / 30 |
| `--scraper-dir P` / `--scraper-python P` | mtg-scraper checkout / its Python (env `MTG_SCRAPER_DIR` / `MTG_SCRAPER_PYTHON`) | `../mtg-scraper`, its `.venv/bin/python` |
| `--verbose` | scraper debug logging | off |
| `--db P` | combo database path | `data/combos/combos.db` |

Order: scrape (each source resumes its checkpoint) → stop if a scraper failed → ingest → print totals per source
and the EDHREC completeness summary (`azorius 2,751/2,751 ✓`, warning below 98 %).

### `ingest-combos` (mtg-db)

| Option | Effect | Default |
| --- | --- | --- |
| `--source mtgpics\|edhrec\|all` | which checkpoint(s) to ingest | `all` |
| `--json P` | mtgpics checkpoint | `mtg-scraper/var/output/mtgpics_combos.json` |
| `--edhrec-json P` | EDHREC checkpoint | `mtg-scraper/var/output/edhrec_combos.json` |
| `--db P` | combo database path | `data/combos/combos.db` |

### `scripts/scrape_edhrec_combos.py` (mtg-scraper)

| Option | Effect | Default |
| --- | --- | --- |
| `--colors S` | colour-identity slugs to scrape | all 32 |
| `--output P` | checkpoint JSON | `var/output/edhrec_combos.json` |
| `--fresh` | ignore the checkpoint | resume |
| `--max-pages N` | at most N pages this run | until done |
| `--delay S` / `--timeout S` | request pacing / timeout | 1.0 / 30 |
| `--verbose` | debug logging | off |

### `scripts/scrape_mtgpics_combos.py` (mtg-scraper)

| Option | Effect | Default |
| --- | --- | --- |
| `--query Q` | results query without `page_nb` | every classification, `rare_sel=M` |
| `--output P` | checkpoint JSON | `var/output/mtgpics_combos.json` |
| `--fresh` | ignore the checkpoint | resume |
| `--max-pages N` | at most N pages this run | until the last page |
| `--delay S` / `--timeout S` | request pacing / timeout | 1.0 / 30 |
| `--verbose` | debug logging | off |

Run times: mtgpics ≈ 1,900 pages ≈ 1 h; EDHREC ≈ 723 pages ≈ 15–20 min (1 request/s). Without `--fresh` a
finished checkpoint is resumed and stops at once, so a "refresh" of old data needs `--fresh`.

## EDHREC data source

EDHREC's pages are backed by static JSON on `json.edhrec.com`. For a colour
identity `<slug>`:

- page 1: `https://json.edhrec.com/pages/combos/<slug>.json`; the combos are
  in `container.json_dict.cardlists`, with `total_pages` and `more` beside it;
- page 2+: `https://json.edhrec.com/pages/combos/<slug>-<n>.json` (the `more`
  field gives the next path) — a flat object with `cardlists`, `total_pages`
  and `more`. There are 100 combos per page.

Each `cardlists` entry has `combo.comboId` (the Commander Spellbook variant
id), `combo.colors`, `combo.count` (EDHREC decks), `combo.rank`,
`combo.results`, `combo.cardIds`, `nonCardPrerequisiteCount`, and `cardviews`
(the cards in order). The per-combo record in the checkpoint keeps the
source id, colour-identity slug and WUBRG letters, card names, results,
EDHREC deck count, rank, the EDHREC and Spellbook URLs, and `prereqs`/`steps`
when the payload provides them. The listing JSON has no prerequisite/step
text, only `non_card_prereq_count`.

The 32 pages do not overlap (every combo belongs to exactly one colour
identity). The scraper compares each finished colour with the count EDHREC
showed on 2026-12-07 and prints a summary such as
`azorius 2,751/2,751 ✓`; below 98 % is flagged. If a payload reports a total
count at scrape time, that value wins over the saved table. Sum: **72,246**.

The saved test fixtures are `tests/fixtures/edhrec_combos/colorless.json` and
`colorless-1.json` (page 1 wrapped, page 2 flat).

## Scraping

```bash
cd ~/personal/mtg/mtg-scraper

# mtgpics: every page (~38k combos; resumable)
PYTHONPATH=. .venv/bin/python scripts/scrape_mtgpics_combos.py

# EDHREC: all 32 colour identities (~72k combos; resumable, 1 request/s)
PYTHONPATH=. .venv/bin/python scripts/scrape_edhrec_combos.py

# smoke runs
PYTHONPATH=. .venv/bin/python scripts/scrape_edhrec_combos.py --colors colorless
PYTHONPATH=. .venv/bin/python scripts/scrape_mtgpics_combos.py --max-pages 2

# resume both and ingest in one step (from mtg-db)
cd ../mtg-db
python3 -m mtg_artdb refresh-combos
```

`--colors azorius,simic` limits EDHREC to a subset; `--max-pages` caps the
pages fetched this run; `--delay` (default 1 s) and `--timeout` control the
HTTP calls.

## Ingest

```bash
cd ~/personal/mtg/mtg-db
python3 -m mtg_artdb ingest-combos                     # both checkpoints
python3 -m mtg_artdb ingest-combos --source edhrec     # one source only
python3 -m mtg_artdb refresh-combos --ingest-only      # rebuild from checkpoints
```

`ingest-combos` writes a new database file and swaps it in with an atomic
rename, so a running mtg-builder never sees a half-written `combos.db`.
Re-running is idempotent.

Inside the database, `combos` has one row per **card set** (the sorted,
normalised card-name group key), not one row per source. The same combo listed
by both sites is a single row whose `source` is `mtgpics,edhrec`, with the
mtgpics classification and the EDHREC deck count / Spellbook id together;
`combo_cards` holds the cards in the order of the source that supplied them
(mtgpics first, with its quantities). The `Combos` tab of mtg-builder shows
the sources, the EDHREC deck count and links to EDHREC / Commander Spellbook.

Schema additions for EDHREC: `colors` (WUBRG letters), `color_identity` (page
slug), `results` (JSON array), `decks`, `spellbook_id`, `prereqs`, `steps`,
`group_key`; mtgpics keeps `mana`, `classification`, `formats` and
`top8_decks`. The database is rebuildable from the two checkpoints.
