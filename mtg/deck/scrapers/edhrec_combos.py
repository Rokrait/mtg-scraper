"""Scrape the Commander combo database from https://edhrec.com/combos.

EDHREC serves every combo page as static JSON on ``json.edhrec.com``:

* page 1: ``https://json.edhrec.com/pages/combos/<slug>.json`` — the combos
  live in ``container.json_dict.cardlists``;
* page 2+: ``https://json.edhrec.com/pages/combos/<slug>-<n>.json`` (the
  ``more`` field of the previous page gives that path) — a flat object with
  ``cardlists``, ``total_pages`` and ``more``.

Each ``cardlist`` entry is one combo: ``combo.comboId`` is the Commander
Spellbook variant id, ``combo.colors`` / the page slug give the colour
identity, ``combo.count`` the number of EDHREC decks, ``combo.rank`` and
``combo.results`` its popularity and results, and ``cardviews`` the cards in
order. Every combo belongs to exactly one colour identity, so the 32 pages do
not overlap. There are 100 combos per page.

The scrape is a resumable JSON checkpoint (``var/output/edhrec_combos.json``),
rewritten after every page. Each colour also gets a completeness summary
against the counts EDHREC shows (see :data:`EXPECTED_COUNTS`); a colour below
98 % of its expected count is flagged. Run it via
``scripts/scrape_edhrec_combos.py``.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

import requests

from .edhrec_data import USER_AGENT, fetch_json

_log = logging.getLogger(__name__)

SITE_URL = "https://edhrec.com"
JSON_URL = "https://json.edhrec.com/pages"
DEFAULT_OUTPUT = Path("var/output/edhrec_combos.json")
SPELLBOOK_URL = "https://commanderspellbook.com/combo"

# (slug, colour-identity letters in WUBRG order, combos EDHREC showed 2026-12-07)
_COLOURS: tuple[tuple[str, str, int], ...] = (
    ("colorless", "", 825),
    ("mono-white", "W", 2551),
    ("mono-blue", "U", 4196),
    ("mono-black", "B", 3443),
    ("mono-red", "R", 1954),
    ("mono-green", "G", 3580),
    ("azorius", "WU", 2751),
    ("dimir", "UB", 2419),
    ("rakdos", "BR", 2704),
    ("gruul", "RG", 2530),
    ("selesnya", "WG", 3424),
    ("orzhov", "WB", 4552),
    ("izzet", "UR", 3002),
    ("golgari", "BG", 3467),
    ("boros", "WR", 2076),
    ("simic", "UG", 4311),
    ("esper", "WUB", 1816),
    ("grixis", "UBR", 1303),
    ("jund", "BRG", 2098),
    ("naya", "WRG", 2342),
    ("bant", "WUG", 2189),
    ("abzan", "WBG", 2141),
    ("jeskai", "WUR", 1461),
    ("sultai", "UBG", 1811),
    ("mardu", "WBR", 1535),
    ("temur", "URG", 1965),
    ("yore-tiller", "WUBR", 344),
    ("glint-eye", "UBRG", 496),
    ("dune-brood", "WBRG", 635),
    ("ink-treader", "WURG", 876),
    ("witch-maw", "WUBG", 520),
    ("five-color", "WUBRG", 2929),
)

COLOURS: dict[str, dict[str, Any]] = {
    slug: {"letters": letters, "expected": expected}
    for slug, letters, expected in _COLOURS
}
COLOR_SLUGS: tuple[str, ...] = tuple(slug for slug, _letters, _expected in _COLOURS)
EXPECTED_COUNTS: dict[str, int] = {
    slug: expected for slug, _letters, expected in _COLOURS
}

_WUBRG = "WUBRG"


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def combo_page_path(slug: str, page: int) -> str:
    """JSON path of a colour page (``page`` is 0-based): ``combos/<slug>-<n>``."""
    if page == 0:
        return f"combos/{slug}"
    return f"combos/{slug}-{page}"


def normalise_colors(value: Any, slug: str) -> str:
    """Colour identity letters in WUBRG order; the page slug fills gaps."""
    letters: set[str] = set()
    if isinstance(value, str):
        letters.update(ch.upper() for ch in value if ch.upper() in _WUBRG)
    elif isinstance(value, (list, tuple)):
        for item in value:
            text = str(item)
            letters.update(ch.upper() for ch in text if ch.upper() in _WUBRG)
    known = COLOURS.get(slug, {}).get("letters") or ""
    letters.update(known)
    return ",".join(colour for colour in _WUBRG if colour in letters)


def _card_list(entry: dict[str, Any]) -> list[dict[str, Any]]:
    cards = []
    for view in entry.get("cardviews") or []:
        name = (view.get("name") or "").strip()
        if name:
            cards.append({"name": name, "qty": 1, "generic": False})
    return cards


def _first(combo: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = combo.get(key)
        if value not in (None, "", []):
            return value
    return None


def combo_from_cardlist(entry: dict[str, Any], slug: str) -> dict[str, Any] | None:
    """One EDHREC ``cardlist`` entry as a checkpoint combo record."""
    combo = entry.get("combo") or {}
    cards = _card_list(entry)
    combo_id = _first(combo, "comboId", "combo_id", "spellbookId")
    if not combo_id or not cards:
        return None
    combo_id = str(combo_id)
    href = entry.get("href") or f"/combos/{slug}/{combo_id}"
    spellbook_id = str(_first(combo, "spellbookId", "spellbook_id") or combo_id)
    return {
        "id": combo_id,
        "source": "edhrec",
        "source_id": combo_id,
        "spellbook_id": spellbook_id,
        "name": " + ".join(card["name"] for card in cards),
        "color_identity": slug,
        "colors": normalise_colors(combo.get("colors"), slug),
        "cards": cards,
        "results": [str(result) for result in combo.get("results") or []],
        "decks": combo.get("count"),
        "rank": combo.get("rank"),
        "percentage": combo.get("percentage"),
        "non_card_prereq_count": combo.get("nonCardPrerequisiteCount"),
        "prereqs": _first(combo, "prerequisites", "prereqs"),
        "steps": _first(combo, "steps"),
        "url": f"{SITE_URL}{href}",
        "spellbook_url": f"{SPELLBOOK_URL}/{spellbook_id}/",
        "header": entry.get("header"),
    }


def parse_combo_page(payload: dict[str, Any], slug: str) -> dict[str, Any]:
    """Parse one JSON page (wrapped page 1 or flat page 2+) into combos + paging."""
    data = payload.get("container", {}).get("json_dict", payload)
    combos = [
        combo
        for entry in data.get("cardlists") or []
        if (combo := combo_from_cardlist(entry, slug)) is not None
    ]
    reported = _first(payload, "total_combos", "combo_count", "totalCombos")
    if reported is None:
        reported = _first(data, "total_combos", "combo_count", "totalCombos")
    return {
        "combos": combos,
        "total_pages": data.get("total_pages"),
        "more": data.get("more"),
        "reported_total": int(reported) if reported is not None else None,
    }


def completeness_line(slug: str, scraped: int, expected: int | None, *,
                      complete: bool = True, pages_done: int | None = None,
                      total_pages: int | None = None) -> str:
    """Per-colour summary such as ``azorius 2,751/2,751 ✓``, warning below 98 %."""
    if expected:
        ratio = scraped / expected
        mark = "✓" if scraped >= expected and complete else ("…" if not complete else "✗")
        line = f"{slug} {scraped:,}/{expected:,} {mark}"
        if complete and ratio < 0.98:
            line += f"  warning: below 98 % ({ratio:.1%})"
    else:
        line = f"{slug} {scraped:,} {'✓' if complete else '…'}"
    if not complete and total_pages:
        line += f"  (pages {pages_done or 0}/{total_pages}, resumes)"
    return line


def summary_line(summary: Mapping[str, Any]) -> str:
    return completeness_line(
        str(summary.get("slug") or ""),
        int(summary.get("scraped") or 0),
        summary.get("expected"),
        complete=bool(summary.get("complete")),
        pages_done=summary.get("pages_done"),
        total_pages=summary.get("total_pages"),
    )


def write_checkpoint(path: Path, data: dict[str, Any]) -> None:
    """Atomically rewrite the checkpoint so an interruption cannot corrupt it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = now()
    data["count"] = len(data.get("combos") or [])
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


def load_checkpoint(path: Path, *, fresh: bool) -> dict[str, Any]:
    if fresh or not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _log.warning("could not read checkpoint %s; starting fresh: %s", path, exc)
        return {}


def _selected_colours(colors: Iterable[str] | None) -> list[str]:
    selected = list(colors) if colors else list(COLOR_SLUGS)
    unknown = [slug for slug in selected if slug not in COLOURS]
    if unknown:
        raise ValueError(f"unknown colour identities: {', '.join(unknown)}")
    return selected


def scrape(
    output: Path = DEFAULT_OUTPUT,
    *,
    colors: Iterable[str] | None = None,
    delay: float = 1.0,
    timeout: float = 30.0,
    max_pages: int | None = None,
    fresh: bool = False,
    session: requests.Session | None = None,
    expected_counts: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """Scrape the selected colour identities, resuming from ``output``.

    ``max_pages`` caps the pages fetched by this run; unfinished colours keep
    their ``next_page`` so the next run continues there. Returns the checkpoint.
    """
    selected = _selected_colours(colors)
    checkpoint = load_checkpoint(output, fresh=fresh)
    session = session or _session()

    combos: list[dict[str, Any]] = []
    seen: set[str] = set()
    for combo in checkpoint.get("combos") or []:
        combo_id = str(combo.get("id") or "")
        if combo_id and combo_id not in seen:
            seen.add(combo_id)
            combos.append(combo)

    summaries: dict[str, dict[str, Any]] = dict(checkpoint.get("color_summaries") or {})
    expected_by_slug = dict(expected_counts or EXPECTED_COUNTS)
    fetched = 0
    budget_exhausted = False

    for slug in selected:
        summary = summaries.get(slug) or {
            "slug": slug,
            "next_page": 0,
            "pages_done": 0,
            "scraped": 0,
            "expected": expected_by_slug.get(slug),
            "complete": False,
        }
        summaries[slug] = summary

        if summary.get("complete") and not fresh:
            continue
        if (
            summary.get("total_pages")
            and int(summary.get("next_page") or 0) >= int(summary["total_pages"])
        ):
            summary["complete"] = True
            summary["line"] = summary_line(summary)

        page = 0 if fresh else int(summary.get("next_page") or 0)
        total_pages = summary.get("total_pages")
        while not summary.get("complete"):
            if max_pages is not None and fetched >= max_pages:
                budget_exhausted = True
                break
            path = combo_page_path(slug, page)
            _log.info("fetching %s", path)
            parsed = parse_combo_page(
                fetch_json(session, path, timeout=timeout), slug
            )
            if parsed["total_pages"]:
                total_pages = int(parsed["total_pages"])
            if parsed["reported_total"]:
                summary["reported"] = parsed["reported_total"]
                summary["expected"] = parsed["reported_total"]
            elif summary.get("expected") is None:
                summary["expected"] = expected_by_slug.get(slug)

            for combo in parsed["combos"]:
                if combo["id"] not in seen:
                    seen.add(combo["id"])
                    combos.append(combo)

            fetched += 1
            page += 1
            summary["scraped"] = sum(
                1 for combo in combos if combo.get("color_identity") == slug
            )
            summary["pages_done"] = page
            summary["next_page"] = page
            summary["total_pages"] = total_pages
            done = bool(total_pages) and page >= total_pages
            if not total_pages and not parsed["more"]:
                done = True
            summary["complete"] = done
            summary["line"] = summary_line(summary)
            if done:
                _log.info("%s", summary["line"])

            write_checkpoint(
                output,
                {
                    "schema_version": 1,
                    "source": JSON_URL,
                    "created_at": checkpoint.get("created_at") or now(),
                    "color_summaries": summaries,
                    "combos": combos,
                },
            )
            if done:
                break
            if max_pages is not None and fetched >= max_pages:
                budget_exhausted = True
                break
            if delay:
                time.sleep(delay)
        if budget_exhausted:
            break

    data = {
        "schema_version": 1,
        "source": JSON_URL,
        "created_at": checkpoint.get("created_at") or now(),
        "color_summaries": summaries,
        "combos": combos,
    }
    write_checkpoint(output, data)
    return data


def _session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
    return session
