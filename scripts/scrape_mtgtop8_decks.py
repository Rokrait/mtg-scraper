"""
    scripts.scrape_mtgtop8_decks.py
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
    Scrape ALL decks from MTGTop8 for tournaments in the catalog whose source is NOT one
    of the dedicated source scrapers (topdeck.gg / Hareruya API / melee.gg).

    Works off the tournament catalog produced by ``scripts/scrape_mtgtop8_tournaments.py``
    (``$MTG_DATA_DIR/tournaments/mtgtop8/<format>/tournaments.db``). For every tournament
    whose ``metadata.source_url`` is empty or a non-delegated host, it pulls **every** deck
    the MTGTop8 event page lists (no top-16/32/64 cap) and stores them, tracking per-deck
    progress in ``tournament_decks`` and the tournament ``status``/``total_decks``.

    Tokens: sources topdeck.gg / api.deck.hareruyamtg.com / melee.gg are **skipped** here —
    those tournaments are scraped from the source directly in a later pass.

    Resume: per-deck status and committed rows mean an interrupted run (Ctrl+C, crash)
    continues where it left off, finishing the current deck before stopping.

    Usage (from the repo root) — one format per run (modern, then commander, then duel):
        PYTHONPATH=. .venv/bin/python scripts/scrape_mtgtop8_decks.py --formats modern --limit 0
        PYTHONPATH=. .venv/bin/python scripts/scrape_mtgtop8_decks.py --formats commander --limit 0
        PYTHONPATH=. .venv/bin/python scripts/scrape_mtgtop8_decks.py --formats duel --limit 0
    """
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
os.chdir(_ROOT)
sys.path.insert(0, str(_ROOT))

import argparse
import contextlib
import json
import logging
import signal
import time
from urllib.parse import urlparse

from mtg.deck import InvalidDeck, dbpaths
from mtg.deck.db import DECK_STATUS_SCRAPED, DECK_STATUS_SKIPPED, TERMINAL_DECK_STATUSES, \
    TOURNAMENT_STATUS_DONE, TOURNAMENT_STATUS_IN_PROGRESS, get_tournament_deck_statuses, \
    load_scraped_deck_urls, record_deck_failure, record_deck_warning, \
    set_tournament_deck_status, set_tournament_status, set_tournament_total_decks, \
    should_skip_deck, sync_tournament_decks, upsert_deck
from mtg.deck.deckdb_cache import canonical_decklist_id
from mtg.deck.scrapers.mtgtop8 import MtgTop8DeckScraper
from mtg.utils.scrape import fetch_soup
from scripts.scrape_mtgtop8 import DECK_URL_TEMPLATE, FORMAT_CODES, deck_to_db_data, \
    is_paper_deck
from scripts.scrape_mtgtop8_tournaments import AdaptiveDelay, RateLimitGiveUp

_log = logging.getLogger(__name__)

# tournament sources that have (or will have) their own dedicated scraper — skip here
DELEGATED_SOURCES = {"topdeck.gg", "api.deck.hareruyamtg.com", "melee.gg", "www.melee.gg", }


def source_host(source_url: str | None) -> str | None:
    if not source_url:
        return None
    try:
        return urlparse(source_url).netloc.lower()
    except Exception:
        return None


def _delegated(source_url: str | None) -> bool:
    return (source_host(source_url) or "") in DELEGATED_SOURCES


def collect_deck_urls(event_url: str) -> list[str]:
    """Return every deck URL the MTGTop8 event page lists (no cap), preserving order."""
    url = event_url + ("&" if "?" in event_url else "?") + "switch=text"
    soup = fetch_soup(url)
    seen, out = set(), []
    for a in soup.find_all("a", href=lambda h: h and "&d=" in h):
        text = (a.text or "").strip()
        if a.find("img") or text in ("Switch to Visual", "→"):
            continue
        # deck links are relative query strings of the /event page: "?e=..&d=..&f=.."
        href = a["href"]
        full = href if href.startswith("http") else f"{DECK_URL_TEMPLATE}/event{href}"
        if full not in seen:
            seen.add(full)
            out.append(full)
    return out


def scrape_throttled(deck_url: str, ctrl: AdaptiveDelay, delay: float, fmt: str):
    """Scrape one deck page with the shared adaptive backoff.

    Sleeps ``ctrl.delay(delay)`` before every attempt. A rate-limit (RequestException)
    escalates the whole run's delay (2s -> 4s -> 6s -> 8s -> 10s); if it still fails at
    the max, ``RateLimitGiveUp`` is raised so the whole run stops for the day. After
    enough consecutive successes the delay eases back down.

    Returns ``(deck, last_error)`` — ``last_error`` is the exception the scraper
    swallowed (e.g. ``InvalidDeck`` on a card-count warning, ``CardNotFound`` on a
    hard parse failure) so the caller can pick a retry lane.
    """
    for _ in range(3):
        time.sleep(ctrl.delay(delay))
        try:
            scraper = MtgTop8DeckScraper(deck_url)
            deck = scraper.scrape()
            ctrl.on_success()
            return deck, scraper._last_error
        except requests.exceptions.RequestException as e:
            _log.warning(f"[{fmt}] rate-limited ({deck_url}): {e}")
            if not ctrl.on_failure():
                raise RateLimitGiveUp(deck_url)
    raise RateLimitGiveUp(deck_url)


def process_tournament(conn, fmt: str, tournament: dict, ctrl: AdaptiveDelay,
                       delay: float) -> bool:
    """Scrape all decks of one catalog tournament. Returns True if it completed."""
    tid = tournament["id"]
    event_url = tournament["url"]
    urls = collect_deck_urls(event_url)
    if not urls:
        _log.warning(f"[{fmt}] no decks found on {event_url} — marking done")
        sync_tournament_decks(conn, tid, [])
        set_tournament_status(conn, tid, TOURNAMENT_STATUS_DONE)
        conn.commit()
        return True
    sync_tournament_decks(conn, tid, urls)
    if not tournament.get("total_decks"):
        set_tournament_total_decks(conn, tid, len(urls))

    statuses = get_tournament_deck_statuses(conn, tid)
    scraped_norm = load_scraped_deck_urls(conn)
    settled = TERMINAL_DECK_STATUSES | {DECK_STATUS_SCRAPED}
    interrupted = False
    for i, deck_url in enumerate(urls, start=1):
        norm = deck_url.removesuffix("/").lower()
        st = statuses.get(norm)
        if st in settled:
            continue
        if st is None and norm in scraped_norm:
            set_tournament_deck_status(conn, tid, norm, DECK_STATUS_SCRAPED, commit=True)
            continue
        _log.info(f"[{fmt}] deck {i}/{len(urls)} @ {tournament['name']!r}")
        deck, last_error = None, None
        try:
            deck, last_error = scrape_throttled(deck_url, ctrl, delay, fmt)
        except KeyboardInterrupt:
            # finish the current deck, then stop
            with contextlib.suppress(BaseException, RateLimitGiveUp):
                deck, last_error = scrape_throttled(deck_url, ctrl, delay, fmt)
            interrupted = True
        if deck:
            if not is_paper_deck(deck):
                set_tournament_deck_status(conn, tid, norm, DECK_STATUS_SKIPPED, commit=True)
                continue
            canonical = canonical_decklist_id(deck)
            fishy = bool(deck.metadata.get("unknown_cards")
                         or deck.metadata.get("card_count_warnings"))
            if not fishy and should_skip_deck(conn, canonical, deck.source or ""):
                set_tournament_deck_status(conn, tid, norm, DECK_STATUS_SCRAPED, commit=True)
                continue
            db_data = deck_to_db_data(deck)
            upsert_deck(conn, tid, deck, canonical, deck.decklist,
                        db_data["entries"], deck.metadata)
            if fishy:
                # The deck built but has warning-ish data (an over-limit copy count,
                # or an unresolvable "Unknown Card"). Keep it in the DB, mark it
                # suspicious, and let it be retried once; still fishy -> permanent.
                status = record_deck_warning(conn, tid, norm)
                _log.warning(f"[{fmt}] suspicious deck stored on {norm!r} ({status})")
            else:
                set_tournament_deck_status(conn, tid, norm, DECK_STATUS_SCRAPED, commit=True)
                _log.info(f"[{fmt}] stored {deck.name!r}")
            conn.commit()
        elif isinstance(last_error, InvalidDeck):
            # structural InvalidDeck (partner-without-commander, redundant commander,
            # non-companion) — a copy-count overshoot no longer lands here, it builds
            status = record_deck_warning(conn, tid, norm)
            _log.warning(f"[{fmt}] deck warning on {norm!r} ({status}), kept for a retry")
            conn.commit()
        else:
            status = record_deck_failure(conn, tid, norm)
            if status in TERMINAL_DECK_STATUSES:
                _log.warning(f"[{fmt}] deck permanent on {norm!r} ({status})")
            conn.commit()
        if interrupted:
            _log.warning("[{fmt}] interrupted — finishing current deck, then stopping".format(fmt=fmt))
            set_tournament_status(conn, tid, TOURNAMENT_STATUS_IN_PROGRESS)
            conn.commit()
            return False

    # finalize: any non-settled leftover means still in progress
    final = get_tournament_deck_statuses(conn, tid)
    all_done = all(s in settled for s in final.values()) \
        and len(final) >= len(urls)
    set_tournament_status(conn, tid, TOURNAMENT_STATUS_DONE if all_done
                          else TOURNAMENT_STATUS_IN_PROGRESS)
    conn.commit()
    return all_done


def scrape_decks(fmt: str, conn, limit: int, delay: float) -> int:
    """Scrape decks for all non-delegated tournaments of ``fmt`` in the catalog."""
    host = dbpaths.tournament_db_path("mtgtop8", fmt)
    if host is None or not host.exists():
        raise FileNotFoundError(f"tournament catalog not found for {fmt!r}: {host}")
    ctrl = AdaptiveDelay()
    rows = conn.execute(
        "SELECT id, url, name, metadata, total_decks, status FROM tournaments "
        "WHERE source='mtgtop8.com' ORDER BY date DESC").fetchall()
    done_count = processed = 0
    try:
        for rid, url, name, meta_json, total_decks, status in rows:
            meta = {}
            with contextlib.suppress(Exception):
                meta = json.loads(meta_json or "{}")
            source_url = (meta or {}).get("source_url")
            if _delegated(source_url):
                continue  # handled by its own source scraper later
            if status == TOURNAMENT_STATUS_DONE and total_decks:
                continue  # already fully scraped
            if 0 < limit <= processed:
                break
            processed += 1
            completed = process_tournament(conn, fmt,
                                           {"id": rid, "url": url, "name": name,
                                            "total_decks": total_decks}, ctrl, delay)
            if completed:
                done_count += 1
    except RateLimitGiveUp as e:
        _log.error(f"[{fmt}] rate-limited out (max backoff reached) on {e} — "
                   f"stopping; retry another day")
    _log.info(f"[{fmt}] processed {processed} tournament(s), completed {done_count}")
    return processed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--formats", default="modern,commander",
        help="comma-separated formats (modern, commander/cEDH, duel) — run one at a time")
    parser.add_argument("--limit", type=int, default=0,
                        help="max tournaments to process per format; 0 = all (default: 0)")
    parser.add_argument("--delay", type=float, default=1.0,
                        help="seconds between deck fetches (default: 1)")
    parser.add_argument(
        "--sqlite", default=None,
        help="override catalog DB path (default: the mtgtop8 catalog, e.g. "
             "data/tournaments/mtgtop8/<format>/tournaments.db)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s: %(message)s")

    requested = [f.strip() for f in args.formats.split(",") if f.strip()]
    valid = [f for f in requested if f in FORMAT_CODES]
    for f in requested:
        if f not in FORMAT_CODES:
            _log.error(f"Unsupported format: {f!r}. Use: {sorted(FORMAT_CODES)}")

    conns = {}
    if args.sqlite:
        from mtg.deck.db import init_db
        conns = {f: init_db(args.sqlite) for f in valid}
    else:
        for f in valid:
            path = dbpaths.tournament_db_path("mtgtop8", f)
            if path is None or not path.exists():
                _log.error(f"No tournament catalog for {f!r}: {path} — run "
                           "scrape_mtgtop8_tournaments.py first")
                return 1
            from mtg.deck.db import init_db
            conns[f] = init_db(path)
            _log.info(f"Using catalog: {path}")

    for f in valid:
        scrape_decks(f, conns[f], args.limit, args.delay)
    for conn in conns.values():
        conn.commit()
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
