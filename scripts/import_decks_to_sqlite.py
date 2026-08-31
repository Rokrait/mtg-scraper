"""
    scripts.import_decks_to_sqlite.py
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
    Import previously exported deck JSONs (var/output/decks/**/*.json) into the
    shared SQLite deck DB (data/decks.db).

    Usage (from the repo root):
        .venv/bin/python scripts/import_decks_to_sqlite.py [--db data/decks.db]

    The import is idempotent — tournaments and decks already in the DB are updated,
    not duplicated (decks are deduplicated across sites via their canonical ID).
"""
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
os.chdir(_ROOT)  # mtg package resolves var/ and secrets.json relative to the repo root
sys.path.insert(0, str(_ROOT))

import argparse
import contextlib
import json
import logging

from mtg import VAR_DIR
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="data/decks.db")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    conn = init_db(args.db)
    decks_dir = VAR_DIR / "output" / "decks"
    if not decks_dir.is_dir():
        _log.error(f"No deck JSONs found at: {decks_dir}")
        return 1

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
            conn.commit()
            _log.info(f"Imported {imported} deck(s) so far...")
    conn.commit()
    tournaments, decks = count_stats(conn)
    _log.info(f"Done — SQLite DB {args.db}: {tournaments} tournaments, {decks} decks "
              f"({imported} newly imported, {skipped} skipped)")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
