"""TEMP probe: scrape the first 2 paper Modern MTGTop8 events into a temp SQLite DB.
Run: .venv/bin/python scripts/probe_mtgtop8.py   (delete this file when done)
"""
import json
import sys
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "scripts"))

import scrape_mtgtop8 as s  # noqa: E402  (os.chdir(_ROOT) at import)

from mtg.deck.db import init_db, upsert_tournament, upsert_deck  # noqa: E402
from mtg.deck.deckdb_cache import canonical_decklist_id  # noqa: E402
from mtg.deck.scrapers.mtgtop8 import MtgTop8EventScraper  # noqa: E402
from mtg.utils.scrape import fetch_soup  # noqa: E402

DB_PATH = Path("/tmp/mtgtop8_probe.db")
MAX_EVENTS = 2


def discover(max_events: int = MAX_EVENTS) -> list[dict]:
    events, seen, page = [], set(), 0
    while len(events) < max_events and page < 60:
        page += 1
        url = f"{s.DECK_URL_TEMPLATE}/search?format=MO"
        if page > 1:
            url += f"&current_page={page}"
        print(f"SEARCH PAGE {page}: {url}")
        soup = fetch_soup(url)
        if not soup:
            print("  (no soup)")
            break
        page_events = 0
        for tr in soup.find_all("tr"):
            a = tr.find("a", href=s.EVENT_LINK_RE)
            if not a:
                continue
            name = a.text.strip()
            if not name or s.is_online_event(name) or s.is_meta_container(name):
                continue
            event_url = f"{s.DECK_URL_TEMPLATE}/{a['href']}"
            if event_url in seen:
                continue  # the search page repeats the event row once per deck
            seen.add(event_url)
            date = None
            tds = tr.find_all("td")
            if tds:
                try:
                    date = datetime.strptime(tds[-1].get_text(strip=True), "%d/%m/%y").date()
                except ValueError:
                    pass
            events.append({"url": event_url, "name": name, "date": date})
            page_events += 1
        print(f"  -> {page_events} new paper event(s) on this page; "
              f"{len(events)}/{max_events} collected")
        if page_events == 0:
            # no new events: either the results repeated (end of list) or this page
            # was all online/meta — keep going a bit, but stop if pages repeat
            if page >= 3:
                break
    return events[:max_events]


def main() -> int:
    for p in (DB_PATH, Path(str(DB_PATH) + "-wal"), Path(str(DB_PATH) + "-shm")):
        p.unlink(missing_ok=True)
    conn = init_db(DB_PATH)

    stored = 0
    for ev in discover():
        if stored >= MAX_EVENTS:
            break
        print(f"\nEVENT CANDIDATE: {ev['name']!r} ({ev['date']}) {ev['url']}")
        try:
            decks = MtgTop8EventScraper(ev["url"]).scrape_decks()
        except Exception as e:
            print(f"!!! Event scrape failed: {e!r}")
            continue
        paper = [d for d in decks if s.is_paper_deck(d)]
        if not paper:
            print("!!! Skipping event (no paper decks)")
            continue

        event_meta = paper[0].metadata.get("event") or {}
        print(f"\n===== TOURNAMENT {stored + 1}/{MAX_EVENTS} =====")
        print(json.dumps({"row": {"name": ev["name"], "date": str(ev["date"]),
                                   "url": ev["url"]},
                          "event_metadata": event_meta},
                         indent=2, ensure_ascii=False, default=str))

        tid = upsert_tournament(conn, "mtgtop8.com", ev["url"], ev["name"], "modern",
                                date=event_meta.get("date") or ev["date"],
                                players=event_meta.get("players"), level=None,
                                metadata=event_meta)
        for d in paper:
            canonical = canonical_decklist_id(d)
            data = s.deck_to_db_data(d)
            print("\n  --------------------------------------------------")
            print(json.dumps({
                "name": d.name, "author": d.metadata.get("author"),
                "format": d.format, "url": d.url, "canonical_id": canonical,
                "colors": list(d.color.value),
                "color_identity": list(d.color_identity.value),
                "archetype": d.archetype.value if d.archetype else None,
                "avg_cmc": round(d.avg_cmc, 2),
                "total_price_usd": round(d.total_price, 2),
                "metadata": d.metadata, "counts": data["counts"],
            }, indent=2, ensure_ascii=False, default=str))
            print("  --- decklist ---")
            for e in data["entries"]:
                print(f"    {e['quantity']:>2} {e['name']} [{e['section']}] "
                      f"({e['set']} #{e['collector_number']})")
            upsert_deck(conn, tid, d, canonical, d.decklist, data["entries"], d.metadata)
        conn.commit()
        stored += 1

    print(f"\n===== TEMP SQLITE DB: {DB_PATH} =====")
    for row in conn.execute("SELECT source, name, date, players, metadata FROM tournaments"):
        print("tournament:", row)
    for row in conn.execute("SELECT source, name, author, canonical_id, "
                            "json_array_length(entries) FROM decks"):
        print("deck:", row)
    conn.close()
    print("Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
