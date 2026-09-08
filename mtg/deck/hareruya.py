"""
    mtg.deck.hareruya
    ~~~~~~~~~~~~~~~~~
    Minimal client for the Hareruya deck API (api.deck.hareruyamtg.com).

    mtgdecks.net pulls many tournament decks from this API, but for some Commander
    events it renders the *wrong* card list for a given deck slot. That API is the
    authoritative source, so these helpers fetch a deck straight from it.

    Zones: ``board_id`` 1 = main deck, 2 = sideboard, 3 = commander.
    """
import json
import urllib.parse
import urllib.request
from time import sleep

API_BASE = "https://api.deck.hareruyamtg.com/api"
_USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"

# board_id -> section label
BOARD_SECTIONS = {1: "maindeck", 2: "sideboard", 3: "commander"}


def _get(path: str, params: dict | None = None) -> dict:
    url = f"{API_BASE}/{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def fetch_deck(deck_id: int) -> dict:
    """Fetch a Hareruya deck by id and return its cards split into sections.

    Returns ``{"name", "format", "archetype", "player", "event", "date",
    "maindeck", "sideboard", "commander"}`` where each section is a list of
    ``{"qty", "name"}`` playsets (``name`` is the English card name).
    """
    data = _get(f"deck/{deck_id}")
    cards = data.get("cards") or []

    sections: dict[str, list[dict]] = {"maindeck": [], "sideboard": [], "commander": []}
    for c in cards:
        section = BOARD_SECTIONS.get(c.get("board_id"), "maindeck")
        qty = int(c.get("count") or 1)
        name = (c.get("name_en") or c.get("name_jp") or "").strip()
        if not name:
            continue
        # merge duplicate card lines into one playset
        target = next((e for e in sections[section] if e["name"] == name), None)
        if target:
            target["qty"] += qty
        else:
            sections[section].append({"qty": qty, "name": name})

    return {
        "name": data.get("deck_name") or data.get("archetype_name_en"),
        "format": data.get("format_name_en"),
        "archetype": data.get("archetype_name_en"),
        "player": data.get("player_name"),
        "event": data.get("event_name_en"),
        "date": data.get("event_date"),
        "id": deck_id,
        **sections,
    }


def search_decks(format_id: int = 7, event_date_from: str = "2026/08/13",
                 pages: int = 8) -> list[dict]:
    """Return Hareruya decks (metadata only) from the list endpoint, paging through.

    ``format_id`` 7 = Commander. Each entry carries ``id`` (fetch-able via
    ``fetch_deck``), ``player_name``, ``archetype_name_en`` and ``event_name_en``.
    """
    decks: list[dict] = []
    for page in range(1, pages + 1):
        data = _get("decks", {
            "format[0]": format_id, "event_deck_flag": "true", "user_deck_flag": "false",
            "event_date_from": event_date_from, "page": page,
        })
        decks.extend(data.get("decks") or [])
        if page > int(data.get("total_count", "1")) // 20:
            break
        sleep(0.2)
    return decks
