"""
    mtg.deck.db
    ~~~~~~~~~~~
    SQLite store for scraped tournaments and decks, shared by the MTGDecks.net
    and the MTGTop8 scraping scripts.

    Tables:
        tournaments       — one row per tournament/event (site-independent per source),
                            with a lifecycle ``status``: 'open' (no deck scraped yet),
                            'in_progress' (some decks scraped), or 'done' (all decks
                            within the current cap scraped)
        tournament_decks  — one row per deck link of a tournament with a per-link
                            ``status``: 'pending', 'scraped', 'failed', 'warning',
                            'skipped', 'permanent_failed' or 'permanent_warning';
                            powers resumable per-tournament scraping. 'failed' and
                            'warning' are retried next run (a warning keeps a deck
                            that built but trips the card-count validation); a deck
                            that fails/warns ``FAILURES_TO_SKIP``/
                            ``WARNINGS_TO_PERMANENT`` times across runs is declared
                            permanent and never fetched again.
        decks             — one row per deck, referenced to its tournament; decks are
                            deduplicated across sites via their canonical decklist ID

    The DB doubles as the cross-site scrape cache: before fetching, the scripts
    check the decks table by URL (same-site) and canonical ID (cross-site), and
    the tournaments table (marked ``done``) to skip finished events.

    Site-specific metadata (e.g. MTGDecks' ``spiciness``) lives in nullable
    columns; on cross-site merges existing non-NULL values are never downgraded
    and the other site's differing values are preserved under
    ``metadata["sources"][<site>]``.

    Default: one DB file per format under ``data/decks/<format>/decks.db`` of the
    centralized mtg-db data root ($MTG_DATA_DIR, or the sibling mtg-db/data) —
    see ``mtg.deck.dbpaths``.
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
    status TEXT NOT NULL DEFAULT 'open',
    total_decks INTEGER,
    scraped_at TEXT,
    UNIQUE(source, site_tournament_id)
);

CREATE TABLE IF NOT EXISTS tournament_decks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tournament_id INTEGER NOT NULL REFERENCES tournaments(id),
    url TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    scraped_at TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    warning_attempts INTEGER NOT NULL DEFAULT 0,
    UNIQUE(tournament_id, url)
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
    card_check TEXT,
    scraped_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_decks_tournament ON decks(tournament_id);
CREATE INDEX IF NOT EXISTS idx_tournaments_format ON tournaments(format);
CREATE INDEX IF NOT EXISTS idx_tournament_decks_tournament ON tournament_decks(tournament_id);
"""

# tournament lifecycle: nothing scraped -> some decks scraped -> every deck scraped
TOURNAMENT_STATUS_OPEN = "open"
TOURNAMENT_STATUS_IN_PROGRESS = "in_progress"
TOURNAMENT_STATUS_DONE = "done"

# per-deck-link status inside a tournament
DECK_STATUS_PENDING = "pending"
DECK_STATUS_SCRAPED = "scraped"
DECK_STATUS_FAILED = "failed"  # transient fetch failure — retried next run
DECK_STATUS_WARNING = "warning"  # built but has card-count quirks (e.g. >4 copies) — or a
                                 # commander with 2 copies — retried next run
DECK_STATUS_SKIPPED = "skipped"  # intentionally not stored (e.g. non-paper deck / removed)
DECK_STATUS_PERMANENT_FAILED = "permanent_failed"  # failed again — never refetched
DECK_STATUS_PERMANENT_WARNING = "permanent_warning"  # warned again — never refetched

# statuses that never cause a deck to be fetched again
TERMINAL_DECK_STATUSES = frozenset({
    DECK_STATUS_SKIPPED, DECK_STATUS_PERMANENT_FAILED, DECK_STATUS_PERMANENT_WARNING,
})

# how many failed / warned scrape attempts across runs it takes to make a deck permanent
FAILURES_TO_SKIP = 2
WARNINGS_TO_PERMANENT = 2


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns introduced after the original schema to existing DBs."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(tournaments)")}
    if "done" not in cols:
        conn.execute(
            "ALTER TABLE tournaments ADD COLUMN done INTEGER NOT NULL DEFAULT 0")
    if "scraped_at" not in cols:
        conn.execute("ALTER TABLE tournaments ADD COLUMN scraped_at TEXT")
    if "status" not in cols:
        conn.execute(
            "ALTER TABLE tournaments ADD COLUMN status TEXT NOT NULL DEFAULT 'open'")
    # backfill: rows marked done under the old boolean flag become 'done'
    conn.execute(
        "UPDATE tournaments SET status=? WHERE done=1 AND status!=?",
        (TOURNAMENT_STATUS_DONE, TOURNAMENT_STATUS_DONE))
    if "total_decks" not in cols:
        conn.execute("ALTER TABLE tournaments ADD COLUMN total_decks INTEGER")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tournaments_done ON tournaments(done)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tournaments_status ON tournaments(status)")
    deck_cols = {row[1] for row in conn.execute("PRAGMA table_info(decks)")}
    if "unranked" not in deck_cols:
        conn.execute(
            "ALTER TABLE decks ADD COLUMN unranked INTEGER NOT NULL DEFAULT 0")
    if "card_check" not in deck_cols:
        conn.execute("ALTER TABLE decks ADD COLUMN card_check TEXT")
    # mtgdecks' "W/L" label (win/loss record only, no ranked finish) was once
    # truncated to "W" by the standings parser — mark those rows unranked.
    conn.execute(
        "UPDATE decks SET unranked = 1 WHERE rank IS NULL AND record IS NOT NULL")
    tdeck_cols = {row[1] for row in conn.execute("PRAGMA table_info(tournament_decks)")}
    if "attempts" not in tdeck_cols:
        conn.execute(
            "ALTER TABLE tournament_decks ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
    if "warning_attempts" not in tdeck_cols:
        conn.execute(
            "ALTER TABLE tournament_decks ADD COLUMN warning_attempts "
            "INTEGER NOT NULL DEFAULT 0")
    # deck links that failed before attempt tracking existed count as one failed attempt
    conn.execute(
        "UPDATE tournament_decks SET attempts=1 WHERE status=? AND attempts=0",
        (DECK_STATUS_FAILED,))


def init_db(path: str | Path) -> sqlite3.Connection:
    """Open (creating if needed) the SQLite deck DB."""
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()
    return conn


def backfill_card_checks(conn: sqlite3.Connection, fmt: str | None = None,
                         force: bool = False) -> int:
    """Fill (or, with ``force``, recompute) the ``card_check`` column for deck rows.

    Newer scrapes already store it; this computes it from the stored ``entries`` for
    older rows so the suspicious flag is directly queryable via
    ``json_extract(card_check, '$.suspicious')``. ``fmt`` selects the card rules
    (e.g. 'modern' | 'commander'). Pass ``force=True`` to recompute every row (used
    when the validator gains new checks, e.g. deck-size sanity).
    """
    from mtg.deck.cardrules import validate_card_entries

    where = "WHERE card_check IS NULL" if not force else ""
    rows = conn.execute(f"SELECT id, entries FROM decks {where}").fetchall()
    filled = 0
    for row_id, entries_json in rows:
        try:
            entries = json.loads(entries_json or "[]")
        except Exception:
            entries = []
        check = validate_card_entries(entries, fmt or "")
        conn.execute("UPDATE decks SET card_check=? WHERE id=?",
                     (json.dumps(check, ensure_ascii=False), row_id))
        filled += 1
    conn.commit()
    return filled


_PLAYSET_SECTIONS = {"main", "sideboard", "commander", "companion"}
_DECK_SEGMENTS = {"modern", "commander", "pioneer", "legacy", "vintage", "pauper",
                  "standard", "duel"}


def _fmt_from_url(url: str) -> str | None:
    """Best-effort format key from a deck URL path (e.g. ``/Modern/...`` -> ``modern``)."""
    from urllib.parse import urlparse
    from mtg.deck import dbpaths

    path = urlparse(url or "").path.strip("/")
    seg = path.split("/")[0].lower() if path else ""
    if seg not in _DECK_SEGMENTS:
        return None
    return dbpaths.format_folder(seg)


def _playsets(entries: list) -> list[dict]:
    """Aggregate stored deck entries into playsets: ``{qty, name, set, collector_number}``."""
    grouped: dict[tuple, dict] = {}
    for e in entries:
        name = e.get("name")
        set_code = e.get("set")
        collector = e.get("collector_number")
        key = (name, set_code, collector)
        qty = int(e.get("quantity") or 1)
        if key in grouped:
            grouped[key]["qty"] = max(grouped[key]["qty"], qty)
        else:
            grouped[key] = {"qty": qty, "name": name, "set": set_code,
                            "collector_number": collector}
    return list(grouped.values())


def deck_by_url(url: str, fmt: str | None = None) -> dict | None:
    """Look up a deck in the deck SQLite database(s) by its source URL.

    Returns exactly what was *scraped and stored* for that deck (no live fetch):
    ``name``, ``format``, ``url``, ``maindeck`` / ``sideboard`` (and ``commander`` /
    ``companion``) as playsets, plus the stored ``card_check`` (suspicious flag),
    ``issues``, ``basic_lands`` and ``scraped_at``. ``None`` if the URL isn't found.
    """
    from mtg.deck import dbpaths

    fmt = fmt or _fmt_from_url(url)
    if fmt is None:
        raise ValueError(f"Could not infer a format from URL: {url!r}")
    path = dbpaths.deck_db_path(fmt)
    if path is None or not path.exists():
        raise FileNotFoundError(f"No deck DB found for format {fmt!r}: {path}")

    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        row = conn.execute(
            "SELECT url, entries, metadata, card_check, scraped_at "
            "FROM decks WHERE url=? OR canonical_id=?", (url, url)).fetchone()
        if row is None:
            return None
        deck_url, entries_json, meta_json, card_check_json, scraped_at = row
    finally:
        conn.close()

    try:
        entries = json.loads(entries_json or "[]")
    except Exception:
        entries = []
    meta = json.loads(meta_json or "{}") if meta_json else {}
    try:
        card_check = json.loads(card_check_json) if card_check_json else {}
    except Exception:
        card_check = {}

    sections: dict[str, list] = {}
    for e in entries:
        sections.setdefault(e.get("section", "main"), []).append(e)

    return {
        "name": meta.get("name"),
        "format": fmt,
        "url": deck_url,
        "maindeck": _playsets(sections.get("main", [])),
        "sideboard": _playsets(sections.get("sideboard", [])),
        "commander": _playsets(sections.get("commander", [])),
        "companion": _playsets(sections.get("companion", [])),
        "card_check": card_check,
        "suspicious": card_check.get("suspicious", False),
        "issues": card_check.get("issues", []),
        "basic_lands": card_check.get("basic_lands"),
        "scraped_at": scraped_at,
    }


def deck_cards_from_url(url: str) -> dict:
    """Scrape a MTGDecks deck URL and return its cards split into maindeck/sideboard.

    Returns a dict with ``name``, ``format``, ``url`` and two card lists — each a
    list of playsets ``{"qty", "name", "set", "collector_number", "type_line"}`` —
    so a deck can be inspected (and compared against the source page) without
    writing anything to the DB. The computed ``card_check`` (suspicious flag) is
    included too.

    Raises ``ValueError`` if the deck can't be scraped.
    """
    from mtg.deck import aggregate
    from mtg.deck.cardrules import validate_card_rules
    from mtg.deck.scrapers.mtgdecksnet import MtgDecksNetDeckScraper

    deck = MtgDecksNetDeckScraper(url).scrape()
    if deck is None:
        raise ValueError(f"Could not scrape a deck from URL: {url}")

    def playsets(cards):
        return [
            {"qty": len(p), "name": p[0].name, "set": p[0].set.upper(),
             "collector_number": p[0].collector_number, "type_line": p[0].type_line}
            for p in aggregate(*cards).values()
        ]

    return {
        "name": deck.name,
        "format": deck.format,
        "url": deck.url,
        "maindeck": playsets(deck.maindeck),
        "sideboard": playsets(deck.sideboard),
        "card_check": validate_card_rules(deck),
    }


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
    # the card-count check is a first-class column so it can be queried directly
    card_rules = (metadata or {}).get("card_rules")
    card_check_json = json.dumps(card_rules, ensure_ascii=False) if card_rules else None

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
                decklist=?, entries=?, metadata=?, card_check=?, scraped_at=?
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
            json.dumps(merged_meta, ensure_ascii=False, default=str),
            card_check_json, now, deck_id,
        ))
    else:
        conn.execute("""
            INSERT INTO decks
                (tournament_id, source, url, canonical_id, name, author, archetype, rank,
                 unranked, record, win_pct, spiciness, colors, color_identity, avg_cmc,
                 price_paper, price_mtgo, decklist, entries, metadata, card_check, scraped_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            decklist, entries_json, meta_json, card_check_json, now,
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


def load_skipped_deck_urls(conn: sqlite3.Connection) -> set[str]:
    """Return normalized URLs of deck links never to be fetched again (terminal states)."""
    try:
        marks = ",".join("?" * len(TERMINAL_DECK_STATUSES))
        return {u.removesuffix("/").lower() for (u,) in conn.execute(
            f"SELECT DISTINCT url FROM tournament_decks WHERE status IN ({marks})",
            (*TERMINAL_DECK_STATUSES,))}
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


def set_tournament_status(conn: sqlite3.Connection, tournament_id: int,
                          status: str, commit: bool = False) -> None:
    """Set a tournament's lifecycle status ('open'/'in_progress'/'done').

    ``done`` is kept in sync with the status so the older boolean-based
    lookups keep working.
    """
    done = 1 if status == TOURNAMENT_STATUS_DONE else 0
    conn.execute(
        "UPDATE tournaments SET status=?, done=?, scraped_at=? WHERE id=?",
        (status, done,
         datetime.now(timezone.utc).isoformat() if done else None, tournament_id))
    if commit:
        conn.commit()


def mark_tournament_done(conn: sqlite3.Connection, tournament_id: int,
                         commit: bool = False) -> None:
    """Mark a tournament row as fully scraped."""
    set_tournament_status(conn, tournament_id, TOURNAMENT_STATUS_DONE, commit)


def unmark_tournament_done(conn: sqlite3.Connection, tournament_id: int,
                           commit: bool = False) -> None:
    """Re-open a done tournament so it is scraped again (missing decks)."""
    set_tournament_status(conn, tournament_id, TOURNAMENT_STATUS_IN_PROGRESS, commit)


def set_tournament_total_decks(conn: sqlite3.Connection, tournament_id: int,
                               total_decks: int, commit: bool = False) -> None:
    """Store how many deck links the tournament page listed (pre-cap)."""
    conn.execute("UPDATE tournaments SET total_decks=? WHERE id=?",
                 (total_decks, tournament_id))
    if commit:
        conn.commit()


def set_tournament_deck_status(conn: sqlite3.Connection, tournament_id: int,
                                url: str, status: str, attempts: int | None = None,
                                warning_attempts: int | None = None,
                                commit: bool = False) -> None:
    """Record the scrape status of one deck link.

    ``attempts``/``warning_attempts`` default per status: scraping (success) resets
    both counters to 0, terminal statuses (skipped / permanent-failed /
    permanent-warning) pin them to ``FAILURES_TO_SKIP`` / ``WARNINGS_TO_PERMANENT``,
    anything else keeps the stored values.
    """
    url = url.removesuffix("/").lower()
    now = datetime.now(timezone.utc).isoformat()
    row = conn.execute(
        "SELECT attempts, warning_attempts FROM tournament_decks "
        "WHERE tournament_id=? AND url=?", (tournament_id, url)).fetchone()
    current_attempts, current_warnings = row if row else (0, 0)
    if status == DECK_STATUS_SCRAPED:
        attempts, warning_attempts = 0, 0
    elif status in TERMINAL_DECK_STATUSES:
        attempts = attempts if attempts is not None else FAILURES_TO_SKIP
        warning_attempts = (warning_attempts if warning_attempts is not None
                            else WARNINGS_TO_PERMANENT)
    else:
        attempts = current_attempts if attempts is None else attempts
        warning_attempts = (current_warnings if warning_attempts is None
                            else warning_attempts)
    conn.execute("""
        INSERT INTO tournament_decks
            (tournament_id, url, status, attempts, warning_attempts, scraped_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(tournament_id, url) DO UPDATE SET
            status=excluded.status, attempts=excluded.attempts,
            warning_attempts=excluded.warning_attempts, scraped_at=excluded.scraped_at
    """, (tournament_id, url, status, attempts, warning_attempts,
          now if status != DECK_STATUS_PENDING else None))
    if commit:
        conn.commit()


def record_deck_failure(conn: sqlite3.Connection, tournament_id: int, url: str,
                        skip_after: int = FAILURES_TO_SKIP,
                        commit: bool = False) -> str:
    """Record one more failed scrape attempt for a deck link and return its new status.

    The failure counter is global per deck URL (a removed deck page fails in every
    tournament that links it). Once it reaches ``skip_after``, the deck is declared
    permanently failed — every tournament_decks row for the URL becomes
    'permanent_failed' and the scraper never fetches it again.
    """
    url = url.removesuffix("/").lower()
    now = datetime.now(timezone.utc).isoformat()
    attempts = (conn.execute(
        "SELECT MAX(attempts) FROM tournament_decks WHERE url=?", (url,)).fetchone()[0]
        or 0) + 1
    status = (DECK_STATUS_PERMANENT_FAILED if attempts >= skip_after
              else DECK_STATUS_FAILED)
    conn.execute(
        "UPDATE tournament_decks SET status=?, attempts=?, scraped_at=? WHERE url=?",
        (status, attempts, now, url))
    # the current tournament's row must exist (sync_tournament_decks ensures it)
    conn.execute(
        "INSERT OR IGNORE INTO tournament_decks (tournament_id, url, status, attempts, "
        "scraped_at) VALUES (?, ?, ?, ?, ?)",
        (tournament_id, url, status, attempts, now))
    if commit:
        conn.commit()
    return status


def record_deck_warning(conn: sqlite3.Connection, tournament_id: int, url: str,
                        warn_after: int = WARNINGS_TO_PERMANENT,
                        commit: bool = False) -> str:
    """Record one more card-count warning for a deck link and return its new status.

    Mirrors :func:`record_deck_failure` but in the warning lane: a deck that builds
    yet trips the card-count validation (e.g. >4 copies of a card, or a commander
    deck with 2 copies) is kept but marked 'warning' first; if the next run still
    warns, it becomes 'permanent_warning' and is never refetched.
    """
    url = url.removesuffix("/").lower()
    now = datetime.now(timezone.utc).isoformat()
    warned = (conn.execute(
        "SELECT MAX(warning_attempts) FROM tournament_decks WHERE url=?", (url,)).fetchone()[0]
        or 0) + 1
    status = (DECK_STATUS_PERMANENT_WARNING if warned >= warn_after
              else DECK_STATUS_WARNING)
    conn.execute(
        "UPDATE tournament_decks SET status=?, warning_attempts=?, scraped_at=? WHERE url=?",
        (status, warned, now, url))
    conn.execute(
        "INSERT OR IGNORE INTO tournament_decks (tournament_id, url, status, "
        "warning_attempts, scraped_at) VALUES (?, ?, ?, ?, ?)",
        (tournament_id, url, status, warned, now))
    if commit:
        conn.commit()
    return status


def sync_tournament_decks(conn: sqlite3.Connection, tournament_id: int,
                          urls: list[str]) -> None:
    """Ensure deck-link rows exist for every URL (new ones start 'pending')."""
    for url in urls:
        conn.execute(
            "INSERT OR IGNORE INTO tournament_decks (tournament_id, url, status) "
            "VALUES (?, ?, ?)",
            (tournament_id, url.removesuffix("/").lower(), DECK_STATUS_PENDING))


def get_tournament_deck_statuses(conn: sqlite3.Connection,
                                 tournament_id: int) -> dict[str, str]:
    """Return {normalized_url: status} of all known deck links of a tournament."""
    try:
        return {u: s for u, s in conn.execute(
            "SELECT url, status FROM tournament_decks WHERE tournament_id=?",
            (tournament_id,))}
    except sqlite3.OperationalError:
        return {}


def load_tournament_statuses(conn: sqlite3.Connection, fmt: str | None = None,
                             source: str | None = None) -> dict[str, str]:
    """Return {normalized_url: status} for stored tournaments (optionally filtered)."""
    sql = "SELECT url, status FROM tournaments WHERE url IS NOT NULL"
    params: list = []
    if fmt:
        sql += " AND format=?"
        params.append(fmt)
    if source:
        sql += " AND source=?"
        params.append(source)
    try:
        return {u.removesuffix("/").lower(): s for u, s in conn.execute(sql, params)}
    except sqlite3.OperationalError:
        return {}


def load_done_tournament_urls(conn: sqlite3.Connection, fmt: str | None = None,
                              source: str | None = None) -> set[str]:
    """Return normalized URLs of tournaments stored as done."""
    return {url for url, status in load_tournament_statuses(conn, fmt, source).items()
            if status == TOURNAMENT_STATUS_DONE}


def tournament_status_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Return per-status tournament counts (e.g. {'open': 12, 'done': 2341})."""
    try:
        return dict(conn.execute(
            "SELECT status, COUNT(*) FROM tournaments GROUP BY status").fetchall())
    except sqlite3.OperationalError:
        return {}


def count_stats(conn: sqlite3.Connection) -> tuple[int, int]:
    tournaments = conn.execute("SELECT COUNT(*) FROM tournaments").fetchone()[0]
    decks = conn.execute("SELECT COUNT(*) FROM decks").fetchone()[0]
    return tournaments, decks
