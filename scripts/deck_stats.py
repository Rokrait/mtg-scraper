"""
    scripts.deck_stats.py
    ~~~~~~~~~~~~~~~~~~~~~
    Print a summary of the scraped deck DB: total decks/tournaments, decks per
    source, per format, per rank, and tournaments per level.

    Usage (from the repo root):
        .venv/bin/python scripts/deck_stats.py [--db $MTG_DATA_DIR/decks/modern/decks.db]
"""
import argparse
import os
import sqlite3
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]

ENV_DATA_DIR = "MTG_DATA_DIR"


def _default_db_path() -> Path:
    """Modern deck DB in the centralized data root, or the legacy local file."""
    data_root = os.environ.get(ENV_DATA_DIR)
    if not data_root:
        sibling = _ROOT.parent / "mtg-db" / "data"
        if sibling.is_dir():
            return sibling / "decks" / "modern" / "decks.db"
    if data_root:
        return Path(data_root).expanduser() / "decks" / "modern" / "decks.db"
    return _ROOT / "data" / "decks.db"


def _group(conn: sqlite3.Connection, sql: str) -> list[tuple]:
    return conn.execute(sql).fetchall()


def _fmt_rows(rows: list[tuple], label: str, total: int | None = None) -> None:
    width = max(len(str(k)) for k, _ in rows) if rows else len(label)
    print(f"\n{label}")
    print("-" * 40)
    for key, count in rows:
        pct = f"  ({count / total * 100:.1f}%)" if total else ""
        print(f"  {str(key):<{width}}  {count:>6}{pct}")
    if rows:
        print("-" * 40)
        print(f"  {'TOTAL':<{width}}  {sum(c for _, c in rows):>6}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db", default=str(_default_db_path()),
        help="SQLite deck DB path (default: modern deck DB under $MTG_DATA_DIR, or "
             "data/decks.db when the env var is unset)")
    args = parser.parse_args()

    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row

    decks = conn.execute("SELECT COUNT(*) FROM decks").fetchone()[0]
    tournaments = conn.execute("SELECT COUNT(*) FROM tournaments").fetchone()[0]
    print(f"DB: {args.db}")
    print(f"  decks: {decks:,}   tournaments: {tournaments:,}")

    _fmt_rows(
        _group(conn, "SELECT source, COUNT(*) FROM decks GROUP BY source ORDER BY 2 DESC"),
        "Decks per source", decks)
    _fmt_rows(
        _group(conn, """
            SELECT t.format, COUNT(*)
            FROM decks d JOIN tournaments t ON d.tournament_id = t.id
            GROUP BY t.format ORDER BY 2 DESC"""),
        "Decks per format", decks)
    _fmt_rows(
        _group(conn, """
            SELECT CASE WHEN rank IS NULL OR rank = '' THEN '(none)' ELSE rank END,
                   COUNT(*)
            FROM decks GROUP BY 1 ORDER BY 2 DESC"""),
        "Decks per rank", decks)
    unranked = conn.execute(
        "SELECT COUNT(*) FROM decks WHERE unranked = 1").fetchone()[0]
    if unranked:
        print(f"\nUnranked (W/L record only, no finish): {unranked:,}  ({unranked / decks * 100:.1f}%)")
    _fmt_rows(
        _group(conn, """
            SELECT CASE WHEN level IS NULL THEN '(none)' ELSE level END, COUNT(*)
            FROM tournaments GROUP BY 1 ORDER BY 2 DESC"""),
        "Tournaments per level", tournaments)

    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
