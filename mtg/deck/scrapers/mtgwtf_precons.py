"""Scrape preconstructed decklists from https://mtg.wtf/deck.

mtg.wtf publishes a complete archive of paper preconstructed products
(Commander, Theme/Intro/Duel decks, Challenger decks, Starter Kits, Jumpstart,
Event decks, …). The index at ``/deck`` lists every deck; each deck page groups
its cards under ``<h6>Section (N)</h6>`` headings followed by
``<div class="card_entry">`` rows.

Run it via ``scripts/scrape_mtgwtf_precons.py``.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

_log = logging.getLogger(__name__)

BASE_URL = "https://mtg.wtf"
INDEX_URL = f"{BASE_URL}/deck"
DEFAULT_OUTPUT = Path("var/output/mtgwtf_preconstructed_decks.json")
USER_AGENT = "mtg-scraper/0.1 (+https://mtg.wtf/deck preconstructed archive)"

_SECTION_HEADER_RE = re.compile(r"^(.*?)\s*\((\d+)\)$")
_SET_HEADER_RE = re.compile(r"^(.+?)\s*\(([A-Z0-9]{2,6})\)$")
_LI_META_RE = re.compile(r"\(([^,]+),\s*(\d+)\s*cards?\)", re.IGNORECASE)

# mtg.wtf section -> our section name. Everything else is the main deck.
_SECTION_MAP = {
    "commander": "commander",
    "commanders": "commander",
    "companion": "companion",
    "sideboard": "side",
    "side board": "side",
    "side": "side",
}

# Sections that are not part of the product (generated tokens).
_SKIP_SECTIONS = {"token", "tokens"}

# Product types that are actual preconstructed decks (matched case-insensitively).
# The archive also contains "bundle" products (Box Sets, Jumpstart, Deck
# Builder's Toolkits, Secret Lair, MTGO Redemptions, …); by default everything is
# kept so we get the full overview, and ``--deck-types-only`` restricts to these.
DECK_TYPES = frozenset(
    {
        "commander deck",
        "theme deck",
        "intro pack",
        "planeswalker deck",
        "duel deck",
        "event deck",
        "challenger deck",
        "pioneer challenger deck",
        "starter deck",
        "starter kit",
        "arena starter deck",
        "arena starter kit",
        "game night deck",
        "clash pack",
        "guild kit",
        "brawl deck",
        "historic brawl precon deck",
        "archenemy deck",
        "planechase deck",
        "spellslinger starter kit",
        "premium deck",
        "welcome deck",
        "enhanced deck",
        "advanced deck",
        "modern event deck",
        "challenge deck",
    }
)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept": "text/html,*/*"})
    return session


def fetch(session: requests.Session, url: str, *, timeout: float, attempts: int = 3) -> str:
    """GET a URL with retries and exponential backoff."""
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            response = session.get(url, timeout=timeout)
            response.raise_for_status()
            return response.text
        except requests.RequestException as exc:  # pragma: no cover - network
            last = exc
            if attempt + 1 < attempts:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"failed to fetch {url}: {last}")


def section_name(text: str) -> str:
    return _SECTION_MAP.get(text.strip().lower(), "main")


def parse_index(html: str) -> list[dict]:
    """Parse the ``/deck`` index into deck stubs (no card lists)."""
    soup = BeautifulSoup(html, "lxml")
    decks: list[dict] = []
    for div in soup.find_all("div"):
        header = _SET_HEADER_RE.match(div.get_text(strip=True))
        if not header:
            continue
        list_el = div.find_next_sibling("ul")
        if not list_el:
            continue
        set_name, set_code = header.group(1).strip(), header.group(2)
        for li in list_el.find_all("li", recursive=False):
            anchor = li.find("a", href=True)
            if not anchor:
                continue
            tail = anchor.next_sibling
            tail = tail.strip() if isinstance(tail, str) else ""
            meta = _LI_META_RE.search(tail)
            href = anchor["href"]
            decks.append(
                {
                    "url": BASE_URL + href,
                    "set_code": set_code,
                    "set_name": set_name,
                    "slug": href.rstrip("/").rsplit("/", 1)[-1],
                    "name": anchor.get_text(strip=True),
                    "type": meta.group(1) if meta else None,
                    "card_count": int(meta.group(2)) if meta else None,
                    "scraped": False,
                    "scraped_at": None,
                    "cards": [],
                }
            )
    return decks


def _card_entry(entry) -> tuple[int, str] | None:
    anchor = entry.find("a", href=True)
    name = None
    if anchor is not None:
        for child in anchor.contents:
            if isinstance(child, str) and child.strip():
                name = child.strip()
                break
        name = name or anchor.get_text(strip=True)
    if not name:
        return None
    qty = 1
    for child in entry.contents:
        if isinstance(child, str) and child.strip():
            match = re.match(r"(\d+)", child.strip())
            if match:
                qty = int(match.group(1))
            break
    return qty, name


def parse_deck(html: str) -> list[dict]:
    """Parse a deck page into ``[{name, qty, section}]`` in document order."""
    soup = BeautifulSoup(html, "lxml")
    cards: list[dict] = []
    for heading in soup.find_all("h6"):
        header = _SECTION_HEADER_RE.match(heading.get_text(strip=True))
        if not header:
            continue
        raw_section = header.group(1).strip()
        if raw_section.lower() in _SKIP_SECTIONS:
            continue
        section = section_name(raw_section)
        for sibling in heading.next_siblings:
            if getattr(sibling, "name", None) == "h6":
                break
            if getattr(sibling, "name", None) != "div":
                continue
            if sibling.find("h6"):
                # Next section's group; do not absorb its cards.
                break
            entries = (
                [sibling]
                if "card_entry" in (sibling.get("class") or [])
                else sibling.select("div.card_entry")
            )
            for entry in entries:
                parsed = _card_entry(entry)
                if parsed:
                    qty, name = parsed
                    cards.append({"name": name, "qty": qty, "section": section})
    return cards


def write_checkpoint(path: Path, data: dict) -> None:
    """Atomically write the checkpoint so an interruption cannot corrupt it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = now()
    data["complete"] = bool(data["decks"]) and all(d.get("scraped") for d in data["decks"])
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def load_checkpoint(path: Path, *, fresh: bool) -> dict:
    if fresh or not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _log.warning("could not read checkpoint %s; starting fresh: %s", path, exc)
        return {}


def matches_filters(deck: dict, sets: set[str], types: set[str], deck_types_only: bool = False) -> bool:
    if sets and (deck.get("set_code") or "").upper() not in sets:
        return False
    if types:
        if (deck.get("type") or "").lower() not in types:
            return False
    elif deck_types_only:
        if (deck.get("type") or "").lower() not in DECK_TYPES:
            return False
    return True


def scrape(
    output: Path,
    *,
    delay: float = 1.0,
    timeout: float = 30.0,
    limit: int | None = None,
    sets: set[str] | None = None,
    types: set[str] | None = None,
    deck_types_only: bool = False,
    fresh: bool = False,
    index_only: bool = False,
    session: requests.Session | None = None,
) -> dict:
    """Fetch the index and (unless ``index_only``) every matching deck page.

    By default every archive entry is kept (decks *and* bundles such as Box Sets,
    Jumpstart, Toolkits, …). Pass ``deck_types_only=True`` (CLI
    ``--deck-types-only``) to restrict to :data:`DECK_TYPES`.
    """
    sets = sets or set()
    types = types or set()
    session = session or make_session()
    checkpoint = load_checkpoint(output, fresh=fresh)
    existing = {
        deck["url"]: deck
        for deck in checkpoint.get("decks", [])
        if isinstance(deck, dict) and deck.get("url")
    }

    _log.info("fetching index %s", INDEX_URL)
    stubs = parse_index(fetch(session, INDEX_URL, timeout=timeout))

    decks: list[dict] = []
    for stub in stubs:
        if not matches_filters(stub, sets, types, deck_types_only):
            continue
        old = None if fresh else existing.get(stub["url"])
        if old is not None and old.get("scraped") is True and old.get("cards"):
            stub.update({k: old[k] for k in ("scraped", "scraped_at", "cards") if k in old})
        decks.append(stub)

    data = {
        "schema_version": 1,
        "source": INDEX_URL,
        "created_at": checkpoint.get("created_at") or now(),
        "decks": decks,
    }
    write_checkpoint(output, data)
    _log.info("index: %d decks matched (%d total)", len(decks), len(stubs))

    if index_only:
        return data

    pending = [deck for deck in decks if not deck.get("scraped")]
    if limit is not None:
        pending = pending[:limit]
    _log.info("scraping %d deck page(s)", len(pending))

    for index, deck in enumerate(pending, start=1):
        try:
            html = fetch(session, deck["url"], timeout=timeout)
            deck["cards"] = parse_deck(html)
            deck["scraped"] = True
            deck["scraped_at"] = now()
            _log.info("[%d/%d] %s (%d cards)", index, len(pending), deck.get("name"), len(deck["cards"]))
        except Exception as exc:  # noqa: BLE001 - keep going, leave unscraped
            _log.warning("[%d/%d] failed %s: %s", index, len(pending), deck.get("url"), exc)
        write_checkpoint(output, data)
        if delay:
            time.sleep(delay)

    return data
