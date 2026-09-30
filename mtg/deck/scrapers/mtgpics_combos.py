"""Scrape the Magic combo database from https://www.mtgpics.com/combos.

mtgpics.com keeps a hand-curated database of "general purpose" combos. The
``/combos/results`` search lists 20 combos per page; each row shows the cards a
combo needs (real cards, generic placeholders such as "Land" or "Powerful
Enchantment", and per-card quantities), the mana colours the combo uses, the
formats it is legal in, how many mtgtop8 decks run it and the combo
classification (Win / Lock / Infinite / Threat / Synergy / Clone / Obsolete /
Does not work).

Run it via ``scripts/scrape_mtgpics_combos.py``. The scrape is a resumable JSON
checkpoint rewritten after every page, so re-running continues on the next
unscraped page. ``--fresh`` starts over.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

_log = logging.getLogger(__name__)

BASE_URL = "https://www.mtgpics.com"
RESULTS_URL = f"{BASE_URL}/combos/results"
SHOWCOMBO_URL = f"{BASE_URL}/combos/showcombo"

# The requested search: every classification (Win, Lock, Infinite, Threat,
# Synergy, Clone), at most a Mythic-Rare card, ordered by classification.
DEFAULT_QUERY = (
    "infinite_search=1"
    "&class[kill]=1"
    "&class[lock]=1"
    "&class[infinite]=1"
    "&class[threat]=1"
    "&class[synergy]=1"
    "&class[clone]=1"
    "&rare_sel=M"
    "&ordre=class"
)

DEFAULT_OUTPUT = Path("var/output/mtgpics_combos.json")

USER_AGENT = "mtg-scraper/0.1 (+https://www.mtgpics.com/combos combo database)"

TOTAL_PAGES_RE = re.compile(r"/\s*(\d+)")
ROW_RE = re.compile(r"^r_main\d+$")
SHOWCOMBO_RE = re.compile(r"showcombo\?ref=(\d+)")
MANA_RE = re.compile(r"manas_cc/([WUBRGC])\.png")
QTY_RE = re.compile(r"\s*\(\s*x?\s*(\d+)\s*\)\s*$")
SPLIT_RE = re.compile(r"\s*\+\s*")
ANCHOR_NAME_RE = re.compile(r"^c_t_")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def page_url(page: int, query: str = DEFAULT_QUERY) -> str:
    return f"{RESULTS_URL}?{query}&page_nb={page}&ordre=class"


def make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept": "text/html,*/*"})
    return session


def fetch(session: requests.Session, url: str, *, timeout: float, attempts: int = 3) -> bytes:
    """GET a URL with retries and exponential backoff; returns the raw body."""
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            response = session.get(url, timeout=timeout)
            response.raise_for_status()
            return response.content
        except requests.RequestException as exc:  # pragma: no cover - network
            last = exc
            if attempt + 1 < attempts:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"failed to fetch {url}: {last}")


def _parse_cards(cell) -> list[dict]:
    """Parse a combo's cards cell into ``[{name, qty, generic}, ...]``.

    Real cards are anchors (``<a id=c_t_...>``); generic placeholders ("Land",
    "Card", "Powerful Enchantment") are bare text and flagged ``generic``. A
    trailing ``(x4)`` sets the quantity (default 1).
    """
    anchor_names = {
        anchor.get_text(strip=True)
        for anchor in cell.find_all("a")
        if ANCHOR_NAME_RE.match(anchor.get("id") or "")
    }
    cards: list[dict] = []
    for segment in SPLIT_RE.split(cell.get_text(" ", strip=True)):
        segment = segment.strip()
        if not segment:
            continue
        qty = 1
        match = QTY_RE.search(segment)
        if match:
            qty = int(match.group(1))
            segment = QTY_RE.sub("", segment).strip()
        if not segment:
            continue
        cards.append({"name": segment, "qty": qty, "generic": segment not in anchor_names})
    return cards


def parse_results_page(html: bytes | str) -> dict:
    """Parse one ``/combos/results`` page into combos + pagination info."""
    soup = BeautifulSoup(html, "lxml")

    total_pages = current_page = None
    page_input = soup.find("input", attrs={"name": "page_nb"})
    if page_input is not None:
        value = (page_input.get("value") or "").strip()
        if value.isdigit():
            current_page = int(value)
        container = page_input.find_parent("td") or page_input.parent
        if container is not None:
            match = TOTAL_PAGES_RE.search(container.get_text(" ", strip=True))
            if match:
                total_pages = int(match.group(1))

    combos: list[dict] = []
    for row in soup.find_all("tr", id=ROW_RE):
        cells = row.find_all("td", recursive=False)
        if len(cells) < 6:
            continue

        ref_match = SHOWCOMBO_RE.search(str(cells[0]))
        if not ref_match:
            continue
        ref = ref_match.group(1)

        cards = _parse_cards(cells[1])
        if not cards:
            continue

        mana = []
        for image in cells[2].find_all("img"):
            mana_match = MANA_RE.search(image.get("src") or "")
            if mana_match:
                mana.append(mana_match.group(1))

        formats = [text for text in cells[3].stripped_strings]

        top8_text = cells[4].get_text(strip=True)
        top8_decks = int(top8_text) if top8_text.isdigit() else None

        classification = cells[5].get_text(" ", strip=True)

        combos.append(
            {
                "ref": ref,
                "url": f"{SHOWCOMBO_URL}?ref={ref}",
                "name": " + ".join(card["name"] for card in cards),
                "cards": cards,
                "mana": mana,
                "mana_type": ",".join(mana),
                "classification": classification,
                "formats": formats,
                "top8_decks": top8_decks,
            }
        )

    return {
        "combos": combos,
        "current_page": current_page,
        "total_pages": total_pages,
    }


def write_checkpoint(path: Path, data: dict) -> None:
    """Atomically write the checkpoint so an interruption cannot corrupt it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = now()
    data["count"] = len(data["combos"])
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


def scrape(
    output: Path = DEFAULT_OUTPUT,
    *,
    query: str = DEFAULT_QUERY,
    delay: float = 1.0,
    timeout: float = 30.0,
    max_pages: int | None = None,
    fresh: bool = False,
    session: requests.Session | None = None,
) -> dict:
    """Scrape every result page, resuming from ``output`` unless ``fresh``.

    ``max_pages`` limits how many pages this run fetches (None = until the last
    page). Returns the checkpoint dict.
    """
    session = session or make_session()
    checkpoint = load_checkpoint(output, fresh=fresh)
    seen: set[str] = set()
    combos: list[dict] = []
    for combo in checkpoint.get("combos", []):
        ref = combo.get("ref")
        if ref and ref not in seen:
            seen.add(ref)
            combos.append(combo)

    page = 1 if fresh else int(checkpoint.get("next_page") or 1)
    total_pages = None if fresh else checkpoint.get("total_pages")
    fetched = 0

    while True:
        url = page_url(page, query)
        _log.info("fetching page %s%s", page, f"/{total_pages}" if total_pages else "")
        html = fetch(session, url, timeout=timeout)
        parsed = parse_results_page(html)
        if parsed["total_pages"]:
            total_pages = parsed["total_pages"]

        for combo in parsed["combos"]:
            if combo["ref"] not in seen:
                seen.add(combo["ref"])
                combos.append(combo)

        data = {
            "schema_version": 1,
            "source": RESULTS_URL,
            "query": query,
            "created_at": checkpoint.get("created_at") or now(),
            "total_pages": total_pages,
            "last_page_scraped": page,
            "next_page": page + 1,
            "combos": combos,
        }
        fetched += 1
        done = bool(total_pages) and page >= total_pages
        data["complete"] = done
        write_checkpoint(output, data)
        _log.info(
            "page %s: +%d combos (%d total)",
            page, len(parsed["combos"]), len(combos),
        )

        if done:
            break
        if max_pages is not None and fetched >= max_pages:
            break
        page += 1
        if delay:
            time.sleep(delay)

    return data
