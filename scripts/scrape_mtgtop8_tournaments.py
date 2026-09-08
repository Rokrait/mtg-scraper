"""
    scripts.scrape_mtgtop8_tournaments.py
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
    Scrape MTGTop8 for *paper* tournaments only — the tournament inventory, not the
    individual decks. For every paper Modern / Commander (cEDH) event it records the
    event (name, date, players, source URL, format) into the deck DB's ``tournaments``
    table, so we later know exactly which tournaments exist and where each one's real
    decklists live (the original source, e.g. melee.gg).

    The actual deck lists are **not** fetched here; that is done per tournament from the
    recorded source URL in a later pass (the hybrid approach: MTGTop8 gives the event
    inventory + its source, the source then fills in the decks).

    Online/virtual events (MTGO, Arena, "online" host) are skipped — only tabletop
    paper/paper-sim tournaments are kept.

    Usage (from the repo root):
        # one format per run (run modern first, then commander):
        PYTHONPATH=. .venv/bin/python scripts/scrape_mtgtop8_tournaments.py \
            --formats modern --max-age-days 730 --limit 0
        PYTHONPATH=. .venv/bin/python scripts/scrape_mtgtop8_tournaments.py \
            --formats commander --max-age-days 730 --limit 0

    Outputs:
        $MTG_DATA_DIR/tournaments/mtgtop8/<format>/tournaments.db
            - one tournament-catalog DB per source+format (modern, cEDH, Duel Commander),
            kept separate from the live deck DBs. Discovery is DB-backed: re-runs resume by
            skipping tournaments already in the table, and each tournament records
            ``total_decks`` (the deck count MTGTop8 lists) + a ``status`` that the deck
            pass later advances from 'open' -> 'in_progress' -> 'done'.
        Pass --sqlite <path> to use one shared DB instead, or --sqlite none to skip.
"""
import os
import re
import sys
from datetime import date as date_cls, timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
os.chdir(_ROOT)  # mtg package resolves var/ and secrets.json relative to the repo root
sys.path.insert(0, str(_ROOT))

import contextlib
import json
import logging
import time

import argparse
import requests

from mtg.deck import dbpaths
from mtg.deck.db import init_db, upsert_tournament
from mtg.utils.scrape import fetch_soup

# reuse MTGTop8's paper event discovery primitives (event-link regex + online-name filter)
from scripts.scrape_mtgtop8 import DECK_URL_TEMPLATE, EVENT_LINK_RE, \
    is_meta_container, is_online_event

# MTGTop8 has two Commander channels: "EDH" = Duel Commander (casual), "cEDH" =
# competitive EDH. We inventory both; "commander" is an alias for cEDH.
FORMAT_CODES = {"modern": "MO", "commander": "cEDH", "cEDH": "cEDH", "duel": "EDH"}
FORMAT_LABELS = {"commander": "cEDH", "cEDH": "cEDH", "duel": "Duel Commander"}

_log = logging.getLogger(__name__)

EVENT_META_RE = re.compile(r"(\d+)\s*players\s*-\s*(\d{1,2}/\d{1,2}/\d{2})")


def _is_paper_event(soup) -> bool:
    """True when the event page's platform icon marks it as paper/tabletop.

    The event header (`div.meta_arch`) shows the hosting platform icon:
    ``paper.png`` (title "Paper") for tabletop, ``mtgo.png`` / ``mtga.png`` for
    virtual events. MTGTop8's nav also contains mtgo/arena wording, so we look only
    at the event's own meta_arch platform icon.
    """
    meta = soup.find("div", class_="meta_arch")
    if meta is None:
        return True
    for img in meta.find_all("img", src=lambda s: s and "/online/" in s.lower()):
        src = (img.get("src") or "").lower()
        title = (img.get("title") or "").lower()
        if "paper" in src or title == "paper":
            return True
        if "mtgo" in src or "mtga" in src or title in ("mtgo", "arena"):
            return False
    return True


def parse_event_page(event_url: str, ctrl: AdaptiveDelay, fetch_delay: float) -> dict | None:
    """Extract name/date/players/source/level from one MTGTop8 event page (or None if non-paper)."""
    soup = fetch_throttled(event_url, "event page", fetch_delay, ctrl)
    if not _is_paper_event(soup):
        return None

    text = soup.get_text(" ", strip=True)
    name = None
    if title := soup.find("div", class_="event_title"):
        name = title.get_text(" ", strip=True).removesuffix(" Event").strip()

    date = None
    players = None
    if match := EVENT_META_RE.search(text):
        players = int(match.group(1))
        with contextlib.suppress(ValueError):
            date = date_cls.strptime(match.group(2), "%d/%m/%y")

    source_url = None
    # the event page shows "Source: <a target=_blank href=...>host</a>"
    for div in soup.find_all("div"):
        text = div.get_text(" ", strip=True)
        if not text.lower().startswith("source:"):
            continue
        link = div.find("a", href=True)
        if link and str(link["href"]).startswith("http"):
            source_url = link["href"]
            break

    level = None
    name_lower = (name or "").lower()
    if any(w in name_lower for w in ("championship", "world", "con", "invitational")):
        level = 4
    elif "rcq" in name_lower or "regional" in name_lower:
        level = 3
    elif any(w in name_lower for w in ("weekly", "monday", "sunday", "saturday", "local")):
        level = 1

    deck_count = len({a["href"] for a in soup.find_all(
        "a", href=lambda h: h and "&d=" in h)})

    return {
        "url": event_url,
        "name": name if name else event_url,
        "date": date,
        "players": players,
        "source_url": source_url,
        "level": level,
        "deck_count": deck_count,
    }


def _log_month_banner(month_text: str) -> None:
    """Print a highlighted month marker so a long discovery sweep is readable."""
    _log.info("#" * 33)
    _log.info(f"##### {month_text} " + "#" * (33 - len(f"##### {month_text} ")))
    _log.info("#" * 33)


class RateLimitGiveUp(Exception):
    """Raised when the global backoff reaches its maximum — stop and retry another day."""


class AdaptiveDelay:
    """A global, self-escalating delay shared by every request in a run.

    Normally requests wait the configured base delay (--page-delay / --fetch-delay).
    As soon as one request is rate-limited (connection reset / timeout), the delay
    escalates for ALL subsequent requests: 2s -> 4s -> 6s -> 8s -> 10s. If requests
    still fail at 10s, ``on_failure`` returns False and the run is aborted for the day.
    After enough consecutive successes the delay eases back down to the base level.
    """
    LEVELS = [2, 4, 6, 8, 10]

    def __init__(self) -> None:
        self._slow = False
        self._level = 0
        self._ok = 0

    def delay(self, base: float) -> float:
        return self.LEVELS[self._level] if self._slow else base

    def on_failure(self) -> bool:
        """Advance the escalation; return False when the max backoff is reached."""
        if not self._slow:
            self._slow = True
            self._level = 0
        elif self._level < len(self.LEVELS) - 1:
            self._level += 1
        else:
            self._ok = 0
            return False  # already at 10s — give up for the day
        self._ok = 0
        return True

    def on_success(self) -> None:
        if self._slow:
            self._ok += 1
            if self._ok >= 20:
                self._slow = False
                self._level = 0
                self._ok = 0


def fetch_throttled(url: str, what: str, base: float, ctrl: AdaptiveDelay,
                    max_attempts: int = 4):
    """Fetch ``url`` with the shared adaptive delay; escalate on rate-limit, abort if maxed."""
    for _ in range(max_attempts):
        time.sleep(ctrl.delay(base))  # pause before every attempt (base, then escalating)
        try:
            soup = fetch_soup(url)
            ctrl.on_success()
            return soup
        except requests.exceptions.RequestException as e:
            _log.warning(f"[{what}] failed ({url}): {e.__class__.__name__} — backing off")
            if not ctrl.on_failure():
                raise RateLimitGiveUp(url)
    raise RateLimitGiveUp(url)


def scrape_tournaments(fmt: str, limit: int, pages: int, page_delay: float,
                       fetch_delay: float, max_age_days: int | None, sqlite_conn,
                       start_page: int = 1) -> int:
    """Discover paper MTGTop8 events for ``fmt`` into the tournament DB, resuming from the DB.

    Discovery walks the search pages; each NEW MTGTop8 event (not already in the
    ``tournaments`` table) has its event page fetched to record name/date/players/level/
    source URL, and is upserted with ``total_decks`` = the deck count MTGTop8 lists and
    ``status`` left 'open' (the deck-scraping pass advances it to in_progress/done).

    Two modes:
      * incremental (``start_page == 1``, the default): walk pages from the front and
        STOP as soon as we hit a tournament already in the DB — so a weekly run only
        adds the new tournaments and never re-walks old ones.
      * backfill/resume (``start_page > 1``): begin at that search page and sweep to the
        cutoff, skipping known tournaments but keep going (used for the initial DB fill,
        e.g. ``--start-page 210``).

    Rows already in the DB are never re-fetched. Events are walked newest-first, so a
    banner marks each month boundary as it sweeps back.

    Returns the number of tournaments stored this run.
    """
    fmt_code = FORMAT_CODES[fmt]
    cutoff = (date_cls.today() - timedelta(days=max_age_days)) if max_age_days else None
    # events already in the DB before this run (used for the incremental stop) and a
    # working set that also grows with events added this run (for intra-page dedup)
    db_known = {u for u in sqlite_conn.execute(
        "SELECT url FROM tournaments WHERE source='mtgtop8.com' AND url IS NOT NULL")}
    known = set(db_known)
    _log.info(f"[{fmt}] {len(db_known)} tournament(s) already in the DB (resume)")

    page = start_page - 1
    pages_checked = 0
    added = 0
    last_banner: tuple[int, int] | None = None
    ctrl = AdaptiveDelay()
    try:
        while True:
            page += 1
            if pages and page > pages:
                break
            search_url = f"{DECK_URL_TEMPLATE}/search?format={fmt_code}"
            if page > 1:
                search_url += f"&current_page={page}"
            try:
                soup = fetch_throttled(search_url, "search page", page_delay, ctrl)
            except RateLimitGiveUp:
                _log.error(f"[{fmt}] rate-limited out (max backoff reached) — "
                           f"stopping; retry another day")
                break
            rows = [tr for tr in soup.find_all("tr") if tr.find("a", href=EVENT_LINK_RE)]
            if not rows:
                _log.info(f"[{fmt}] no event rows on a search page — reached the end.")
                break
            pages_checked += 1
            too_old = False
            for tr in rows:
                event_a = tr.find("a", href=EVENT_LINK_RE)
                name = event_a.text.strip() if event_a else ""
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
                if event_url in known:
                    # only stop when we hit an event that was ALREADY in the DB before this
                    # run — events we just added on this page repeat because MTGTop8 lists
                    # many decks per event, and must not terminate the sweep
                    if start_page == 1 and event_url in db_known:
                        _log.info(f"[{fmt}] reached a tournament already in the DB "
                                  f"({event_a['href']}) — incremental update done")
                        return added
                    continue  # already added this run / pre-existing; skip
                known.add(event_url)
                try:
                    parsed = parse_event_page(event_url, ctrl, fetch_delay)
                except RateLimitGiveUp:
                    _log.error(f"[{fmt}] rate-limited out (max backoff reached) — "
                               f"stopping; retry another day")
                    return added
                except requests.exceptions.RequestException as e:
                    _log.warning(f"[{fmt}] event page failed ({event_url}): {e} — "
                                 f"skipping this run (retried next run)")
                    continue
                if parsed is None:
                    continue  # online/virtual event — skip
                tid = upsert_tournament(
                    sqlite_conn, "mtgtop8.com", parsed["url"], parsed["name"], fmt,
                    date=parsed["date"], players=parsed["players"], level=parsed["level"],
                    metadata={"source_url": parsed["source_url"], "format": fmt})
                if parsed.get("deck_count"):
                    sqlite_conn.execute(
                        "UPDATE tournaments SET total_decks=? WHERE id=?",
                        (parsed["deck_count"], tid))
                sqlite_conn.commit()
                added += 1
                if parsed["date"] is not None:
                    ym = (parsed["date"].year, parsed["date"].month)
                    if last_banner is None or ym < last_banner:  # strict older month
                        last_banner = ym
                        _log_month_banner(f"{ym[1]:02d}/{ym[0]}")
                _log.info(f"[{fmt}] +tournament [{added}] {parsed['name']!r} "
                          f"players={parsed['players']} decks={parsed.get('deck_count')} "
                          f"date={parsed['date']} source={parsed['source_url']}")
                if 0 < limit <= added:
                    _log.info(f"[{fmt}] reached limit of {limit} tournaments")
                    return added
            if too_old:
                _log.info(f"[{fmt}] reached the age cutoff ({max_age_days} days)")
                break
    except KeyboardInterrupt:
        _log.warning(f"[{fmt}] interrupted — {added} new tournament(s) already saved")
    except RateLimitGiveUp as e:
        _log.error(f"[{fmt}] rate-limited out (max backoff reached) on {e} — "
                   f"stopping; retry another day")
    _log.info(f"[{fmt}] discovery done: checked {pages_checked} search page(s), added {added}")
    return added


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--formats", default="modern,commander",
        help="comma-separated formats to scrape tournaments for (default: modern,commander)")
    parser.add_argument("--limit", type=int, default=10,
                        help="max tournaments per format; 0 = all (default: 10)")
    parser.add_argument(
        "--max-age-days", type=int, default=None,
        help="only consider tournaments newer than this many days, e.g. 730 for the last "
             "2 years (default: no cutoff)")
    parser.add_argument(
        "--pages", type=int, default=0,
        help="max search pages per format; 0 = keep going until events run out or "
             "--max-age-days is reached (default: 0)")
    parser.add_argument(
        "--start-page", type=int, default=1,
        help="search page to begin at (default 1). Leave 1 for weekly incremental runs "
             "(stops at the first already-known tournament); set e.g. 210 to backfill the "
             "DB starting from that page without stopping on known tournaments.")
    parser.add_argument(
        "--page-delay", type=float, default=1.0,
        help="seconds to wait between discovery/search pages (default: 1)")
    parser.add_argument(
        "--fetch-delay", type=float, default=1.0,
        help="seconds to wait between event-page fetches (default: 1)")
    parser.add_argument(
        "--sqlite", default=None,
        help="tournament DB path (default: a per-source+format catalog "
             "data/tournaments/mtgtop8/<format>/tournaments.db)")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s: %(message)s")

    requested = [f.strip() for f in args.formats.split(",") if f.strip()]
    valid = [f for f in requested if f in FORMAT_CODES]
    for f in requested:
        if f not in FORMAT_CODES:
            _log.error(f"Unsupported format: {f!r}. Use one of: {sorted(FORMAT_CODES)}")

    db_conns: dict = {}
    if args.sqlite is None or str(args.sqlite).lower() != "none":
        if args.sqlite:
            # one explicit shared DB for every format (legacy behaviour)
            try:
                db_conns = dbpaths.open_deck_dbs(valid, args.sqlite)
            except RuntimeError as exc:
                _log.error(exc)
                return 1
        else:
            # default: a tournament-catalog DB per source+format, kept apart from the
            # live deck DBs, e.g. $MTG_DATA_DIR/tournaments/mtgtop8/<format>/tournaments.db
            for f in valid:
                path = dbpaths.tournament_db_path("mtgtop8", f)
                if path is None:
                    _log.error("No data root found; set MTG_DATA_DIR or pass --sqlite")
                    return 1
                path.parent.mkdir(parents=True, exist_ok=True)
                _log.info(f"Tournament DB ({f}): {path}")
                db_conns[f] = init_db(path)
    for f in valid:
        conn = db_conns.get(f)
        if conn is None:
            _log.warning(f"No DB for format {f!r} — skipping")
            continue
        n = scrape_tournaments(f, args.limit, args.pages, args.page_delay,
                               args.fetch_delay, args.max_age_days, conn, args.start_page)
        _log.info(f"Stored {n} {f} tournament(s)")
    for conn in db_conns.values():
        conn.commit()
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
