"""
    frontend.server.py
    ~~~~~~~~~~~~~~~~~~
    Serve the deck DB frontend locally. No external dependencies.

    Usage (from the repo root):
        export MTG_DATA_DIR=/path/to/mtg-db/data
        PYTHONPATH=. .venv/bin/python frontend/server.py [--port 8000]

    Default source is the per-format deck DB in the centralized mtg-db data dir
    ($MTG_DATA_DIR/decks/modern/decks.db; falls back to data/decks.db when the env
    var is unset). If it doesn't exist, all deckdb*.jsonl files in var/output/ are
    served merged as a fallback.
"""
import argparse
import json
import mimetypes
import os
import re
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

FRONTEND_DIR = Path(__file__).resolve().parent
_REPO_ROOT = FRONTEND_DIR.parent
ENV_DATA_DIR = "MTG_DATA_DIR"


def _default_db_path() -> Path:
    """Modern deck DB in the centralized data root, or the legacy local file."""
    data_root = os.environ.get(ENV_DATA_DIR)
    if not data_root:
        sibling = _REPO_ROOT.parent / "mtg-db" / "data"
        if sibling.is_dir():
            return sibling / "decks" / "modern" / "decks.db"
    if data_root:
        return Path(data_root).expanduser() / "decks" / "modern" / "decks.db"
    return Path("data") / "decks.db"

_SECTION_HEADERS = {"sideboard", "commander", "companion", "deck", "main", "about"}


def _entries_from_decklist(text: str) -> list:
    """Build per-card entries from a rendered decklist text (fallback for rows
    imported without structured entries)."""
    entries, section = [], "main"
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        low = line.lower()
        if low in _SECTION_HEADERS:
            if low in ("sideboard", "commander", "companion"):
                section = low
            continue
        qty, _, rest = line.partition(" ")
        if not qty.isdigit():
            continue
        name = re.sub(r"\s*\([A-Z0-9]{2,5}\)\s*[\w★*+]*\s*$", "", rest).strip()
        if name:
            entries.append({"name": name, "quantity": int(qty), "section": section})
    return entries


def _decks_from_sqlite(db_path: Path) -> list | None:
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        rows = conn.execute("""
            SELECT d.id, d.name, t.format, d.source, d.url, d.author, d.archetype,
                   d.rank, d.record, d.win_pct, d.spiciness, d.colors,
                   d.color_identity, d.avg_cmc, d.price_paper, d.price_mtgo,
                   d.entries, d.decklist, d.metadata,
                   t.name AS event_name, t.date AS event_date, t.players AS event_players,
                   t.level AS event_level, t.metadata AS event_meta
            FROM decks d JOIN tournaments t ON t.id = d.tournament_id
            ORDER BY t.date DESC, d.id
        """).fetchall()
        conn.close()
    except Exception as e:
        print(f"Failed to load SQLite DB: {e}")
        return None

    decks = []
    for (did, name, fmt, source, url, author, archetype, rank, record, win_pct,
         spiciness, colors, color_identity, avg_cmc, price_paper, price_mtgo,
         entries, decklist, metadata, event_name, event_date, event_players,
         event_level, event_meta) in rows:
        try:
            entries = json.loads(entries or "[]")
            metadata = json.loads(metadata or "{}")
            event_meta = json.loads(event_meta or "{}")
            colors = json.loads(colors or "[]")
            color_identity = json.loads(color_identity or "[]")
        except Exception:
            entries, metadata, event_meta, colors, color_identity = [], {}, {}, [], []
        if not entries and decklist:
            entries = _entries_from_decklist(decklist)
        commander = next(
            (e["name"] for e in entries if e.get("section") == "commander"), None)
        partner = next(
            (e["name"] for e in entries[len(commander and [0] or []):] if e.get("section") == "commander"),
            None)
        counts = {}
        for e in entries:
            counts[e["section"]] = counts.get(e["section"], 0) + e.get("quantity", 0)
        decks.append({
            "id": did,
            "name": name,
            "format": fmt,
            "source": source,
            "url": url,
            "event": {
                "name": event_name,
                "date": event_date,
                "players": event_players,
                "level": event_level,
                **{k: v for k, v in event_meta.items()
                   if k not in ("name", "date", "players", "level")},
            },
            "paper": True,  # both scrapers only keep tabletop/paper decks
            "author": author,
            "commander": commander,
            "partner_commander": partner,
            "colors": colors,
            "color_identity": color_identity,
            "rank": rank,
            "record": record,
            "win_pct": win_pct,
            "archetype": archetype,
            "spiciness": spiciness,
            "theme": metadata.get("theme"),
            "avg_cmc": avg_cmc,
            "total_price_usd": price_paper,
            "total_price_mtgo": price_mtgo,
            "avg_price_usd": metadata.get("avg_price_usd"),
            "counts": counts,
            "entries": entries,
        })
    return decks


def _decks_from_jsonl(db_paths: list[Path]) -> list:
    decks, seen = [], set()
    for db_path in db_paths:
        for line in db_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            deck = json.loads(line)
            key = deck.get("url") or json.dumps(deck)
            if key in seen:
                continue
            seen.add(key)
            decks.append(deck)
    return decks


class Handler(BaseHTTPRequestHandler):
    db_path: Path | None = None
    jsonl_paths: list[Path] = []

    def do_GET(self) -> None:
        if self.path.split("?")[0] == "/api/decks":
            decks = self._load_decks()
            if decks is None:
                self.send_error(500, "Failed to load deck DB")
                return
            payload = json.dumps(decks, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        rel = "index.html" if self.path in ("/", "") else self.path.lstrip("/")
        file = (FRONTEND_DIR / rel).resolve()
        if not file.is_relative_to(FRONTEND_DIR) or not file.is_file():
            self.send_error(404, "Not found")
            return
        ctype = mimetypes.guess_type(str(file))[0] or "application/octet-stream"
        data = file.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _load_decks(self) -> list | None:
        if self.db_path is not None:
            return _decks_from_sqlite(self.db_path)
        return _decks_from_jsonl(self.jsonl_paths)

    def log_message(self, fmt, *args) -> None:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=str(_default_db_path()),
                        help="SQLite deck DB path (default: modern deck DB under "
                             "$MTG_DATA_DIR, or data/decks.db when unset; use --db none to "
                             "fall back to var/output/deckdb*.jsonl)")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    if str(args.db).lower() == "none":
        Handler.db_path = None
        Handler.jsonl_paths = [p for p in Path("var/output").glob("deckdb*.jsonl") if p.is_file()]
        if not Handler.jsonl_paths:
            print("No JSONL deck DB found in: var/output/deckdb*.jsonl")
            return 1
    else:
        Handler.db_path = Path(args.db).resolve()
        if not Handler.db_path.is_file():
            print(f"SQLite deck DB not found at: {Handler.db_path}")
            print("Run a scraper first, e.g.: "
                  ".venv/bin/python scripts/scrape_mtgdecks.py --formats modern --limit 5 "
                  "— or run scripts/import_decks_to_sqlite.py to build it from existing JSONs")
            return 1
        Handler.jsonl_paths = []

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Serving deck DB frontend at http://127.0.0.1:{args.port} "
          f"({Handler.db_path or 'JSONL'})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
