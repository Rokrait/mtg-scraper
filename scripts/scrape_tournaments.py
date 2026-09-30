"""Scrape tournament decks and export them as JSONL for ingest.

Lives in the mtg-scraper repo; run it from anywhere (it puts this repo on
``sys.path`` so the ``mtg.*`` imports resolve). JSONL output goes to the shared
mtg-db data tree (``../mtg-db/data/mtg-builder/decks``).

Requirements: ``pip install -r requirements.txt``, a ``secrets.json``, and
Scryfall bulk data via ``python scripts/update.py``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

MTG_ROOT = Path(__file__).resolve().parents[1].parent
MTG_SCRAPER = MTG_ROOT / "mtg-scraper"
sys.path.insert(0, str(MTG_SCRAPER))

from mtg.deck.scrapers import (  # noqa: E402
    ContainerScraper,
    DeckScraper,
    DeckTagsContainerScraper,
    DeckUrlsContainerScraper,
    DecksJsonContainerScraper,
    HybridContainerScraper,
)
from mtg.deck.scrapers.goldfish import GoldfishDeckScraper, HEADERS  # noqa: E402
from mtg.scryfall import aggregate  # noqa: E402
from mtg.utils import extract_int  # noqa: E402
from mtg.utils.scrape import ScrapingError, fetch_soup  # noqa: E402

# Deck imports now live in the shared mtg-db data tree, not mtg-builder/data.
OUT_DIR = MTG_ROOT / "mtg-db" / "data" / "mtg-builder" / "decks"

CONTAINER_TYPES = (
    DeckScraper,
    DeckUrlsContainerScraper,
    DeckTagsContainerScraper,
    DecksJsonContainerScraper,
    HybridContainerScraper,
)


def dispatch(url: str):
    for cls in CONTAINER_TYPES:
        if scraper := cls.from_url(url):
            return scraper
    return None


def _playsets(cards) -> list[dict]:
    out = []
    for playset in aggregate(*cards).values():
        card = playset[0]
        out.append(
            {
                "name": card.name,
                "first_face_name": card.first_face_name,
                "set": card.set,
                "number": card.collector_number,
                "qty": len(playset),
            }
        )
    return out


def deck_to_dict(deck) -> dict:
    return {
        "metadata": dict(deck.metadata),
        "commander": _playsets([deck.commander]) if deck.commander else [],
        "partner_commander": _playsets([deck.partner_commander]) if deck.partner_commander else [],
        "companion": _playsets([deck.companion]) if deck.companion else [],
        "main": _playsets(deck.maindeck),
        "side": _playsets(deck.sideboard),
    }


def scrape_urls(urls: list[str], out_path: Path) -> int:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    with open(out_path, "w", encoding="utf-8") as f:
        for url in urls:
            scraper = dispatch(url)
            if scraper is None:
                print(f"[skip] no scraper for {url}")
                continue
            try:
                decks = scraper.scrape_decks() if isinstance(scraper, ContainerScraper) \
                    else [d for d in [scraper.scrape()] if d]
            except Exception as exc:  # noqa: BLE001
                print(f"[error] {url}: {exc}")
                continue
            for deck in decks:
                f.write(json.dumps(deck_to_dict(deck), default=str, ensure_ascii=False) + "\n")
                total += 1
            print(f"[ok] {len(decks)} deck(s) from {url}")
    print(f"Wrote {total} deck(s) to {out_path}")
    return total


def scrape_modern_meta(out_path: Path) -> int:
    url = "https://www.mtggoldfish.com/metagame/modern/full"
    soup = fetch_soup(url, HEADERS)
    if soup is None:
        raise ScrapingError(f"No soup for {url}")
    tiles = soup.find_all("div", class_="archetype-tile")
    decks = []
    for i, tile in enumerate(tiles, start=1):
        link = tile.find("a").attrs["href"]
        deck = GoldfishDeckScraper(
            f"https://www.mtggoldfish.com{link}", {"format": "modern"}
        ).scrape(throttled=True)
        if deck is None:
            continue
        count_tag = tile.find("span", class_="archetype-tile-statistic-value-extra-data")
        count = extract_int(count_tag.text.strip()) if count_tag else 0
        deck.update_metadata(meta={"place": i, "count": count})
        decks.append(deck)
    total = sum(d.metadata["meta"]["count"] for d in decks)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        for deck in decks:
            data = deck_to_dict(deck)
            share = deck.metadata["meta"]["count"] * 100 / total if total else 0.0
            data["metadata"]["meta"]["share"] = share
            f.write(json.dumps(data, default=str, ensure_ascii=False) + "\n")
    print(f"Wrote {len(decks)} modern meta deck(s) to {out_path}")
    return len(decks)


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description="Scrape tournament decks into JSONL.")
    p.add_argument("--format", choices=["modern", "commander"], default="modern")
    p.add_argument("--meta", action="store_true", help="Scrape the modern metagame page")
    p.add_argument("urls", nargs="*", help="Tournament/event URLs to scrape")
    args = p.parse_args()

    ts = __import__("datetime").datetime.now().strftime("%Y%m%d_%H%M%S")
    if args.meta:
        scrape_modern_meta(OUT_DIR / f"modern_meta_{ts}.jsonl")
    if args.urls:
        scrape_urls(args.urls, OUT_DIR / f"{args.format}_tournaments_{ts}.jsonl")
