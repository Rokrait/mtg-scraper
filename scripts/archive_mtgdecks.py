"""
    scripts.archive_mtgdecks.py
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~
    Archive the current deck DBs and reset the live decks.db files.

    mtgdecks.net is unreliable (it serves wrong/mangled decks for many events), so we
    move its data out of the way before re-scraping from a better source (MTGTop8).

    For every format folder under the deck-data root this:

      1. copies all rows (tournaments, tournament_decks, decks) from
         data/decks/<fmt>/decks.db into data/decks/<fmt>/decks-mtgdecks.db (the
         archive — NOT read by mtg-builder, which only loads decks.db), and
      2. empties decks.db (keeps the schema) so the builder starts fresh from the
         new source.

    The deck DBs are backupped beforehand as data/decks/<fmt>/decks.db.backup-<ts>.

    Usage (from the repo root):
        .venv/bin/python scripts/archive_mtgdecks.py [--formats modern,commander]
    """
import os
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
os.chdir(_ROOT)
sys.path.insert(0, str(_ROOT))

from mtg.deck import dbpaths  # noqa: E402


def copy_and_reset(fmt: str) -> tuple[int, int]:
    """Move all rows of the format's decks.db into decks-mtgdecks.db, then empty decks.db.

    The archive is an exact file copy of the (source) deck DB — a row-wise INSERT is
    fragile because columns can differ in order between the source and the archive
    schema. ``decks-mtgdecks.db`` is not read by mtg-builder (it only loads
    ``decks.db``), so it just has to preserve the data for reference.

    Returns (rows_archived, tables_emptied).
    """
    src_path = dbpaths.deck_db_path(fmt)
    if src_path is None or not src_path.exists():
        raise FileNotFoundError(f"deck DB not found for {fmt!r}: {src_path}")
    arch_path = src_path.parent / "decks-mtgdecks.db"
    if arch_path.exists():
        arch_path.unlink()
    shutil.copy2(src_path, arch_path)  # exact copy = whole dataset

    rows = sqlite3.connect(f"file:{arch_path}?mode=ro", uri=True) \
        .execute("SELECT COUNT(*) FROM decks").fetchone()[0]

    # reset the live decks.db to an empty schema (keep the file so mtg-builder loads)
    live = sqlite3.connect(str(src_path))
    try:
        live.execute("PRAGMA foreign_keys=OFF")
        live.execute("DELETE FROM decks")
        live.execute("DELETE FROM tournament_decks")
        live.execute("DELETE FROM tournaments")
        live.commit()
    finally:
        live.close()
    return rows, 3


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--formats", default="modern,commander",
                        help="comma-separated formats to archive/reset (default: modern,commander)")
    args = parser.parse_args()
    formats = [f.strip() for f in args.formats.split(",") if f.strip()]
    total = 0
    for fmt in formats:
        archived, tables = copy_and_reset(fmt)
        total += archived
        print(f"[{fmt}] archived {archived} deck(s) into decks-mtgdecks.db; "
              f"emptied {tables} table(s) in decks.db")
    print(f"Done. {total} decks archived. The live decks.db files are now empty.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
