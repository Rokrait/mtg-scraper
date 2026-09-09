"""
    scripts.scrape_mtgdecks.py
    ~~~~~~~~~~~~~~~~~~~~~~~~~~
    Scrape paper/tabletop tournament decks from MTGDecks.net (the primary source) using
    the repo's MtgDecksNet scrapers and export them as JSON deck files plus a JSONL
    deck DB dump.

    MTGDecks lists ALL players of a tournament (MTGTop8 often only the top 3-4) with
    per-deck metadata: rank, match record, win %, archetype, spiciness, deck price
    (paper + MTGO). Individual decklist pages add the full main deck and sideboard
    with per-card prices and rarities. All of it is parsed by
    mtg/deck/scrapers/mtgdecksnet.py; this script is just the driver that discovers
    paper tournaments and dumps the scraped Deck objects into DB records.

    Cloudflare: a persistent Chrome profile (var/mtgdecks_profile) is reused across
    runs. Log in once with --login to solve the challenge for good.

    Usage (from the repo root):
        # easiest: log in to mtgdecks.net in your NORMAL Chrome, close Chrome, then
        # copy its profile — the scraper then runs with your real session
        PYTHONPATH=. .venv/bin/python scripts/scrape_mtgdecks.py --copy-profile

        # one-time: log in with your MTGDecks account (solves Cloudflare, saves profile)
        PYTHONPATH=. .venv/bin/python scripts/scrape_mtgdecks.py --login

        # verify the saved login state still works (headless check)
        PYTHONPATH=. .venv/bin/python scripts/scrape_mtgdecks.py --check-auth

        # if Cloudflare blocks the browser ("Sorry, you have been blocked"):
        # reset the profile for a fresh browser identity, then log in again
        PYTHONPATH=. .venv/bin/python scripts/scrape_mtgdecks.py --reset-profile
        PYTHONPATH=. .venv/bin/python scripts/scrape_mtgdecks.py --login

        # then scrape (one visible Chrome window opens and is reused for the run);
        # decks land per format in the centralized mtg-db data dir — the sibling
        # mtg-db/data is auto-detected; override with MTG_DATA_DIR if it differs
        # ($MTG_DATA_DIR/decks/modern/decks.db, .../commander/decks.db)
        PYTHONPATH=. .venv/bin/python scripts/scrape_mtgdecks.py \
            --formats modern,commander --limit 10

        # scraping without a browser window (Cloudflare may challenge-loop it)
        PYTHONPATH=. .venv/bin/python scripts/scrape_mtgdecks.py --headless

    Outputs:
        data/decks/<format>/decks.db   - one SQLite deck DB (tournaments +
                                                  decks tables) per scraped format;
                                                  scraping several formats in one run
                                                  splits them across their folders.
                                                  With an explicit --sqlite <path>,
                                                  all formats share that one DB file.

    Resume/status tracking (data/decks/<format>/decks.db):
        tournaments.status      = 'open' | 'in_progress' | 'done' (all decks within
                                  the current cap scraped)
        tournament_decks.status = 'pending' | 'scraped' | 'failed' | 'warning' |
                                  'skipped' | 'permanent_failed' |
                                  'permanent_warning' per deck link, so interrupted
                                  tournaments resume exactly where they stopped and
                                  never re-fetch finished decks. 'failed' and
                                  'warning' are retried next run (a warning keeps a
                                  deck that built but trips the card-count
                                  validation); a deck that fails/warns
                                  FAILURES_TO_SKIP / WARNINGS_TO_PERMANENT times
                                  across runs is declared permanent and is never
                                  fetched again.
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
import signal
import time
from datetime import date as date_cls, timedelta
from urllib.parse import urlparse

import dateutil.parser

import mtg.deck.scrapers.mtgdecksnet as mtgdecksnet
from mtg import VAR_DIR
from mtg.deck import dbpaths
from mtg.deck.cardrules import validate_card_entries, validate_card_rules
from mtg.deck.db import DECK_STATUS_PERMANENT_FAILED, DECK_STATUS_SCRAPED, \
    DECK_STATUS_SKIPPED, FAILURES_TO_SKIP, TOURNAMENT_STATUS_DONE, \
    TOURNAMENT_STATUS_IN_PROGRESS, TOURNAMENT_STATUS_OPEN, backfill_card_checks, \
    deck_by_url, deck_cards_from_url, find_done_tournament, load_canonical_ids, \
    load_done_tournament_urls, load_scraped_deck_urls, load_skipped_deck_urls, \
    load_tournament_statuses, record_deck_failure, set_tournament_deck_status, \
    set_tournament_status, set_tournament_total_decks, should_skip_deck, \
    sync_tournament_decks, tournament_status_counts, unmark_tournament_done, \
    upsert_deck, upsert_tournament
from mtg.deck.deckdb_cache import canonical_decklist_id, load_shared_cache, \
    save_shared_cache, seed_ids_from_deck_jsons, seed_urls_from_deck_jsons
from mtg.deck.scrapers.mtgdecksnet import MtgDecksNetDeckScraper, MtgDecksNetTournamentScraper, \
    URL_PREFIX, fetch_playwright_soup, scrape_cap_for_size
from mtg.gstate import UrlsStateManager
from mtg.scryfall import aggregate
from mtg.utils.scrape import Throttling

_log = logging.getLogger(__name__)

CACHE_DIR = VAR_DIR / "cache"
SCRAPED_KEY = "mtgdecks"  # UrlsStateManager channel used for the deck-scraped cache
LOG_FILE = VAR_DIR / "logs" / "scrape_mtgdecks.log"
FAILED_DECKS_FILE = VAR_DIR / "output" / "failed_decks.json"

FORMATS = {
    "modern": "Modern",
    "commander": "Commander",
    "pioneer": "Pioneer",
    "legacy": "Legacy",
    "vintage": "Vintage",
    "pauper": "Pauper",
    "standard": "Standard",
}
ONLINE_EVENT_WORDS = ("mtgo", "magic online", "mtga", "arena")


def is_online_event(name: str) -> bool:
    return any(word in name.lower() for word in ONLINE_EVENT_WORDS)


def is_online_row(tds) -> bool:
    """True if the row's platform icon marks an MTGO/Arena (online-only) event."""
    if len(tds) > 5:
        for img in tds[5].find_all("img"):
            label = f"{img.get('alt') or ''} {img.get('title') or ''}".lower()
            if any(word in label for word in ("mtgo", "arena", "mtga")):
                return True
    return False


def parse_level(level_cell) -> int | None:
    """Parse the star-glyphicon tournament level: 1-3 small stars, one big star = 4."""
    if level_cell is None:
        return None
    stars = level_cell.find_all("span", class_="glyphicon-star")
    if not stars:
        return None
    if any("16px" in (star.get("style") or "") for star in stars):
        return 4  # one big star = huge tournament
    return min(len(stars), 3)


def login() -> None:
    """Open a headed browser for one-time manual login (solves Cloudflare once)."""
    mtgdecksnet.login()


def _discovery_cache_path(fmt: str) -> Path:
    return CACHE_DIR / f"mtgdecks_discovery_{fmt}.json"


def load_cached_tournaments(fmt: str, cutoff) -> list[dict]:
    """Load previously discovered tournaments for ``fmt`` (dropping those past the cutoff)."""
    path = _discovery_cache_path(fmt)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    tournaments = data.get("tournaments") or []
    if cutoff:
        kept = []
        for t in tournaments:
            date_str = (t.get("event") or {}).get("date")
            if not date_str:
                kept.append(t)
                continue
            with contextlib.suppress(ValueError):
                if date_cls.fromisoformat(date_str) >= cutoff:
                    kept.append(t)
        tournaments = kept
    return tournaments


def save_cached_tournaments(fmt: str, tournaments: list[dict]) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    _discovery_cache_path(fmt).write_text(
        json.dumps({"tournaments": tournaments}, ensure_ascii=False, indent=1, default=str),
        encoding="utf-8")


def group_failed_by_format(failed_urls: set[str]) -> dict[str, list[str]]:
    """Group failed deck URLs by their MTGDecks format path segment (e.g. 'Modern')."""
    groups = {}
    for url in sorted(failed_urls):
        path = urlparse(url).path.strip("/")
        key = path.split("/")[0] if path else "unknown"
        groups.setdefault(key, []).append(url)
    return groups


def write_failed_report(failed_urls: set[str], path: Path,
                        skipped_urls: set[str] | None = None) -> None:
    """Write this run's failed and permanently skipped deck URLs to a JSON report.

    Failed decks are retried on the next run (they are never added to the scraped
    cache); a deck that has failed FAILURES_TO_SKIP times across runs is declared
    permanently failed ('permanent_failed') instead and is then never fetched again.
    """
    skipped_urls = set(skipped_urls or ())
    failed_urls = set(failed_urls) - skipped_urls
    if not failed_urls and not skipped_urls:
        _log.info(f"No failed deck URLs this run — nothing written to {path}")
        return
    groups = group_failed_by_format(failed_urls)
    report = {"count": len(failed_urls), "failed_deck_urls": sorted(failed_urls),
              "by_format": groups,
              "skipped_deck_urls": sorted(skipped_urls)}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    _log.warning(f"{len(failed_urls)} deck(s) failed to scrape — report written to {path}")
    for fmt_name, urls in groups.items():
        _log.warning(f"  {fmt_name}: {len(urls)} failed deck(s)")
    for url in sorted(failed_urls):
        _log.warning(f"FAILED DECK: {url}")
    for url in sorted(skipped_urls):
        _log.warning(f"SKIPPED DECK (permanently gone): {url}")


def discover_tournaments(fmt: str, pages: int = 0, delay: float = 5.0,
                         max_age_days: int | None = None) -> list[dict]:
    """Return paper tournament entries from the MTGDecks format listing.

    ``pages=0`` keeps paging until the listing runs out or (with ``max_age_days``)
    the tournaments become older than the cutoff.
    """
    fmt_path = FORMATS[fmt]
    cutoff = (date_cls.today() - timedelta(days=max_age_days)) if max_age_days else None
    cached = load_cached_tournaments(fmt, cutoff)
    resume = bool(cached)
    if resume:
        _log.info(f"Resuming discovery from cache: {len(cached)} tournament(s) already known")
    seen_urls = {t["url"] for t in cached}
    tournaments = []
    page = 0
    while True:
        page += 1
        if pages and page > pages:
            break
        # platform:tabletop — only paper/tabletop tournaments (no MTGO/Arena)
        url = f"{URL_PREFIX}/{fmt_path}/tournaments/page:{page}/platform:tabletop"
        _log.info(f"Discovering tournaments from: {url!r}")
        soup, _, _ = fetch_playwright_soup(
            url, xpath="//a[contains(@href, '-tournament-')]",
            retry_on_challenge=True, timeout=30)
        added, too_old = 0, False
        for a_tag in soup.find_all("a", href=lambda h: h and "-tournament-" in h):
            tr = a_tag.find_parent("tr")
            if not tr:
                continue
            tds = tr.find_all("td")
            cells = [c.get_text(" ", strip=True) for c in tds]
            if len(cells) < 4:
                continue
            date_cell, fmt_cell, name_cell, players_cell = cells[:4]
            level = parse_level(tds[4]) if len(tds) > 4 else None
            name = a_tag.text.strip()
            if not name or is_online_event(name) or is_online_row(tds):
                continue
            if fmt_cell and fmt_path.lower() not in fmt_cell.lower():
                continue
            players = None
            with contextlib.suppress(ValueError):
                players = int(re.sub(r"\D", "", players_cell) or 0) or None
            date = None
            with contextlib.suppress(ValueError):
                date = dateutil.parser.parse(date_cell.split()[0]).date()
            if cutoff and date and date < cutoff:
                too_old = True
                continue
            tour_url = f"{URL_PREFIX}{a_tag['href']}"
            if tour_url in seen_urls:
                continue  # cached, or the site repeats the last page beyond the max
            seen_urls.add(tour_url)
            tournaments.append({
                "event": {"name": name, "players": players, "date": date,
                          "level": level},
                "url": tour_url,
            })
            added += 1
        # stop when: past the age cutoff, a page added nothing new (max page reached,
        # listing exhausted or repeated), or (no cutoff) 60 tournaments collected
        if too_old or added == 0 or (cutoff is None and len(tournaments) >= 60):
            if added == 0 and not too_old and not resume:
                _log.info("No new tournaments on this page — reached the last listing page.")
            break
        if delay:
            time.sleep(delay)
    result = tournaments + cached
    save_cached_tournaments(fmt, result)
    _log.info(f"Discovery done: {len(result)} tournament(s) total ({len(tournaments)} new)")
    return result


def _cap_for(total_decks: int) -> int:
    """Current per-tournament deck cap (CLI override, or the tiered default)."""
    max_decks = MtgDecksNetTournamentScraper.MAX_DECKS
    if max_decks is not None:
        return min(total_decks, max_decks)
    return scrape_cap_for_size(total_decks)


def _decks_complete(tournament: dict, scraped_norm: set[str],
                    skipped_norm: set[str] | None = None) -> bool:
    """True if the tournament already has every deck its current cap requires.

    ``deck_count`` (recorded since the tiered caps landed) anchors the cap to
    the tournament's real size. Entries cached by older runs have no
    ``deck_count`` and count as incomplete, so they are re-fetched once.
    Permanently skipped (removed) deck pages count as complete.
    """
    skipped_norm = skipped_norm or set()
    urls = tournament.get("deck_urls") or []
    total = tournament.get("deck_count")
    if not urls or total is None:
        return False
    cap = _cap_for(total)
    done = scraped_norm | skipped_norm
    return len(urls) >= cap and all(u.removesuffix("/").lower() in done for u in urls[:cap])


def scrape_format(fmt: str, limit: int, pages: int, delay: float = 5.0,
                  max_tournaments: int = 0, max_age_days: int | None = None,
                  scraped_cache: set[str] | None = None,
                  decklist_ids: set[str] | None = None,
                  sqlite_conn=None) -> list:
    tournaments = discover_tournaments(fmt, pages, delay, max_age_days)
    scraped_norm = {u.removesuffix("/").lower() for u in (scraped_cache or set())}
    skipped_norm = {u.removesuffix("/").lower()
                    for u in UrlsStateManager().skipped.get(SCRAPED_KEY, set())}
    # tournaments the DB already knows as done are skipped even if the JSON
    # discovery cache lost its done flag
    done_urls = load_done_tournament_urls(sqlite_conn, fmt, "mtgdecks.net") \
        if sqlite_conn is not None else set()
    db_statuses = load_tournament_statuses(sqlite_conn, fmt, "mtgdecks.net") \
        if sqlite_conn is not None else {}
    pending, changed = [], False
    for t in tournaments:
        if _decks_complete(t, scraped_norm, skipped_norm):
            if not t.get("done"):
                t["done"] = True  # every deck within the cap was scraped — skip
                changed = True
        elif t.get("done") and t.get("deck_urls"):
            t["done"] = False  # cap grew or decks went missing — re-open for another pass
            changed = True
        elif not t.get("done") and t["url"].removesuffix("/").lower() in done_urls:
            t["done"] = True  # DB says done — trust it over the JSON cache
            changed = True
        if not t.get("done"):
            pending.append(t)
    if changed:
        save_cached_tournaments(fmt, tournaments)
    if len(tournaments) != len(pending):
        _log.info(f"{len(tournaments) - len(pending)} tournament(s) already done (skipped); "
                  f"{len(pending)} remaining")
        if pending and db_statuses:
            open_n = sum(1 for t in pending
                         if db_statuses.get(t["url"].removesuffix("/").lower())
                         in (None, TOURNAMENT_STATUS_OPEN))
            progress_n = sum(1 for t in pending
                             if db_statuses.get(t["url"].removesuffix("/").lower())
                             == TOURNAMENT_STATUS_IN_PROGRESS)
            _log.info(f"  pending breakdown: {open_n} open, "
                      f"{progress_n} in progress, "
                      f"{len(pending) - open_n - progress_n} unknown")
    decks, seen_ids, tournaments_done = [], set(), 0
    for i, tournament in enumerate(pending, start=1):
        if UrlsStateManager().interrupted:
            break
        _log.info(
            f"Scraping tournament {i}/{len(pending)}: {tournament['event']['name']!r} "
            f"({tournament['event']['players']} players)")
        # cross-site cache: skip tournaments whose decks were fully scraped by
        # another site — unless our own row is marked done from an older run
        # with a smaller cap, in which case re-open it to scrape missing decks
        if sqlite_conn is not None:
            own_done = find_done_tournament(
                sqlite_conn, tournament["event"]["name"],
                date=tournament["event"].get("date"), fmt=fmt, source="mtgdecks.net")
            if own_done:
                unmark_tournament_done(sqlite_conn, own_done[0])
                _log.info(f"Re-scraping tournament for missing decks: "
                          f"{tournament['event']['name']!r}")
            elif (match := find_done_tournament(
                    sqlite_conn, tournament["event"]["name"],
                    date=tournament["event"].get("date"), fmt=fmt)):
                _log.info(f"Skipping tournament already scraped by {match[1]!r}: "
                          f"{tournament['event']['name']!r}")
                tournament["done"] = True
                save_cached_tournaments(fmt, tournaments)
                continue
        scraper = MtgDecksNetTournamentScraper(tournament["url"], {"event": tournament["event"]})
        tid = None
        if sqlite_conn is not None:
            tid = upsert_tournament(
                sqlite_conn, "mtgdecks.net", tournament["url"],
                tournament["event"]["name"], fmt, date=tournament["event"].get("date"),
                players=tournament["event"].get("players"),
                level=tournament["event"].get("level"), metadata=tournament["event"])
        added = 0
        for deck in scraper.scrape_decks() or []:
            if deck.decklist_id in seen_ids:
                continue
            canonical_id = canonical_decklist_id(deck)
            if sqlite_conn is not None:
                skip = should_skip_deck(
                    sqlite_conn, canonical_id, getattr(deck, "source", "") or "mtgdecks.net")
            else:
                skip = decklist_ids is not None and canonical_id in decklist_ids
            if skip:
                _log.info(f"Skipping deck already scraped by another source: {deck.name!r}")
                if scraped_cache is not None and deck.url:
                    scraped_cache.add(deck.url)  # remember the URL so it's skipped pre-fetch
                continue
            seen_ids.add(deck.decklist_id)
            deck.update_metadata(event={**tournament["event"], **deck.metadata.get("event", {})})
            decks.append(deck)
            added += 1
            if sqlite_conn is not None:
                db_data = deck_to_db_data(deck)
                upsert_deck(sqlite_conn, tid, deck, canonical_id, deck.decklist,
                            db_data["entries"], deck.metadata)
            _log.info(
                f"Got deck {len(decks)}: {deck.name!r} ({deck.format}) "
                f"rank={deck.metadata.get('rank')} ${deck.metadata.get('price_paper')}")
            if scraped_cache is not None and deck.url:
                scraped_cache.add(deck.url)
            if decklist_ids is not None:
                decklist_ids.add(canonical_id)
            if 0 < limit <= len(decks):
                return decks
        tournaments_done += 1
        # remember the tournament's total deck count and its (capped) deck URLs so
        # future runs can check completeness against the current cap without fetching
        tournament["deck_count"] = getattr(scraper, "_deck_count", 0) or \
            len(getattr(scraper, "_deck_urls", []))
        tournament["deck_urls"] = [
            u.removesuffix("/") for u in getattr(scraper, "_deck_urls", [])]
        # persist per-deck-link statuses and derive the tournament status
        interrupted = UrlsStateManager().interrupted
        deck_urls_norm = [u.removesuffix("/").lower()
                          for u in getattr(scraper, "_deck_urls", [])]
        scraped_now = {u.removesuffix("/").lower() for u in (scraped_cache or set())}
        failed_now = {u.removesuffix("/").lower()
                      for u in UrlsStateManager().failed.get(SCRAPED_KEY, set())}
        skipped_now = {u.removesuffix("/").lower()
                       for u in UrlsStateManager().skipped.get(SCRAPED_KEY, set())}
        if sqlite_conn is not None and tid is not None:
            sync_tournament_decks(sqlite_conn, tid, deck_urls_norm)
            settled_now = set(skipped_now)
            for url_norm in deck_urls_norm:
                if url_norm in skipped_now:
                    set_tournament_deck_status(
                        sqlite_conn, tid, url_norm, DECK_STATUS_SKIPPED)
                    settled_now.add(url_norm)
                elif url_norm in failed_now:
                    # failure counting is global per deck URL: after
                    # FAILURES_TO_SKIP failed runs the deck is declared permanent
                    status = record_deck_failure(
                        sqlite_conn, tid, url_norm, FAILURES_TO_SKIP)
                    if status == DECK_STATUS_PERMANENT_FAILED:
                        UrlsStateManager().add_skipped(url_norm)
                        settled_now.add(url_norm)
                        _log.warning(
                            f"Deck permanently failed after {FAILURES_TO_SKIP} failed "
                            f"runs: {url_norm!r}")
                elif url_norm in scraped_now:
                    set_tournament_deck_status(
                        sqlite_conn, tid, url_norm, DECK_STATUS_SCRAPED)
            set_tournament_total_decks(sqlite_conn, tid, tournament["deck_count"])
        else:
            settled_now = set(skipped_now)
        has_failed = any(u in failed_now and u not in settled_now for u in deck_urls_norm)
        all_scraped = bool(deck_urls_norm) and all(
            u in scraped_now or u in settled_now for u in deck_urls_norm)
        any_scraped = any(u in scraped_now for u in deck_urls_norm)
        completed = not interrupted and not has_failed and all_scraped
        tournament["done"] = completed
        if sqlite_conn is not None and tid is not None:
            if completed:
                set_tournament_status(sqlite_conn, tid, TOURNAMENT_STATUS_DONE)
            elif any_scraped or has_failed:
                set_tournament_status(sqlite_conn, tid, TOURNAMENT_STATUS_IN_PROGRESS)
            else:
                set_tournament_status(sqlite_conn, tid, TOURNAMENT_STATUS_OPEN)
        if tournament["done"]:
            _log.info(f"Tournament {i}/{len(pending)} complete (all decks cached)")
        if sqlite_conn is not None:
            sqlite_conn.commit()
        save_cached_tournaments(fmt, tournaments)
        if scraped_cache is not None and decklist_ids is not None:
            save_shared_cache(scraped_cache, decklist_ids)  # persist progress per tournament
        if interrupted:
            break
        if added and delay and not (0 < max_tournaments <= tournaments_done):
            time.sleep(delay)  # wait before switching to the next tournament
        if 0 < max_tournaments <= tournaments_done:
            break
    return decks


def to_db_record(deck, section, playset, price_map):
    card = playset[0]
    price = (price_map or {}).get(card.name) or \
        (price_map or {}).get(card.first_face_name) or {}
    return {
        "name": card.first_face_name,
        "set": card.set.upper(),
        "collector_number": card.collector_number,
        "quantity": len(playset),
        "section": section,
        "type_line": card.type_line,
        "colors": card.colors,
        "mana_cost": card.mana_cost,
        "price_paper": price.get("price_paper"),
        "price_mtgo": price.get("price_mtgo"),
        "rarity": price.get("rarity"),
    }


def deck_to_db_data(deck) -> dict:
    entries = []
    price_map = deck.metadata.get("price_map") or {}
    for playset in aggregate(*deck.maindeck).values():
        entries.append(to_db_record(deck, "main", playset, price_map))
    for playset in aggregate(*deck.sideboard).values():
        entries.append(to_db_record(deck, "sideboard", playset, price_map))
    if deck.commander:
        entries.append(to_db_record(deck, "commander", [deck.commander], price_map))
    if deck.partner_commander:
        entries.append(to_db_record(deck, "commander", [deck.partner_commander], price_map))
    if deck.companion:
        entries.append(to_db_record(deck, "companion", [deck.companion], price_map))
    counts = {}
    for entry in entries:
        counts[entry["section"]] = counts.get(entry["section"], 0) + entry["quantity"]
    total_paper = sum(e["price_paper"] * e["quantity"] for e in entries if e["price_paper"])
    total_mtgo = sum(e["price_mtgo"] * e["quantity"] for e in entries if e["price_mtgo"])
    # flag decks whose card amounts look off (e.g. far too many basics) and persist
    # the check on the deck's metadata so it survives into the deck DB
    card_rules = validate_card_rules(deck)
    deck.metadata["card_rules"] = card_rules
    return {
        "name": deck.name,
        "format": deck.format,
        "source": "mtgdecks.net",
        "url": deck.url,
        "event": deck.metadata.get("event"),
        "paper": True,
        "author": deck.metadata.get("author"),
        "commander": deck.commander.name if deck.commander else None,
        "partner_commander": deck.partner_commander.name if deck.partner_commander else None,
        "colors": list(deck.color.value),
        "color_identity": list(deck.color_identity.value),
        "rank": deck.metadata.get("rank"),
        "record": deck.metadata.get("record"),
        "win_pct": deck.metadata.get("win_pct"),
        "archetype": deck.metadata.get("archetype"),
        "spiciness": deck.metadata.get("spiciness"),
        "theme": deck.theme,
        "avg_cmc": round(deck.avg_cmc, 2),
        "total_price_usd": round(total_paper, 2),
        "total_price_mtgo": round(total_mtgo, 2),
        "avg_price_usd": round(total_paper / sum(counts.values()), 2) if counts else None,
        "counts": counts,
        "entries": entries,
        "card_rules": card_rules,
    }


_SEGMENT_TO_FMT = {path.lower(): fmt for fmt, path in FORMATS.items()}


def fmt_from_deck_url(url: str) -> str | None:
    """Best-effort format key from a deck URL path (e.g. ``/Modern/...`` -> ``modern``)."""
    path = urlparse(url).path.strip("/")
    segment = path.split("/")[0].lower() if path else ""
    return _SEGMENT_TO_FMT.get(segment) or (
        segment if segment in FORMATS else None)


def _entries_sig(entries: list[dict]) -> dict[tuple[str, str], int]:
    """Collapse deck entries into a {(name, section): quantity} signature for diffing."""
    sig: dict[tuple[str, str], int] = {}
    for e in entries or []:
        name = (e.get("name") or "").strip().lower()
        section = (e.get("section") or "main").lower()
        sig[(name, section)] = sig.get((name, section), 0) + int(e.get("quantity") or 0)
    return sig


def _decks_equal(a: list[dict], b: list[dict]) -> bool:
    return _entries_sig(a) == _entries_sig(b)


def _upsert_single_deck(conn, deck) -> None:
    """Write a single scraped ``deck`` into the given deck DB (create a tournament if needed)."""
    canonical_id = canonical_decklist_id(deck)
    db_data = deck_to_db_data(deck)
    existing = conn.execute(
        "SELECT 1 FROM decks WHERE canonical_id=? OR url=?",
        (canonical_id, getattr(deck, "url", None))).fetchone()
    tid = None
    if not existing:
        event = deck.metadata.get("event") or {}
        # a deck's DB row requires a tournament; synthesize one from its event metadata
        tname = event.get("name") or "Standalone scrape"
        tid = upsert_tournament(
            conn, getattr(deck, "source", None) or "mtgdecks.net",
            event.get("url") or getattr(deck, "url", ""), tname,
            fmt=deck.format, date=event.get("date"), players=event.get("players"),
            level=event.get("level"), metadata=event)
    upsert_deck(conn, tid, deck, canonical_id, deck.decklist,
                db_data["entries"], deck.metadata)
    conn.commit()


def repair_decks_from_file(urls_file: Path, db_conns: dict) -> tuple[int, int]:
    """Re-scrape the deck URLs listed in ``urls_file`` (one per line) and repair each row.

    For every URL the deck is scraped again from its source and, if the stored card
    list differs, the row is overwritten with the fresh content. Used to re-scrape a
    curated suspicious list (e.g. generated by ``--list-suspicious``) into the DB.

    Returns (checked, repaired).
    """
    urls = [line.strip() for line in urls_file.read_text(encoding="utf-8").splitlines()
            if line.strip()]
    checked, repaired = 0, 0
    for url in urls:
        fmt = fmt_from_deck_url(url) if url.startswith(URL_PREFIX) else None
        conn = db_conns.get(fmt) if fmt else None
        deck = MtgDecksNetDeckScraper(url).scrape()
        checked += 1
        if deck is None:
            _log.warning(f"re-scrape failed for {url}")
            continue
        stored = None
        if conn is not None:
            row = conn.execute(
                "SELECT entries FROM decks WHERE url=? OR canonical_id=?",
                (url, canonical_decklist_id(deck))).fetchone()
            stored = json.loads(row[0] or "[]") if row and row[0] else []
        fresh = deck_to_db_data(deck)["entries"]
        if stored is None or stored == [] or not _decks_equal(stored, fresh):
            if conn is not None:
                _log.info(f"repairing {url}: stored {len(stored or [])} card(s), "
                          f"scraped {len(fresh)}")
                _upsert_single_deck(conn, deck)
            else:
                _log.warning(f"no format DB for {url} — skipped")
            repaired += 1
    return checked, repaired


def scrape_single_decks(urls: list[str], db_conns: dict) -> int:
    """Scrape one or more specific MTGDecks deck URLs and write them to their format DBs.

    Returns the number of decks scraped. Used as a diagnostic/repair tool (and by
    `--force`, which re-scrapes decks already in the DBs).
    """
    done = 0
    for url in urls:
        fmt = fmt_from_deck_url(url) if url.startswith(URL_PREFIX) else None
        conn = db_conns.get(fmt) if fmt else None
        deck = MtgDecksNetDeckScraper(url).scrape()
        if not deck:
            _log.warning(f"Failed to scrape deck {url!r}")
            continue
        _log.info(f"Scraped deck {deck.name!r} ({deck.format}) "
                  f"main={len(deck.maindeck)} sb={len(deck.sideboard)}")
        print(f"\n{deck.name} ({deck.format})")
        print(f"  url: {deck.url}")
        print(f"  maindeck: {len(deck.maindeck)}  sideboard: {len(deck.sideboard)}")
        if deck.commander:
            print(f"  commander: {deck.commander.name}")

        def print_cards(header: str, section) -> None:
            print(f"  {header}")
            for playset in aggregate(*section).values():
                card = playset[0]
                print(f"    x{len(playset)} {card.name}  [{card.set.upper()} {card.collector_number}]")

        print_cards("Maindeck", deck.maindeck)
        print_cards("Sideboard", deck.sideboard)

        if conn:
            _log.info(f"Writing deck to {fmt} DB: {deck.url}")
            _upsert_single_deck(conn, deck)
        done += 1
    return done


def _load_mtgdecks_rows(conn) -> list[tuple[int, str, str]]:
    return conn.execute(
        "SELECT id, url, entries FROM decks "
        "WHERE source='mtgdecks.net' AND url LIKE '%mtgdecks.net%' "
        "ORDER BY id").fetchall()


def find_suspicious_decks(fmt: str, conn) -> list[tuple[int, str, dict]]:
    """Return (id, url, check) for every stored deck whose card amounts look off.

    The check is computed from the stored ``entries`` (name/section/quantity/
    type_line), so it works for decks scraped before ``card_rules`` metadata
    existed. A deck is suspicious if it exceeds the per-card copy limit (4x
    non-basic in Modern, 1x in Commander) or has too many basic lands (>30
    Modern, >40 Commander).
    """
    suspicious = []
    for row_id, url, entries_json in _load_mtgdecks_rows(conn):
        try:
            entries = json.loads(entries_json or "[]")
        except Exception:
            continue
        check = validate_card_entries(entries, fmt)
        if check["suspicious"]:
            suspicious.append((row_id, url, check))
    return suspicious


def write_suspicious_lists(fmt: str, conn, path: Path) -> int:
    """Write the suspicious deck URLs for ``fmt`` to ``path`` (one per line)."""
    suspicious = find_suspicious_decks(fmt, conn)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(url for _, url, _ in suspicious) + ("\n" if suspicious else ""),
                    encoding="utf-8")
    _log.info(f"[{fmt}] {len(suspicious)} suspicious deck(s) -> {path}")
    return len(suspicious)


def verify_and_repair_decks(fmt: str, conn, limit: int, only_suspicious: bool = False) -> tuple[int, int]:
    """Re-scrape every mtgdecks.net deck already stored for ``fmt`` and repair mismatches.

    For each stored deck whose source is mtgdecks.net, the source URL is scraped again
    and compared against the stored card list. A deck whose freshly-scraped card list
    differs (or whose stored list is empty) is overwritten with the fresh content. This
    fixes decks that were scraped from a pre-hydration/partial page and got wrong cards.

    With ``only_suspicious=True`` only decks that currently fail ``validate_card_entries``
    are re-checked (i.e. those with >N basic lands or >limit copies of a card).

    Returns (checked, repaired).
    """
    rows = _load_mtgdecks_rows(conn)
    if only_suspicious:
        rows = [
            (row_id, url, entries) for row_id, url, entries in rows
            if validate_card_entries(json.loads(entries or "[]"), fmt)["suspicious"]]
        _log.info(f"[{fmt}] {len(rows)} suspicious deck(s) flagged for re-scrape")
    if limit > 0:
        rows = rows[:limit]
    checked, repaired = 0, 0
    for row_id, url, stored_entries in rows:
        deck = MtgDecksNetDeckScraper(url).scrape()
        checked += 1
        if deck is None:
            _log.warning(f"[{fmt}] re-scrape failed for {url}")
            continue
        try:
            stored = json.loads(stored_entries or "[]")
        except Exception:
            stored = []
        fresh = deck_to_db_data(deck)["entries"]
        if not _decks_equal(stored, fresh):
            _log.info(f"[{fmt}] repairing {url}: stored {len(stored)} card(s), "
                      f"scraped {len(fresh)}")
            _upsert_single_deck(conn, deck)
            repaired += 1
        if checked % 50 == 0:
            _log.info(f"[{fmt}] verified {checked}/{len(rows)} deck(s), repaired {repaired}")
    return checked, repaired


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--formats", default="modern,commander",
        help="comma-separated formats to scrape (default: modern,commander)")
    parser.add_argument("--limit", type=int, default=10,
                        help="max decks per format; 0 = all decks (default: 10)")
    parser.add_argument(
        "--pages", type=int, default=0,
        help="max tournament listing pages per format; 0 = keep going until tournaments run "
             "out or --max-age-days is reached (default: 0)")
    parser.add_argument(
        "--max-age-days", type=int, default=None,
        help="only consider tournaments newer than this many days, e.g. 730 for the last "
             "2 years (default: no cutoff)")
    parser.add_argument(
        "--tournaments", type=int, default=0,
        help="scrape only the first N (newest) tournaments per format, all their decks; "
             "0 = keep going until --limit is reached (default: 0)")
    parser.add_argument(
        "--max-decks", type=int, default=0,
        help="max decks scraped per tournament; 0 = auto: tiered by tournament size "
             "(min 16, up to 1024 for 2048+ deck events); negative = no cap; "
             "positive N = fixed cap (default: 0)")
    parser.add_argument(
        "--deck", action="append", default=None, metavar="URL",
        help="scrape one specific MTGDecks deck page by URL and write it to its format DB "
             "(repeatable). --formats/--limit/--max-age-days are ignored. Use to repair a "
             "deck whose cards were scraped wrong (or to inspect what the scraper sees).")
    parser.add_argument(
        "--force", action="store_true",
        help="re-verify decks already stored in the DBs: re-scrape each mtgdecks.net deck's "
             "source URL and, if the card list differs (or is empty), overwrite it — repairs "
             "decks that were scraped from a partial/empty page. Default checks the decks with "
             "the lowest ids first; use --limit 0 to check every deck.")
    parser.add_argument(
        "--only-suspicious", action="store_true",
        help="with --force, only re-scrape decks that currently fail the card-count check "
             "(>30 basic lands Modern / >40 Commander, or >4 copies Modern / >1 Commander). "
             "Defaults to re-scraping all decks.")
    parser.add_argument(
        "--urls-file", metavar="PATH",
        help="with --force, re-scrape exactly the deck URLs listed in PATH (one per line, e.g. "
             "var/output/suspicious_modern.txt) instead of scanning the DB. Useful for re-scraping "
             "a curated suspicious list into the right format DB -- pick --formats to match.")
    parser.add_argument(
        "--list-suspicious", action="store_true",
        help="do not scrape; scan the stored decks and write the suspicious deck URLs to "
             "var/output/suspicious_<format>.txt (one per line) so they can be reviewed and "
             "re-scraped with --force --only-suspicious. Requires the deck DBs.")
    parser.add_argument(
        "--inspect-url", metavar="URL",
        help="look up a deck in the deck SQLite DB(s) by its source URL and print exactly what "
             "was stored (no live fetch): maindeck/sideboard cards, commander, and the "
             "card_check suspicious flag.")
    parser.add_argument(
        "--sqlite", default=None,
        help="SQLite deck DB path (tournaments + decks tables). Default: one DB per "
             "format under data/decks/<format>/decks.db of the centralized mtg-db "
             "data dir ($MTG_DATA_DIR, or the sibling mtg-db/data when unset); "
             "'none' disables")
    parser.add_argument(
        "--login", action="store_true",
        help="open Chrome once to log in manually (solves Cloudflare) and save the profile")
    parser.add_argument(
        "--check-auth", action="store_true",
        help="headless check whether the saved MTGDecks login/profile is still valid")
    parser.add_argument(
        "--copy-profile", action="store_true",
        help="copy your normal Chrome profile (with its mtgdecks.net login) into the scraper "
             "profile and exit — log in there first, then close Chrome")
    parser.add_argument(
        "--reset-profile", action="store_true",
        help="delete the saved browser profile (fresh browser identity) and exit — use when "
             "Cloudflare blocks the automated browser")
    parser.add_argument(
        "--delay", type=float, default=5.0,
        help="seconds to wait between deck fetches AND when switching to the next tournament "
             "(default: 5)")
    parser.add_argument(
        "--headless", action="store_true",
        help="run scraping without a browser window (Cloudflare often challenge-loops "
             "headless Chrome, so a visible window is the default)")
    parser.add_argument(
        "--log-file", default=str(LOG_FILE),
        help=f"log file for all messages, incl. every warning/error "
             f"(default: {LOG_FILE})")
    parser.add_argument(
        "--failed-file", default=str(FAILED_DECKS_FILE),
        help="JSON report of deck URLs that failed to scrape, written at the end "
             f"(default: {FAILED_DECKS_FILE})")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s: %(message)s")
    log_path = Path(args.log_file)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logging.getLogger().addHandler(logging.FileHandler(log_path, encoding="utf-8"))
    _log.info(f"Run log: {log_path}")

    if args.login:
        try:
            login()
        except KeyboardInterrupt:
            print("\ninterrupted")
            return 1
        return 0

    if args.check_auth:
        return 0 if mtgdecksnet.check_auth() else 1

    if args.copy_profile:
        mtgdecksnet.copy_chrome_profile()
        return 0

    if args.reset_profile:
        mtgdecksnet.reset_profile()
        return 0

    if args.headless:
        mtgdecksnet.HEADLESS = True

    # the per-deck fetch pace is governed by the scrapers' THROTTLING — drive it from --delay
    for cls in (mtgdecksnet.MtgDecksNetDeckScraper, mtgdecksnet.MtgDecksNetTournamentScraper,
                mtgdecksnet.MtgDecksNetArticleScraper):
        cls.THROTTLING = Throttling(args.delay, 0.15)

    if args.max_decks > 0:
        mtgdecksnet.MtgDecksNetTournamentScraper.MAX_DECKS = args.max_decks
    elif args.max_decks < 0:
        mtgdecksnet.MtgDecksNetTournamentScraper.MAX_DECKS = 10 ** 9  # effectively no cap

    if mtgdecksnet.chrome_profile_in_use():
        _log.error("Chrome is currently using the MTGDecks profile "
                   f"({mtgdecksnet.CHROME_PROFILE_DIR}) — close Chrome first")
        return 1

    # SQLite deck store(s): by default one DB per requested format in the
    # centralized mtg-db data dir ($MTG_DATA_DIR/decks/<format>/decks.db), so
    # scraping several formats in one run splits them across their folders.
    # An explicit --sqlite <path> keeps the legacy single shared DB; --sqlite none
    # disables the DB (resume still works via the shared JSON cache).
    requested_formats = [fmt.strip() for fmt in args.formats.split(",") if fmt.strip()]
    valid_formats = [fmt for fmt in requested_formats if fmt in FORMATS]
    for fmt in requested_formats:
        if fmt not in FORMATS:
            _log.error(f"Unsupported format: {fmt!r}. Use one of: {sorted(FORMATS)}")
    # a --deck URL may target a format not in --formats; make sure its DB is open too
    if args.deck:
        url_formats = {fmt for fmt in (fmt_from_deck_url(u) for u in args.deck) if fmt}
        for fmt in sorted(url_formats - set(valid_formats)):
            valid_formats.append(fmt)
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

    # resume support: the shared cache (with the MTGTop8 scraper) holds already-scraped
    # deck URLs (same-site skip) and decklist IDs (cross-site skip); the deck DBs
    # seed them too, so re-runs need no JSON cache at all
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
    if sqlite_conns:
        skipped_urls = set()
        for conn in sqlite_conns:
            skipped_urls |= load_skipped_deck_urls(conn)
        if skipped_urls:
            _log.info(f"Loaded {len(skipped_urls)} permanently skipped deck URL(s) "
                      f"from the deck DBs")
        manager.update_skipped({SCRAPED_KEY: skipped_urls})
    if scraped_cache or decklist_ids:
        _log.info(f"Resuming: {len(scraped_cache)} scraped deck URL(s), "
                  f"{len(decklist_ids)} decklist ID(s) (will be skipped)")
    if sqlite_conns:
        counts = {}
        for conn in sqlite_conns:
            for status, n in tournament_status_counts(conn).items():
                counts[status] = counts.get(status, 0) + n
        if counts:
            summary = ", ".join(f"{status}: {count}"
                                for status, count in sorted(counts.items()))
            _log.info(f"Tournament status in DBs: {summary}")

    if args.deck:
        _log.info(f"Scraping {len(args.deck)} specific deck URL(s)")
        n = scrape_single_decks(args.deck, db_conns)
        _log.info(f"Scraped {n} specific deck(s)")
        for conn in sqlite_conns:
            conn.commit()
            conn.close()
        return 0

    if args.inspect_url:
        stored = deck_by_url(args.inspect_url)
        if stored is None:
            _log.error(f"No deck found in the DB(s) for URL: {args.inspect_url}")
            return 1
        print(f"\n{stored['name']} ({stored['format']})")
        print(f"  url: {stored['url']}")
        print(f"  suspicious: {stored['suspicious']}  basic_lands: {stored['basic_lands']}")
        for issue in stored["issues"]:
            print(f"    - {issue}")
        print(f"  scraped_at: {stored['scraped_at']}")

        def print_pset(header: str, cards: list[dict]) -> None:
            if not cards:
                return
            print(f"  {header} ({sum(c['qty'] for c in cards)} cards)")
            for c in cards:
                print(f"    x{c['qty']} {c['name']}"
                      + (f"  [{c['set']} {c['collector_number']}]" if c["set"] else ""))

        print_pset("Commander", stored["commander"])
        print_pset("Maindeck", stored["maindeck"])
        print_pset("Sideboard", stored["sideboard"])
        print_pset("Companion", stored["companion"])
        for conn in sqlite_conns:
            conn.close()
        return 0

    if args.list_suspicious:
        _log.info("Scanning stored decks for suspicious card counts...")
        total = 0
        for fmt in valid_formats:
            conn = db_conns.get(fmt)
            if conn is None:
                _log.warning(f"No DB for format {fmt!r} — skipping")
                continue
            filled = conn.execute(
                "SELECT COUNT(*) FROM decks WHERE card_check IS NULL").fetchone()[0]
            if filled or True:
                # recompute card_check so newly added checks (e.g. deck-size) apply
                _log.info(f"[{fmt}] recomputing card_check for all decks...")
                backfill_card_checks(conn, fmt, force=True)
            total += write_suspicious_lists(
                fmt, conn, VAR_DIR / "output" / f"suspicious_{fmt}.txt")
        _log.info(f"Wrote {total} suspicious deck URL(s) to var/output/suspicious_<format>.txt")
        for conn in sqlite_conns:
            conn.close()
        return 0

    if args.force:
        _log.info("Force re-verify: re-scraping stored decks and repairing mismatches...")
        total_checked, total_repaired = 0, 0
        if args.urls_file:
            url_file = Path(args.urls_file)
            if not url_file.is_file():
                _log.error(f"URLs file not found: {url_file}")
                return 1
            total_checked, total_repaired = repair_decks_from_file(url_file, db_conns)
            _log.info(f"Force re-verify done: {total_checked} checked, {total_repaired} repaired")
            for conn in sqlite_conns:
                conn.commit()
                conn.close()
            return 0
        for fmt in valid_formats:
            conn = db_conns.get(fmt)
            if conn is None:
                _log.warning(f"No DB for format {fmt!r} — skipping force re-verify")
                continue
            _log.info(f"[{fmt}] recomputing card_check for all decks...")
            backfill_card_checks(conn, fmt, force=True)
            checked, repaired = verify_and_repair_decks(
                fmt, conn, args.limit, args.only_suspicious)
            total_checked += checked
            total_repaired += repaired
            _log.info(f"[{fmt}] force: verified {checked} deck(s), repaired {repaired}")
        _log.info(f"Force re-verify done: {total_checked} checked, {total_repaired} repaired")
        for conn in sqlite_conns:
            conn.commit()
            conn.close()
        return 0

    interrupted = False
    try:
        for fmt in valid_formats:
            decks = scrape_format(fmt, args.limit, args.pages, args.delay,
                                  args.tournaments, args.max_age_days, scraped_cache,
                                  decklist_ids, db_conns.get(fmt))
            _log.info(f"Scraped {len(decks)} {fmt} deck(s)")
            if manager.interrupted:
                interrupted = True
                break
    except KeyboardInterrupt:
        interrupted = True
        _log.warning("Interrupted by user — saving progress and closing the browser...")
        previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            save_shared_cache(scraped_cache, decklist_ids)
            mtgdecksnet.close_browser()
        finally:
            signal.signal(signal.SIGINT, previous)
    for conn in sqlite_conns:
        conn.commit()
        conn.close()
    write_failed_report(manager.failed.get(SCRAPED_KEY, set()), Path(args.failed_file),
                        manager.skipped.get(SCRAPED_KEY, set()))
    if args.sqlite is None:
        _log.info("Done — SQLite deck DBs: "
                  + ", ".join(f"{fmt}={dbpaths.deck_db_path(fmt)}" for fmt in db_conns))
    else:
        _log.info(f"Done — SQLite deck DB: {args.sqlite}")
    return 130 if interrupted else 0


if __name__ == "__main__":
    raise SystemExit(main())
