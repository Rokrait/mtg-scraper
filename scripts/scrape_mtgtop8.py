"""
    scripts.scrape_mtgtop8.py
    ~~~~~~~~~~~~~~~~~~~~~~~~
    Scrape paper/tabletop MTGTop8 decks for given formats and export them as JSON
    deck files plus a JSONL deck DB dump suitable for loading into a deck database.

    Discovery walks MTGTop8's search pages (https://www.mtgtop8.com/search?format=MO,
    &current_page=N, newest first, events back to 2011) and keeps:
        - paper events only (event names with MTGO/Arena words are skipped, and each
          scraped deck is checked against its event page's platform marker), and
        - events newer than --max-age-days (e.g. 730 = the last 2 years).

    Progress is cached under var/cache/ so re-runs resume where they stopped:
        - var/cache/mtgtop8_discovery_<fmt>.json   - discovered event pages
        - var/cache/mtgtop8_scraped_decks.json     - already-scraped deck URLs

    Usage (from the repo root):
        .venv/bin/python scripts/scrape_mtgtop8.py --formats modern --max-age-days 730 --limit 0
        # decks land in the sibling mtg-db data dir by default
        # (data/decks/modern/decks.db); override with MTG_DATA_DIR if it differs

    Outputs:
        data/decks/<format>/decks.db       - one SQLite deck DB (tournaments +
                                                  decks tables) per scraped format;
                                                  several formats split across folders.
                                                  With an explicit --sqlite <path>,
                                                  all formats share that one DB file.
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
import re
import time
from datetime import date as date_cls, timedelta

from mtg import VAR_DIR
from mtg.deck import dbpaths
from mtg.deck.cardrules import validate_card_rules
from mtg.deck.db import find_done_tournament, load_canonical_ids, \
    load_scraped_deck_urls, mark_tournament_done, should_skip_deck, upsert_deck, \
    upsert_tournament
from mtg.deck.deckdb_cache import canonical_decklist_id, load_shared_cache, \
    save_shared_cache, seed_ids_from_deck_jsons, seed_urls_from_deck_jsons
from mtg.deck.scrapers.mtgtop8 import MtgTop8EventScraper
from mtg.gstate import UrlsStateManager
from mtg.scryfall import aggregate
from mtg.utils.scrape import Throttling, fetch_soup

_log = logging.getLogger(__name__)

CACHE_DIR = VAR_DIR / "cache"
SCRAPED_KEY = "mtgtop8"  # UrlsStateManager channel used for the deck-scraped cache

FORMAT_CODES = {
    "modern": "MO",
    "commander": "cEDH",
    "cEDH": "cEDH",
    "duel": "EDH",
    "pioneer": "PI",
    "legacy": "LE",
    "vintage": "VI",
    "pauper": "PAU",
    "standard": "ST",
}

DECK_URL_TEMPLATE = "https://www.mtgtop8.com"

ONLINE_EVENT_WORDS = ("mtgo", "magic online", "mtga", "arena")
META_CONTAINER_WORDS = ("decks to beat", "rogue corner")
ONLINE_EVENT_SOURCES = ("mtgo.com", "mtgarena", "arena")

EVENT_LINK_RE = re.compile(r"event\?e=\d+&f=")
DECK_LINK_RE = re.compile(r"event\?e=\d+&d=")


def is_online_event(name: str) -> bool:
    return any(word in name.lower() for word in ONLINE_EVENT_WORDS)


def is_meta_container(name: str) -> bool:
    return any(word in name.lower() for word in META_CONTAINER_WORDS)


# ---------------------------------------------------------------- caching

def _discovery_cache_path(fmt: str) -> Path:
    return CACHE_DIR / f"mtgtop8_discovery_{fmt}.json"


def load_cached_events(fmt: str, cutoff) -> list[dict]:
    path = _discovery_cache_path(fmt)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    events = data.get("events") or []
    if cutoff:
        kept = []
        for e in events:
            date_str = e.get("date")
            if not date_str:
                kept.append(e)
                continue
            with contextlib.suppress(ValueError):
                if date_cls.fromisoformat(date_str) >= cutoff:
                    kept.append(e)
        events = kept
    return events


def save_cached_events(fmt: str, events: list[dict]) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    _discovery_cache_path(fmt).write_text(
        json.dumps({"events": events}, ensure_ascii=False, indent=1, default=str),
        encoding="utf-8")


def get_format_events(fmt_code: str, pages: int = 0, delay: float = 1.0,
                      max_age_days: int | None = None) -> list[dict]:
    """Return paper event dicts ({url, name, date}) for the format, newest first.

    Walks the MTGTop8 search pages (25 deck rows each) until the age cutoff is hit or
    the results run out. Cached events are reused on re-runs.
    """
    cutoff = (date_cls.today() - timedelta(days=max_age_days)) if max_age_days else None
    cached = load_cached_events(fmt_code, cutoff)
    resume = bool(cached)
    if resume:
        _log.info(f"Resuming discovery from cache: {len(cached)} event(s) already known")
    known_urls = {e["url"] for e in cached}
    events = []
    page = 0
    prev_row_keys = None
    while True:
        page += 1
        if pages and page > pages:
            break
        url = f"{DECK_URL_TEMPLATE}/search?format={fmt_code}"
        if page > 1:
            url += f"&current_page={page}"
        _log.info(f"Discovering events from: {url!r}")
        soup = fetch_soup(url)
        rows = [tr for tr in soup.find_all("tr") if tr.find("a", href=EVENT_LINK_RE)]
        if not rows:
            _log.info("No event rows on this page — reached the end of the results.")
            break
        # A single big event can fill several consecutive pages with an identical set
        # of deck-row hrefs, so the repeat check fires prematurely and cuts discovery
        # short. Only use it when there's NO age cutoff (guard against a runaway loop);
        # with --max-age-days the cutoff is the real stop condition.
        if not cutoff:
            row_keys = tuple(a["href"] for a in soup.find_all("a", href=EVENT_LINK_RE))
            if row_keys == prev_row_keys:
                _log.info("Search results repeat the previous page — reached the end.")
                break
            prev_row_keys = row_keys
        added, too_old = 0, False
        for tr in rows:
            event_a = tr.find("a", href=EVENT_LINK_RE)
            name = event_a.text.strip()
            date = None
            tds = tr.find_all("td")
            if tds:
                with contextlib.suppress(ValueError):
                    date = date_cls.strptime(tds[-1].get_text(strip=True), "%d/%m/%y")
            if cutoff and date and date < cutoff:
                too_old = True
                continue
            if not name or is_online_event(name) or is_meta_container(name):
                continue
            event_url = f"{DECK_URL_TEMPLATE}/{event_a['href']}"
            if event_url in known_urls:
                continue  # cached, or repeated results page
            known_urls.add(event_url)
            events.append({"url": event_url, "name": name, "date": date})
            added += 1
        # unlike MTGDecks, new events shift the pagination, so a page with no new
        # rows is not the end — page until the results repeat or the cutoff is hit
        if too_old:
            break
        if delay:
            time.sleep(delay)
    result = events + cached
    save_cached_events(fmt_code, result)
    _log.info(f"Discovery done: {len(result)} event(s) total ({len(events)} new)")
    return result


# ---------------------------------------------------------------- scraping

def is_paper_deck(deck) -> bool:
    """True if the deck's recorded event is a paper/tabletop tournament."""
    event = deck.metadata.get("event") or {}
    if play_mode := event.get("play_mode"):
        return play_mode == "paper"
    source = str(event.get("source", "")).lower()
    if any(word in source for word in ONLINE_EVENT_SOURCES):
        return False
    return "players" in event


def to_db_record(deck, section, playset):
    card = playset[0]
    return {
        "name": card.first_face_name,
        "set": card.set.upper(),
        "collector_number": card.collector_number,
        "quantity": len(playset),
        "section": section,
        "type_line": card.type_line,
        "colors": card.colors,
        "mana_cost": card.mana_cost,
    }


def deck_to_db_data(deck) -> dict:
    entries = []
    for playset in aggregate(*deck.maindeck).values():
        entries.append(to_db_record(deck, "main", playset))
    for playset in aggregate(*deck.sideboard).values():
        entries.append(to_db_record(deck, "sideboard", playset))
    if deck.commander:
        entries.append(to_db_record(deck, "commander", [deck.commander]))
    if deck.partner_commander:
        entries.append(to_db_record(deck, "commander", [deck.partner_commander]))
    if deck.companion:
        entries.append(to_db_record(deck, "companion", [deck.companion]))
    counts = {}
    for entry in entries:
        counts[entry["section"]] = counts.get(entry["section"], 0) + entry["quantity"]
    # persist the card-count rule check so the deck can be flagged — a deck that
    # exceeds the copy limit or carries unresolvable ("Unknown Card") entries is
    # still kept, but marked "suspicious" for the frontend
    card_rules = validate_card_rules(deck)
    unknowns = deck.metadata.get("unknown_cards") or []
    if unknowns:
        card_rules["suspicious"] = True
        card_rules["issues"] = [*(card_rules.get("issues") or [])] + [
            f"{qty}x {name} (unknown card)" for qty, name in unknowns]
    deck.metadata["card_rules"] = card_rules
    return {
        "name": deck.name,
        "format": deck.format,
        "source": deck.source,
        "url": deck.url,
        "event": deck.metadata.get("event"),
        "paper": is_paper_deck(deck),
        "author": deck.metadata.get("author"),
        "commander": deck.commander.name if deck.commander else None,
        "partner_commander": deck.partner_commander.name if deck.partner_commander else None,
        "colors": list(deck.color.value),
        "color_identity": list(deck.color_identity.value),
        "archetype": deck.archetype.value if deck.archetype else None,
        "theme": deck.theme,
        "avg_cmc": round(deck.avg_cmc, 2),
        "total_price_usd": round(deck.total_price, 2),
        "avg_price_usd": round(deck.avg_price, 2) if deck.avg_price else None,
        "counts": counts,
        "entries": entries,
        "card_rules": card_rules,
    }


def scrape_format(fmt: str, limit: int, pages: int, delay: float = 1.0,
                  max_age_days: int | None = None, scraped_cache: set[str] | None = None,
                  decklist_ids: set[str] | None = None, sqlite_conn=None) -> list:
    fmt_code = FORMAT_CODES[fmt]
    events = get_format_events(fmt_code, pages, delay, max_age_days)
    scraped_norm = {u.removesuffix("/").lower() for u in (scraped_cache or set())}
    pending, changed = [], False
    for e in events:
        urls = e.get("deck_urls")
        if not e.get("done") and urls and all(
                u.removesuffix("/").lower() in scraped_norm for u in urls):
            e["done"] = True  # every stored deck URL was scraped — skip without fetching
            changed = True
        if not e.get("done"):
            pending.append(e)
    if changed:
        save_cached_events(fmt_code, events)
    if len(events) != len(pending):
        _log.info(f"{len(events) - len(pending)} event(s) already done (skipped); "
                  f"{len(pending)} remaining")
    _log.info(f"Found {len(pending)} paper event page(s) for format {fmt!r} (code {fmt_code})")

    decks, seen_ids = [], set()
    for i, event in enumerate(pending, start=1):
        event_url, event_name = event["url"], event["name"]
        _log.info(f"Scraping event {i}/{len(pending)}: {event_name!r} ({event_url})")
        # cross-site cache: skip events whose decks were fully scraped by another site
        if sqlite_conn is not None and (match := find_done_tournament(
                sqlite_conn, event_name, date=event.get("date"), fmt=fmt)):
            _log.info(f"Skipping event already scraped by {match[1]!r}: {event_name!r}")
            event["done"] = True
            save_cached_events(fmt_code, events)
            continue
        scraper = MtgTop8EventScraper(event_url)
        added = 0
        tid = None
        if sqlite_conn is not None:
            tid = upsert_tournament(
                sqlite_conn, "mtgtop8.com", event_url, event_name, fmt,
                date=event.get("date"), players=None, level=None)
        for deck in scraper.scrape_decks():
            if deck.decklist_id in seen_ids:
                continue
            canonical_id = canonical_decklist_id(deck)
            if sqlite_conn is not None:
                skip = should_skip_deck(sqlite_conn, canonical_id, deck.source)
            else:
                skip = decklist_ids is not None and canonical_id in decklist_ids
            if skip:
                _log.info(f"Skipping deck already scraped by another source: {deck.name!r}")
                if scraped_cache is not None and deck.url:
                    scraped_cache.add(deck.url)  # remember the URL so it's skipped pre-fetch
                continue
            if not is_paper_deck(deck):
                _log.info(f"Skipping non-paper deck: {deck.name!r}")
                continue
            seen_ids.add(deck.decklist_id)
            decks.append(deck)
            added += 1
            if sqlite_conn is not None:
                ev = deck.metadata.get("event") or {}
                upsert_tournament(
                    sqlite_conn, "mtgtop8.com", event_url, event_name, fmt,
                    date=ev.get("date") or event.get("date"),
                    players=ev.get("players"), level=None, metadata=ev)
                db_data = deck_to_db_data(deck)
                upsert_deck(sqlite_conn, tid, deck, canonical_id, deck.decklist,
                            db_data["entries"], deck.metadata)
            _log.info(f"Got deck {len(decks)}: {deck.name!r} ({deck.format})")
            if scraped_cache is not None and deck.url:
                scraped_cache.add(deck.url)
            if decklist_ids is not None:
                decklist_ids.add(canonical_id)
            if 0 < limit <= len(decks):
                return decks
        event["done"] = added == 0 and not any(
            UrlsStateManager().is_failed(u)
            for u in getattr(scraper, "_deck_urls", []))  # failures are retried next run
        event["deck_urls"] = [u.removesuffix("/") for u in getattr(scraper, "_deck_urls", [])]
        if event["done"]:
            _log.info(f"Event {i}/{len(pending)} complete (all decks cached)")
        if sqlite_conn is not None:
            if event["done"] and tid is not None:
                mark_tournament_done(sqlite_conn, tid)
            sqlite_conn.commit()
        save_cached_events(fmt_code, events)
        if scraped_cache is not None and decklist_ids is not None:
            save_shared_cache(scraped_cache, decklist_ids)  # persist progress after each event
        if added and delay:
            time.sleep(delay)  # wait before switching to the next event
    return decks


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--formats", default="modern,commander",
        help="comma-separated formats to scrape (default: modern,commander)")
    parser.add_argument("--limit", type=int, default=10,
                        help="max decks per format; 0 = all decks (default: 10)")
    parser.add_argument(
        "--max-age-days", type=int, default=None,
        help="only consider events newer than this many days, e.g. 730 for the last "
             "2 years (default: no cutoff)")
    parser.add_argument(
        "--pages", type=int, default=0,
        help="max search pages per format; 0 = keep going until events run out or "
             "--max-age-days is reached (default: 0)")
    parser.add_argument(
        "--delay", type=float, default=1.0,
        help="seconds to wait between deck/page fetches (default: 1)")
    parser.add_argument(
        "--sqlite", default=None,
        help="SQLite deck DB path (tournaments + decks tables). Default: one DB per "
             "format under data/decks/<format>/decks.db of the centralized mtg-db "
             "data dir ($MTG_DATA_DIR, or the sibling mtg-db/data when unset); "
             "'none' disables")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s: %(message)s")

    # the per-deck fetch pace is governed by the scrapers' THROTTLING — drive it from --delay
    MtgTop8EventScraper.THROTTLING = Throttling(args.delay, 0.15)

    # SQLite deck store(s): by default one DB per requested format in the
    # centralized mtg-db data dir ($MTG_DATA_DIR/decks/<format>/decks.db), so
    # scraping several formats in one run splits them across their folders.
    # An explicit --sqlite <path> keeps the legacy single shared DB; --sqlite none
    # disables the DB (resume still works via the shared JSON cache).
    requested_formats = [fmt.strip() for fmt in args.formats.split(",") if fmt.strip()]
    valid_formats = [fmt for fmt in requested_formats if fmt in FORMAT_CODES]
    for fmt in requested_formats:
        if fmt not in FORMAT_CODES:
            _log.error(f"Unsupported format: {fmt!r}. Use one of: {sorted(FORMAT_CODES)}")
    db_conns: dict = {}
    if args.sqlite is None or str(args.sqlite).lower() != "none":
        try:
            db_conns = dbpaths.open_deck_dbs(valid_formats, args.sqlite)
        except RuntimeError as exc:
            _log.error(exc)
            return 1
        if args.sqlite is None:
            for fmt in db_conns:
                _log.info(f"SQLite deck DB ({fmt}): {dbpaths.deck_db_path(fmt)}")
        else:
            _log.info(f"SQLite deck DB: {args.sqlite}")
    sqlite_conns = list(dict.fromkeys(db_conns.values()))

    # resume support: the shared cache (with the MTGDecks scraper) holds
    # already-scraped deck URLs (same-site skip) and decklist IDs (cross-site skip);
    # the deck DBs seed them too, so re-runs need no JSON cache at all
    scraped_cache, decklist_ids = load_shared_cache()
    added_urls = seed_urls_from_deck_jsons(scraped_cache)  # merge, not only on empty cache
    if added_urls:
        _log.info(f"Seeded deck cache with {added_urls} URL(s) from existing deck JSONs")
    if not decklist_ids:
        added = seed_ids_from_deck_jsons(decklist_ids)
        if added:
            _log.info(f"Seeded deck cache with {added} canonical deck ID(s) from existing deck JSONs")
    if sqlite_conns:
        db_urls, db_ids = set(), set()
        for conn in sqlite_conns:
            db_urls |= load_scraped_deck_urls(conn)
            db_ids |= load_canonical_ids(conn)
        if db_urls or db_ids:
            _log.info(f"Seeded deck cache from the deck DBs: {len(db_urls)} URL(s), "
                      f"{len(db_ids)} canonical deck ID(s)")
        scraped_cache |= db_urls
        decklist_ids |= db_ids
    if added_urls or sqlite_conns:
        save_shared_cache(scraped_cache, decklist_ids)
    manager = UrlsStateManager()
    manager.current_channel = SCRAPED_KEY
    manager.update_scraped({SCRAPED_KEY: scraped_cache})
    if scraped_cache or decklist_ids:
        _log.info(f"Resuming: {len(scraped_cache)} scraped deck URL(s), "
                  f"{len(decklist_ids)} decklist ID(s) (will be skipped)")

    for fmt in valid_formats:
        decks = scrape_format(fmt, args.limit, args.pages, args.delay,
                              args.max_age_days, scraped_cache, decklist_ids,
                              db_conns.get(fmt))
        _log.info(f"Scraped {len(decks)} {fmt} deck(s)")
    for conn in sqlite_conns:
        conn.commit()
        conn.close()
    if args.sqlite is None:
        _log.info("Done — SQLite deck DBs: "
                  + ", ".join(f"{fmt}={dbpaths.deck_db_path(fmt)}" for fmt in db_conns))
    else:
        _log.info(f"Done — SQLite deck DB: {args.sqlite}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
