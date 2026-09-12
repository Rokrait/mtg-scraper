"""
    scripts.migrate_mtgtop8_decks.py
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
    Move the decks that older runs stored *inside* the MTGTop8 tournament catalog
    DBs into the separate per-format deck DBs.

    Before, ``scripts/scrape_mtgtop8_decks.py`` wrote decks into the catalog
    (``$MTG_DATA_DIR/tournaments/mtgtop8/<format>/tournaments.db``). Now the catalog
    keeps only the tournament inventory and decks live in
    ``$MTG_DATA_DIR/decks/mtgtop8/<format>/decks.db`` (commander -> cedh, duel -> edh).

    This script copies ``tournaments``, ``tournament_decks`` and ``decks`` from each
    catalog into its paired deck DB (preserving ids so the deck->tournament link
    stays valid), then deletes ``decks`` and ``tournament_decks`` from the catalog so
    only tournaments remain there. The ``tournaments.status``/``total_decks`` progress
    is kept, so the deck pass still skips completed events.

    Idempotent: re-running copies nothing new (``INSERT OR IGNORE``) and the catalog
    stays clean.

    Usage (from the repo root):
        PYTHONPATH=. .venv/bin/python scripts/migrate_mtgtop8_decks.py
        PYTHONPATH=. .venv/bin/python scripts/migrate_mtgtop8_decks.py --dry-run
        PYTHONPATH=. .venv/bin/python scripts/migrate_mtgtop8_decks.py --keep-catalog-rows
"""
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
os.chdir(_ROOT)
sys.path.insert(0, str(_ROOT))

import argparse
import logging

from mtg.deck import dbpaths
from mtg.deck.db import init_db

_log = logging.getLogger(__name__)

TABLES = ("tournaments", "tournament_decks", "decks")


def _common_columns(conn, table: str) -> list[str]:
    """Columns present in both the deck DB and the attached catalog (``cat``)."""
    deck_cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
    cat_cols = {r[1] for r in conn.execute(f"PRAGMA cat.table_info({table})")}
    return [c for c in deck_cols if c in cat_cols]


def migrate(fmt: str, delete: bool, dry_run: bool = False) -> dict:
    """Copy a catalog's decks into its paired deck DB. Returns per-table moved counts."""
    cat_path = dbpaths.tournament_db_path("mtgtop8", fmt)
    deck_path = dbpaths.source_deck_db_path("mtgtop8", fmt)
    if cat_path is None or deck_path is None:
        raise RuntimeError("No centralized data root found; set MTG_DATA_DIR")
    if not cat_path.exists():
        raise FileNotFoundError(f"No catalog for {fmt!r}: {cat_path}")

    if not dry_run:
        deck_path.parent.mkdir(parents=True, exist_ok=True)
    conn = init_db(deck_path if not dry_run else ":memory:")
    try:
        conn.execute("ATTACH DATABASE ? AS cat", (str(cat_path),))
        moved = {}
        for table in TABLES:
            cols = _common_columns(conn, table)
            if not cols:
                moved[table] = 0
                continue
            collist = ", ".join(cols)
            before = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            conn.execute(
                f"INSERT OR IGNORE INTO {table} ({collist}) "
                f"SELECT {collist} FROM cat.{table}")
            after = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            moved[table] = after - before
        if delete:
            # the catalog keeps only the tournament inventory
            conn.execute("DELETE FROM cat.decks")
            conn.execute("DELETE FROM cat.tournament_decks")
        if dry_run:
            conn.rollback()
        else:
            conn.commit()
        conn.execute("DETACH DATABASE cat")
    finally:
        conn.close()
    return moved


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--formats", default="modern,cedh,edh",
                        help="catalog folders to migrate (default: modern,cedh,edh)")
    parser.add_argument("--keep-catalog-rows", action="store_true",
                        help="copy decks but do not delete them from the catalog")
    parser.add_argument("--dry-run", action="store_true",
                        help="report what would be copied, then roll back")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    formats = [f.strip() for f in args.formats.split(",") if f.strip()]
    delete = not args.keep_catalog_rows
    for fmt in formats:
        try:
            moved = migrate(fmt, delete, dry_run=args.dry_run)
        except (FileNotFoundError, RuntimeError) as exc:
            _log.warning(str(exc))
            continue
        prefix = "would move" if args.dry_run else "moved"
        _log.info(f"[{fmt}] {prefix} {moved['decks']} deck(s), "
                  f"{moved['tournaments']} tournament(s), "
                  f"{moved['tournament_decks']} deck-link(s)"
                  + ("" if delete else " (catalog rows kept)"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
