# Combo database (mtgpics.com)

[`scripts/scrape_mtgpics_combos.py`](../scripts/scrape_mtgpics_combos.py) scrapes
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
