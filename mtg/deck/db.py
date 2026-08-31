"""
    mtg.deck.db
    ~~~~~~~~~~~
    SQLite store for scraped tournaments and decks, shared by the MTGDecks.net
    and the MTGTop8 scraping scripts.

    Tables:
        tournaments — one row per tournament/event (site-independent per source)
        decks       — one row per deck, referenced to its tournament; decks are
                      deduplicated across sites via their canonical decklist ID

    The DB doubles as the cross-site scrape cache: before fetching, the scripts
    check the decks table by URL (same-site) and canonical ID (cross-site), and
    the tournaments table (marked ``done``) to skip finished events.

    Site-specific metadata (e.g. MTGDecks' ``spiciness``) lives in nullable
    columns; on cross-site merges existing non-NULL values are never downgraded
    and the other site's differing values are preserved under
    ``metadata["sources"][<site>]``.

    Default DB file: ``data/decks.db`` (repo root).
"""
import contextlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

# Higher priority sites keep their richer deck data when a lower priority site
# merges into the same canonical decklist (mtgdecks.net adds spiciness, prices...)
SITE_PRIORITY = {"mtgdecks.net": 3, "mtgtop8.com": 2}

SCHEMA = """
CREATE TABLE IF NOT EXISTS tournaments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    site_tournament_id TEXT NOT NULL,
    url TEXT,
    name TEXT,
    format TEXT,
    date TEXT,
    players INTEGER,
    level INTEGER,
    metadata TEXT,
    done INTEGER NOT NULL DEFAULT 0,
    scraped_at TEXT,
    UNIQUE(source, site_tournament_id)
);

CREATE TABLE IF NOT EXISTS decks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tournament_id INTEGER NOT NULL REFERENCES tournaments(id),
    source TEXT NOT NULL,
    url TEXT UNIQUE,
    canonical_id TEXT UNIQUE,
    name TEXT,
    author TEXT,
    archetype TEXT,
    rank TEXT,
    unranked INTEGER NOT NULL DEFAULT 0,
    record TEXT,
    win_pct INTEGER,
    spiciness INTEGER,
    colors TEXT,
    color_identity TEXT,
    avg_cmc REAL,
    price_paper REAL,
    price_mtgo REAL,
    decklist TEXT,
    entries TEXT,
    metadata TEXT,
    scraped_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_decks_tournament ON decks(tournament_id);
CREATE INDEX IF NOT EXISTS idx_tournaments_format ON tournaments(format);
"""


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns introduced after the original schema to existing DBs."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(tournaments)")}
    if "done" not in cols:
        conn.execute(
            "ALTER TABLE tournaments ADD COLUMN done INTEGER NOT NULL DEFAULT 0")
    if "scraped_at" not in cols:
        conn.execute("ALTER TABLE tournaments ADD COLUMN scraped_at TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tournaments_done ON tournaments(done)")
    deck_cols = {row[1] for row in conn.execute("PRAGMA table_info(decks)")}
    if "unranked" not in deck_cols:
        conn.execute(
            "ALTER TABLE decks ADD COLUMN unranked INTEGER NOT NULL DEFAULT 0")
    # mtgdecks' "W/L" label (win/loss record only, no ranked finish) was once
    # truncated to "W" by the standings parser — mark those rows unranked.
    conn.execute(
        "UPDATE decks SET unranked = 1 WHERE rank IS NULL AND record IS NOT NULL")


def init_db(path: str | Path) -> sqlite3.Connection:
    """Open (creating if needed) the SQLite deck DB."""
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()
    return conn


def site_tournament_id(source: str, url: str) -> str:
    if "mtgtop8" in source:
        if match := re.search(r"e=(\d+)", url):
            return match.group(1)
    if match := re.search(r"-tournament-(\d+)", url):
        return match.group(1)
    return url


def upsert_tournament(conn: sqlite3.Connection, source: str, url: str, name: str,
                      fmt: str | None = None, date=None, players: int | None = None,
                      level: int | None = None, metadata: dict | None = None) -> int:
    """Insert/update a tournament row and return its id."""
    tid = site_tournament_id(source, url)
    meta_json = json.dumps(metadata or {}, ensure_ascii=False, default=str)
    conn.execute("""
        INSERT INTO tournaments
            (source, site_tournament_id, url, name, format, date, players, level, metadata)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(source, site_tournament_id) DO UPDATE SET
            url=excluded.url, name=excluded.name, format=excluded.format,
            date=excluded.date, players=excluded.players, level=excluded.level,
            metadata=excluded.metadata
    """, (source, tid, url, name, fmt, str(date) if date else None, players, level, meta_json))
    row = conn.execute(
        "SELECT id FROM tournaments WHERE source=? AND site_tournament_id=?",
        (source, tid)).fetchone()
    return row[0]


def upsert_deck(conn: sqlite3.Connection, tournament_id: int, deck, canonical_id: str,
                decklist: str, entries: list | None = None, metadata: dict | None = None,
                commit: bool = False) -> None:
    """Insert/update a deck row (deduplicated across sites via canonical_id).

    On a cross-site merge:
      - nullable columns keep their existing non-NULL values (COALESCE), so
        e.g. spiciness from mtgdecks.net survives a later mtgtop8.com visit,
      - if the existing row came from a higher-priority site (SITE_PRIORITY),
        its entries/decklist (with per-card prices) are kept,
      - the incoming site's differing metadata is preserved under
        metadata["sources"][<site>],
      - the deck keeps its original tournament link (first scraper wins).
    """
    source = getattr(deck, "source", "") or ""
    url = getattr(deck, "url", None)
    entries_json = json.dumps(entries or [], ensure_ascii=False, default=str)
    now = datetime.now(timezone.utc).isoformat()
    meta_json = json.dumps(metadata or {}, ensure_ascii=False, default=str)

    existing = conn.execute(
        "SELECT id, source, metadata, entries, decklist FROM decks "
        "WHERE canonical_id=? OR url=?", (canonical_id, url)).fetchone()

    if existing:
        deck_id, existing_source, existing_meta, existing_entries, \
            existing_decklist = existing
        existing_priority = SITE_PRIORITY.get(existing_source or "", 1)
        incoming_priority = SITE_PRIORITY.get(source or "", 1)
        keep = existing_priority > incoming_priority
        merged_meta = _merge_deck_metadata(
            json.loads(existing_meta or "{}"), metadata or {}, source)
        final_entries = (existing_entries if keep and existing_entries else entries_json)
        final_decklist = (existing_decklist if keep and existing_decklist else decklist)
        conn.execute("""
            UPDATE decks SET
                name=COALESCE(?, name),
                author=COALESCE(?, author),
                archetype=COALESCE(?, archetype),
                rank=COALESCE(?, rank),
                unranked=COALESCE(?, unranked),
                record=COALESCE(?, record),
                win_pct=COALESCE(?, win_pct),
                spiciness=COALESCE(?, spiciness),
                colors=COALESCE(?, colors),
                color_identity=COALESCE(?, color_identity),
                avg_cmc=COALESCE(?, avg_cmc),
                price_paper=COALESCE(?, price_paper),
                price_mtgo=COALESCE(?, price_mtgo),
                decklist=?, entries=?, metadata=?, scraped_at=?
            WHERE id=?
        """, (
            getattr(deck, "name", None),
            deck.metadata.get("author") if hasattr(deck, "metadata") else None,
            deck.metadata.get("archetype") if hasattr(deck, "metadata") else None,
            deck.metadata.get("rank") if hasattr(deck, "metadata") else None,
            1 if (hasattr(deck, "metadata") and deck.metadata.get("w_l")) else None,
            deck.metadata.get("record") if hasattr(deck, "metadata") else None,
            deck.metadata.get("win_pct") if hasattr(deck, "metadata") else None,
            deck.metadata.get("spiciness") if hasattr(deck, "metadata") else None,
            json.dumps(list(getattr(deck, "color", None).value) if getattr(deck, "color", None)
                       else [], ensure_ascii=False),
            json.dumps(list(getattr(deck, "color_identity", None).value)
                       if getattr(deck, "color_identity", None) else [], ensure_ascii=False),
            round(getattr(deck, "avg_cmc", None), 2) if getattr(deck, "avg_cmc", None) else None,
            deck.metadata.get("price_paper") if hasattr(deck, "metadata") else None,
            deck.metadata.get("price_mtgo") if hasattr(deck, "metadata") else None,
            final_decklist, final_entries,
            json.dumps(merged_meta, ensure_ascii=False, default=str), now, deck_id,
        ))
    else:
        conn.execute("""
            INSERT INTO decks
                (tournament_id, source, url, canonical_id, name, author, archetype, rank,
                 unranked, record, win_pct, spiciness, colors, color_identity, avg_cmc,
                 price_paper, price_mtgo, decklist, entries, metadata, scraped_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            tournament_id, source, url, canonical_id, getattr(deck, "name", None),
            deck.metadata.get("author") if hasattr(deck, "metadata") else None,
            deck.metadata.get("archetype") if hasattr(deck, "metadata") else None,
            deck.metadata.get("rank") if hasattr(deck, "metadata") else None,
            1 if (hasattr(deck, "metadata") and deck.metadata.get("w_l")) else 0,
            deck.metadata.get("record") if hasattr(deck, "metadata") else None,
            deck.metadata.get("win_pct") if hasattr(deck, "metadata") else None,
            deck.metadata.get("spiciness") if hasattr(deck, "metadata") else None,
            json.dumps(list(getattr(deck, "color", None).value) if getattr(deck, "color", None)
                       else [], ensure_ascii=False),
            json.dumps(list(getattr(deck, "color_identity", None).value)
                       if getattr(deck, "color_identity", None) else [], ensure_ascii=False),
            round(getattr(deck, "avg_cmc", None), 2) if getattr(deck, "avg_cmc", None) else None,
            deck.metadata.get("price_paper") if hasattr(deck, "metadata") else None,
            deck.metadata.get("price_mtgo") if hasattr(deck, "metadata") else None,
            decklist, entries_json, meta_json, now,
        ))
    if commit:
        conn.commit()


def _merge_deck_metadata(existing: dict, incoming: dict, source: str) -> dict:
    """Merge incoming deck metadata into existing, keeping existing values.

    Keys missing (or empty) in ``existing`` are filled from ``incoming``. Values
    that differ from the existing row are preserved per-site under
    ``sources[<site>]`` so no site-specific data is lost on cross-site merges.
    """
    merged = dict(existing)
    incoming = dict(incoming or {})
    for key, value in incoming.items():
        if key == "sources":
            continue
        if key not in merged or merged[key] in (None, "", {}):
            merged[key] = value
    delta = {k: v for k, v in incoming.items()
             if k != "sources" and (k not in merged or merged.get(k) != v)}
    if delta:
        sources = dict(merged.get("sources") or {})
        sources[source] = delta
        merged["sources"] = sources
    return merged


# ---------------------------------------------------------------- cache helpers

def load_scraped_deck_urls(conn: sqlite3.Connection) -> set[str]:
    """Return normalized deck URLs already stored in the DB (same-site skip cache)."""
    try:
        return {u.removesuffix("/").lower() for (u,) in
                conn.execute("SELECT url FROM decks WHERE url IS NOT NULL")}
    except sqlite3.OperationalError:
        return set()


def load_canonical_ids(conn: sqlite3.Connection) -> set[str]:
    """Return canonical decklist IDs already stored in the DB (cross-site skip cache)."""
    try:
        return {cid for (cid,) in conn.execute(
            "SELECT canonical_id FROM decks WHERE canonical_id IS NOT NULL")}
    except sqlite3.OperationalError:
        return set()


def should_skip_deck(conn: sqlite3.Connection, canonical_id: str, source: str) -> bool:
    """True if the DB already holds this decklist and re-scraping adds nothing.

    Same source: always skip. Cross-site: skip only when the existing row comes
    from a site with equal or higher priority (SITE_PRIORITY) — i.e. the primary
    site (mtgdecks.net) is still scraped to fill its richer metadata.
    """
    row = conn.execute("SELECT source FROM decks WHERE canonical_id=?",
                       (canonical_id,)).fetchone()
    if row is None:
        return False
    existing_source = row[0] or ""
    if existing_source == source:
        return True
    return SITE_PRIORITY.get(existing_source, 1) >= SITE_PRIORITY.get(source or "", 1)


def _normalize_event_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


def find_done_tournament(conn: sqlite3.Connection, name: str, date=None,
                         fmt: str | None = None,
                         source: str | None = None) -> tuple[int, str] | None:
    """Return (tournament_id, source) of a ``done`` tournament matching ``name``
    (and, when given, the same date, format and/or source), or None.
    """
    key = _normalize_event_name(name)
    if not key:
        return None
    sql = "SELECT id, source, date, name FROM tournaments WHERE done=1"
    params: list = []
    if fmt:
        sql += " AND format=?"
        params.append(fmt)
    if source:
        sql += " AND source=?"
        params.append(source)
    rows = conn.execute(sql, params).fetchall()
    date_str = str(date)[:10] if date else None
    for row in rows:
        if _normalize_event_name(row[3]) != key:
            continue
        if date_str:
            if not row[2] or str(row[2])[:10] != date_str:
                continue
        return row[0], row[1]
    return None


def get_tournament_id(conn: sqlite3.Connection, source: str, url: str) -> int | None:
    """Return the row id of a tournament, or None if not stored."""
    tid = site_tournament_id(source, url)
    row = conn.execute(
        "SELECT id FROM tournaments WHERE source=? AND site_tournament_id=?",
        (source, tid)).fetchone()
    return row[0] if row else None


def mark_tournament_done(conn: sqlite3.Connection, tournament_id: int,
                         commit: bool = False) -> None:
    """Mark a tournament row as fully scraped."""
    conn.execute("UPDATE tournaments SET done=1, scraped_at=? WHERE id=?",
                 (datetime.now(timezone.utc).isoformat(), tournament_id))
    if commit:
        conn.commit()


def unmark_tournament_done(conn: sqlite3.Connection, tournament_id: int,
                           commit: bool = False) -> None:
    """Clear a tournament row's done flag so it is re-scraped (missing decks)."""
    conn.execute("UPDATE tournaments SET done=0 WHERE id=?", (tournament_id,))
    if commit:
        conn.commit()


def count_stats(conn: sqlite3.Connection) -> tuple[int, int]:
    tournaments = conn.execute("SELECT COUNT(*) FROM tournaments").fetchone()[0]
    decks = conn.execute("SELECT COUNT(*) FROM decks").fetchone()[0]
    return tournaments, decks
