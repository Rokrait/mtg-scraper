"""
    scripts.migrate_deck_db.py
    ~~~~~~~~~~~~~~~~~~~~~~~~~~
    Split the legacy single SQLite deck DB (data/decks.db) into the per-format
    deck DBs of the centralized data dir, then archive the old file.

    Rows are grouped by the format folder they belong to ($MTG_DATA_DIR/decks/
    <format>/decks.db; MTGDecks' "duel" decks join the Commander DB). Tournaments,
    their deck links and decks keep their row ids, so resume state and the
    cross-site skip cache survive the move untouched.

    Usage (from the repo root):
        export MTG_DATA_DIR=/path/to/mtg-db/data
        .venv/bin/python scripts/migrate_deck_db.py [--source data/decks.db]

    After a successful run the source file is renamed to ``decks.db.bak``.
"""
import argparse
import os
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
ENV_DATA_DIR = "MTG_DATA_DIR"

FORMAT_ALIASES = {"duel": "commander"}  # keep in sync with mtg.deck.dbpaths


def format_folder(fmt: str) -> str:
    return FORMAT_ALIASES.get(fmt, fmt)


def _clone_schema(src: sqlite3.Connection, dst: sqlite3.Connection) -> None:
    """Recreate the source DB's tables/indexes (excl. sqlite-internal) in ``dst``."""
    stmts = [row[0] for row in src.execute(
        "SELECT sql FROM sqlite_master "
        "WHERE type IN ('table', 'index') AND sql IS NOT NULL "
        "AND name NOT LIKE 'sqlite_%' "
        "ORDER BY type = 'index'")]
    dst.executescript(";\n".join(stmts) + ";")


def _insert_group(src: sqlite3.Connection, dst: sqlite3.Connection,
                  folders: set[str]) -> dict[str, int]:
    """Copy tournaments/deck-links/decks whose tournament format lands in ``folders``."""
    by_folder = defaultdict(list)
    for tid, fmt in src.execute("SELECT id, format FROM tournaments"):
        folder = format_folder(fmt or "")
        if folder in folders:
            by_folder[folder].append(tid)

    counts = {}
    for folder, tids in sorted(by_folder.items()):
        placeholders = ",".join("?" * len(tids))
        tour_cols = [r[1] for r in src.execute("PRAGMA table_info(tournaments)")]
        decklink_cols = [r[1] for r in src.execute("PRAGMA table_info(tournament_decks)")]
        deck_cols = [r[1] for r in src.execute("PRAGMA table_info(decks)")]

        tq = ",".join(tour_cols)
        dst.executemany(
            f"INSERT INTO tournaments ({tq}) VALUES ({','.join('?' * len(tour_cols))})",
            src.execute(
                f"SELECT {tq} FROM tournaments WHERE id IN ({placeholders})", tids))
        for child, cols in (("tournament_decks", decklink_cols),
                            ("decks", deck_cols)):
            cq = ",".join(cols)
            dst.executemany(
                f"INSERT INTO {child} ({cq}) VALUES ({','.join('?' * len(cols))})",
                src.execute(
                    f"SELECT {cq} FROM {child} WHERE tournament_id IN "
                    f"({placeholders})", tids))
        dst.commit()
        n_decks = dst.execute("SELECT COUNT(*) FROM decks").fetchone()[0]
        n_tours = dst.execute("SELECT COUNT(*) FROM tournaments").fetchone()[0]
        counts[folder] = (n_tours, n_decks)
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default=str(_ROOT / "data" / "decks.db"),
                        help="legacy single deck DB (default: data/decks.db)")
    parser.add_argument("--data-dir", default=None,
                        help="centralized data dir with data/decks/ (default: $MTG_DATA_DIR)")
    parser.add_argument("--overwrite", action="store_true",
                        help="overwrite a target decks.db that already has rows")
    args = parser.parse_args()

    data_root = Path(args.data_dir).expanduser() if args.data_dir else \
        (Path(os.environ.get(ENV_DATA_DIR)).expanduser()
         if os.environ.get(ENV_DATA_DIR) else None)
    if data_root is None:
        print(f"{ENV_DATA_DIR} is not set — pass --data-dir or set the env var.")
        return 1
    source = Path(args.source)
    if not source.is_file():
        print(f"Source DB not found: {source}")
        return 1

    src = sqlite3.connect(str(source))
    folders = {format_folder(fmt or "") for (fmt,) in src.execute(
        "SELECT DISTINCT format FROM tournaments") if fmt}
    if not folders:
        print("No tournaments in the source DB — nothing to migrate.")
        src.close()
        return 0
    print(f"Splitting {source} into: {sorted(folders)}")

    targets = {}
    for folder in sorted(folders):
        dest = data_root / "decks" / folder / "decks.db"
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.is_file():
            n = 0
            try:
                dst_check = sqlite3.connect(str(dest))
                n = dst_check.execute(
                    "SELECT COUNT(*) FROM tournaments").fetchone()[0]
                dst_check.close()
            except sqlite3.Error:
                pass  # file exists but has no tournaments table yet — recreate fresh
            if n and not args.overwrite:
                print(f"Refusing to overwrite {dest} (has {n} tournaments). "
                      f"Pass --overwrite to replace it.")
                src.close()
                return 1
            dest.unlink()
        dst = sqlite3.connect(str(dest))
        _clone_schema(src, dst)
        dst.commit()
        targets[folder] = dst

    results = {}
    for folder, dst in targets.items():
        counts = _insert_group(src, dst, {folder})
        results.update(counts)
        dst.close()
    src.close()
    for folder, (n_tours, n_decks) in sorted(results.items()):
        print(f"  {folder}: {n_tours} tournaments, {n_decks} decks "
              f"-> {data_root / 'decks' / folder / 'decks.db'}")

    archive = source.with_suffix(source.suffix + ".bak")
    source.rename(archive)
    print(f"Done. Archived the legacy DB as: {archive}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
