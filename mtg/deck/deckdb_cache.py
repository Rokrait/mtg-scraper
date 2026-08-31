"""
    mtg.deck.deckdb_cache
    ~~~~~~~~~~~~~~~~~~~~~
    Shared resume cache for the MTGDecks.net / MTGTop8 scraping scripts.

    Both scrapers cover the same tournaments, so they share one cache of already
    scraped decks:
        - ``urls``: deck page URLs (used for same-site skip via UrlsStateManager),
        - ``decklist_ids``: site-independent, canonical deck IDs (used for
          cross-site skip — a deck scraped via mtgdecks.net won't be re-exported
          when MTGTop8 sees it).

    The canonical ID is derived from (quantity, card name) playsets so it does not
    depend on set/collector information or section formatting differences between
    the two sites.

    Cache file: ``var/cache/scraped_decks_shared.json``
"""
import contextlib
import json
import logging
import re
from pathlib import Path

from mtg import VAR_DIR
from mtg.utils import getid

_log = logging.getLogger(__name__)

CACHE_DIR = VAR_DIR / "cache"
SHARED_CACHE_PATH = CACHE_DIR / "scraped_decks_shared.json"

SECTION_ALIASES = {
    "deck": "main", "main": "main", "mainboard": "main", "maindeck": "main",
    "sideboard": "sideboard", "sb": "sideboard",
    "commander": "commander", "commanders": "commander",
    "companion": "companion", "about": "", "maybeboard": "maybeboard",
}

_SET_SUFFIX_RE = re.compile(r"\s*\([A-Z0-9]{2,5}\)\s*[\w★*+]*\s*$")


def load_shared_cache() -> tuple[set[str], set[str]]:
    """Return (scraped deck URLs, scraped canonical decklist IDs) from the shared cache."""
    urls, ids = set(), set()
    if SHARED_CACHE_PATH.is_file():
        with contextlib.suppress(Exception):
            data = json.loads(SHARED_CACHE_PATH.read_text(encoding="utf-8"))
            urls = set(data.get("urls") or [])
            ids = set(data.get("decklist_ids") or [])
    return urls, ids


def save_shared_cache(urls: set[str], ids: set[str]) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    SHARED_CACHE_PATH.write_text(
        json.dumps({"urls": sorted(urls), "decklist_ids": sorted(ids)}, indent=1),
        encoding="utf-8")


def seed_urls_from_deck_jsons(urls: set[str], site_filter: str = "") -> int:
    """Add deck URLs found in previously exported deck JSONs to ``urls``.

    Returns the number of URLs added. With ``site_filter`` (e.g. "mtgtop8.com")
    only URLs of that site are considered.
    """
    added = 0
    with contextlib.suppress(Exception):
        for deck_file in (VAR_DIR / "output" / "decks").rglob("*.json"):
            with contextlib.suppress(Exception):
                data = json.loads(deck_file.read_text(encoding="utf-8"))
                url = (data.get("metadata") or {}).get("url")
                if not url or (site_filter and site_filter not in url):
                    continue
                if url not in urls:
                    urls.add(url)
                    added += 1
    return added


def _canonical_entries_text(text: str) -> list[str]:
    """Parse a rendered decklist into sorted canonical (section, quantity, name) entries."""
    section = "main"
    entries = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        low = line.lower()
        if low in SECTION_ALIASES and SECTION_ALIASES[low]:
            section = SECTION_ALIASES[low]
            continue
        quantity, _, rest = line.partition(" ")
        if not quantity.isdigit():
            continue
        rest = _SET_SUFFIX_RE.sub("", rest).strip()  # strip " (SET) 123" suffixes
        if rest:
            entries.append(f"{section}:{int(quantity)} {rest}")
    return sorted(entries)


def canonical_id_from_entries(entries: list[str]) -> str:
    return getid("\n".join(entries))


def canonical_id_from_text(text: str) -> str:
    """Canonical deck ID computed from a rendered decklist text (e.g. an exported JSON)."""
    return canonical_id_from_entries(_canonical_entries_text(text))


def canonical_decklist_id(deck) -> str:
    """Site-independent canonical deck ID for a scraped Deck object."""
    from mtg.scryfall import aggregate

    entries = []
    for playset in aggregate(*deck.maindeck).values():
        entries.append(f"main:{len(playset)} {playset[0].first_face_name}")
    for playset in aggregate(*deck.sideboard).values():
        entries.append(f"sideboard:{len(playset)} {playset[0].first_face_name}")
    for section, card in (("commander", deck.commander),
                          ("commander", deck.partner_commander),
                          ("companion", deck.companion)):
        if card:
            entries.append(f"{section}:1 {card.first_face_name}")
    return canonical_id_from_entries(sorted(entries))


def seed_ids_from_deck_jsons(ids: set[str]) -> int:
    """Add canonical decklist IDs computed from previously exported deck JSONs.

    Returns the number of IDs added.
    """
    added = 0
    with contextlib.suppress(Exception):
        for deck_file in (VAR_DIR / "output" / "decks").rglob("*.json"):
            with contextlib.suppress(Exception):
                data = json.loads(deck_file.read_text(encoding="utf-8"))
                text = data.get("decklist")
                if not text:
                    continue
                deck_id = canonical_id_from_text(text)
                if deck_id not in ids:
                    ids.add(deck_id)
                    added += 1
    return added
