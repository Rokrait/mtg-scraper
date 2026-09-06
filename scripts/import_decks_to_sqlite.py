"""
    scripts.import_decks_to_sqlite.py
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
    Import previously exported deck JSONs (var/output/decks/**/*.json) into the
    per-format SQLite deck DBs.

    By default each deck is routed to the DB of its format in the centralized
    mtg-db data dir (data/decks/<format>/decks.db under $MTG_DATA_DIR or the
    sibling mtg-db/data — Duel Commander decks join the Commander DB). Pass an
    explicit --db <path> to import everything into one shared DB instead (legacy
    layout).

    Usage (from the repo root):
        .venv/bin/python scripts/import_decks_to_sqlite.py

    The import is idempotent — tournaments and decks already in the DB are updated,
    not duplicated (decks are deduplicated across sites via their canonical ID).
"""
import contextlib
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
os.chdir(_ROOT)  # mtg package resolves var/ and secrets.json relative to the repo root
sys.path.insert(0, str(_ROOT))

import argparse
import json
import logging

from mtg import VAR_DIR
from mtg.deck import dbpaths
from mtg.deck.db import count_stats, init_db, upsert_deck, upsert_tournament
from mtg.deck.deckdb_cache import canonical_id_from_text

_log = logging.getLogger(__name__)


def source_of(url: str) -> str:
    return "mtgtop8.com" if "mtgtop8" in url else "mtgdecks.net"


def tournament_url_of(source: str, url: str, metadata: dict) -> str | None:
    if source == "mtgdecks.net":
        return metadata.get("container_url")
    # mtgtop8: deck URL is "event?e=...&d=..." — strip the deck part
    with contextlib.suppress(ValueError):
        return url.split("&d=")[0]
    return None


def format_folder_of(data: dict) -> str | None:
    """Sub-folder that should store this deck (from its declared format or URL)."""
    metadata = data.get("metadata") or {}
    fmt = metadata.get("format")
    if not fmt:
        url = metadata.get("url") or ""
        # MTGDecks deck URLs embed the format path, e.g. .../Commander/<name>-decklist-...
        path = url.split("://", 1)[-1].split("/", 2)
        if len(path) >= 2:
            fmt = path[1].lower()
    if not fmt:
        return None
    return dbpaths.format_folder(fmt)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db", default=None,
        help="single SQLite deck DB path for all decks (legacy); default: route each "
             "deck to data/decks/<format>/decks.db of the centralized mtg-db data "
             "dir ($MTG_DATA_DIR, or the sibling mtg-db/data when unset)")
    parser.add_argument(
        "--json-dir", default=str(VAR_DIR / "output" / "decks"),
        help="directory of exported deck JSONs to import (default: var/output/decks)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    single_db = None if args.db is None else str(args.db)
    if single_db is not None and single_db.lower() == "none":
        _log.error("An import needs a deck DB — pass --db <path> or set MTG_DATA_DIR")
        return 1

    decks_dir = Path(args.json_dir)
    if not decks_dir.is_dir():
        _log.error(f"No deck JSONs found at: {decks_dir}")
        return 1

    # lazily opened connections keyed by 'single' (explicit --db) or format folder
    conns: dict[str, object] = {}

    def _conn_for(folder: str):
        key = "single" if single_db else folder
        if key not in conns:
            if single_db:
                path = Path(single_db)
            else:
                path = dbpaths.deck_db_path(folder)
                if path is None:
                    raise SystemExit(
                        "No centralized deck-data root found — expected a sibling "
                        "mtg-db/data directory. Set MTG_DATA_DIR (e.g. export "
                        "MTG_DATA_DIR=/path/to/mtg-db/data) or pass --db <path> for "
                        "a single shared deck DB.")
            path.parent.mkdir(parents=True, exist_ok=True)
            conns[key] = init_db(path)
            _log.info(f"Importing into {path}")
        return conns[key]

    imported, skipped = 0, 0
    for deck_file in decks_dir.rglob("*.json"):
        try:
            with contextlib.suppress(Exception):
                data = json.loads(deck_file.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            metadata = data.get("metadata") or {}
            decklist = data.get("decklist")
            url = metadata.get("url")
            if not url or not decklist:
                continue
            source = source_of(url)
            tour_url = tournament_url_of(source, url, metadata)
            if not tour_url:
                continue
            folder = format_folder_of(data)
            if not folder:
                if skipped < 5:
                    _log.warning(f"Skipping {deck_file.name}: no format known")
                skipped += 1
                continue
            conn = _conn_for(folder)
            event = metadata.get("event") or {}
            canonical_id = canonical_id_from_text(decklist)
            tid = upsert_tournament(
                conn, source, tour_url, event.get("name") or "Unknown event",
                metadata.get("format"), date=event.get("date"),
                players=event.get("players"), level=event.get("level"), metadata=event)
            cursor = conn.execute(
                "SELECT id FROM decks WHERE canonical_id=?", (canonical_id,))
            if cursor.fetchone() is None:
                # use the raw DB API via upsert_deck with a lightweight proxy
                class _Deck:
                    pass
                proxy = _Deck()
                proxy.url = url
                proxy.name = metadata.get("name")
                proxy.source = source
                proxy.metadata = metadata
                upsert_deck(conn, tid, proxy, canonical_id, decklist, None, metadata)
                imported += 1
        except Exception as e:
            skipped += 1
            if skipped < 5:
                _log.warning(f"Skipping {deck_file.name}: {e}")
        if imported % 200 == 0 and imported:
            for conn in conns.values():
                conn.commit()
            _log.info(f"Imported {imported} deck(s) so far...")
    for conn in conns.values():
        conn.commit()
    if not conns:
        _log.info("No decks imported — nothing to do")
        return 0
    if single_db:
        tournaments, decks = count_stats(conns["single"])
        _log.info(f"Done — SQLite DB {single_db}: {tournaments} tournaments, {decks} decks "
                  f"({imported} newly imported, {skipped} skipped)")
    else:
        summary = []
        for folder, conn in conns.items():
            tournaments, decks = count_stats(conn)
            summary.append(f"{folder}: {decks} decks / {tournaments} tournaments")
        _log.info(f"Done — {', '.join(summary)} "
                  f"({imported} newly imported, {skipped} skipped)")
    for conn in conns.values():
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
