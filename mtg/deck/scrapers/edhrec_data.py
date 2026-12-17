"""Scrape per-card and per-tag data from https://edhrec.com.

EDHREC is a Next.js app whose pages are backed by static JSON files on
``json.edhrec.com`` (``/pages/cards/<slug>.json``, ``/pages/tags/<path>.json``),
so no HTML parsing is needed. The parsers turn the raw payload into a small,
stable, provider-tagged document (``provider: "edhrec"``) that mtg-db can ingest
later. See ``mtg-db/docs/implementation/edhrec/`` (data map, site map, link list).

Cards are not read from a link file: the card list comes from the mtg-db
``printings`` table (one row per ``oracle_id``) and the EDHREC slug is built from
the card name (``Talisman of Creativity`` -> ``talisman-of-creativity``).
Tag pages come from ``edhrec-links.tsv``.

Named ``edhrec_data`` because ``edhrec.py`` is the deck scraper.
Run it via ``scripts/scrape_edhrec.py``.
"""

from __future__ import annotations

import csv
import json
import logging
import random
import re
import sqlite3
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator
from urllib.parse import urlparse

import requests

_log = logging.getLogger(__name__)

PROVIDER = "edhrec"
SITE_URL = "https://edhrec.com"
JSON_URL = "https://json.edhrec.com/pages"
DEFAULT_OUTPUT_DIR = Path("var/output/edhrec")
DEFAULT_ARTDB = Path("../mtg-db/data/scryfall-images/artdb.sqlite")
DEFAULT_LINKS_TSV = Path("../mtg-db/docs/implementation/edhrec/edhrec-links.tsv")
USER_AGENT = "Mozilla/5.0 (compatible; mtg-scraper/0.1; personal MTG collection tool)"

# EDHREC only has pages for cards that are legal (or banned) in Commander.
COMMANDER_LEGALITIES = ("legal", "restricted", "banned")

_URL_RE = re.compile(r"/(cards|tags)/([^?#]+)")

# EDHREC card-list pages that are not /tags pages but should become tags in
# mtg-db: slug -> (JSON page path, label, public page URL). They are written
# under tags/ like any tag page, so ingest-edhrec and build-edhrec-tags pick
# them up as edhrec:<slug> (e.g. edhrec:game-changers, edhrec:all-mana-rocks).
# Note: tags/mana-rocks already exists and is the EDHREC Mana Rocks *theme*
# page (cards played in those decks); all-mana-rocks is the actual card list.
EXTRA_TAG_PAGES: dict[str, tuple[str, str, str]] = {
    "all-mana-rocks": ("top/mana-artifacts", "All Mana Rocks", f"{SITE_URL}/mana-rocks"),
    "game-changers": ("top/game-changers", "Game Changers", f"{SITE_URL}/game-changers"),
}


class Missing(Exception):
    """EDHREC has no page here (the JSON host answers 403 AccessDenied / 404)."""


# --------------------------------------------------------------------------- urls / slugs

def parse_target(value: str, kind: str) -> str:
    """Slug (cards) or path below /tags (tags) from a full EDHREC URL or a bare value.

    ``https://edhrec.com/tags/tokens/mono-white/budget`` -> ``tokens/mono-white/budget``.
    """
    value = value.strip()
    if "://" not in value:
        return value.strip("/")
    match = _URL_RE.search(urlparse(value).path)
    if not match or match.group(1) != kind:
        raise ValueError(f"not an EDHREC {kind} URL: {value!r}")
    return match.group(2).strip("/")


def slugify(name: str) -> str:
    """EDHREC card slug: ascii, lower case, ``'``/``.`` dropped, other punctuation -> ``-``.

    ``_`` is kept (``_____ Goblin`` -> ``_____-goblin``).
    """
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    text = re.sub(r"['’.]", "", text)
    return re.sub(r"[^a-z0-9_]+", "-", text).strip("-")


def card_slug_candidates(name: str) -> list[str]:
    """Slugs to try, best first. Multi-face cards: ``A // B`` is usually ``a-b`` or ``a``."""
    out = [slugify(name)]
    if " // " in name:
        faces = name.split(" // ")
        out += [slugify(faces[0]), slugify(" ".join(faces))]
    return list(dict.fromkeys(s for s in out if s))


def anchor(header: str) -> str:
    """Page anchor of a list header: ``High Lift Cards`` -> ``high-lift-cards``."""
    return re.sub(r"[^a-z0-9]+", "-", header.lower()).strip("-")


# --------------------------------------------------------------------------- http

def _session() -> requests.Session:
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    return session


def fetch_json(session: requests.Session, path: str, *, timeout: float = 30.0,
               retries: int = 4) -> dict[str, Any]:
    """GET ``/pages/<path>.json``. Raises :class:`Missing` when the page does not exist."""
    url = f"{JSON_URL}/{path}.json"
    for attempt in range(retries):
        _log.debug("GET %s", url)
        try:
            response = session.get(url, timeout=timeout)
        except requests.RequestException as exc:
            _log.warning("%s: %s (attempt %d/%d)", url, exc, attempt + 1, retries)
        else:
            if response.status_code in (403, 404) and len(response.content) < 2000:
                raise Missing(url)
            if response.status_code == 429 or response.status_code >= 500:
                _log.warning("%s: HTTP %d (attempt %d/%d)", url, response.status_code, attempt + 1, retries)
            else:
                response.raise_for_status()
                payload = response.json()
                # EDHREC answers 200 with a stub like {"redirect": "/cards/404"}
                # for pages that do not exist (e.g. some banned cards).
                if (isinstance(payload, dict) and "redirect" in payload
                        and "container" not in payload and "header" not in payload):
                    raise Missing(f"{url} -> {payload['redirect']}")
                return payload
        time.sleep(2 ** attempt * 2)
    raise RuntimeError(f"giving up on {url}")


# --------------------------------------------------------------------------- parsing

def _inclusion(num_decks: int | None, potential_decks: int | None) -> float | None:
    if not num_decks or not potential_decks:
        return None
    return round(num_decks / potential_decks, 6)


def _cardview(view: dict[str, Any]) -> dict[str, Any]:
    """One entry of a recommendation list (card or commander)."""
    out: dict[str, Any] = {
        "scryfall_id": view.get("id"),
        "name": view.get("name"),
        "slug": view.get("sanitized") or view.get("slug"),
        "num_decks": view.get("num_decks"),
        "potential_decks": view.get("potential_decks"),
        "inclusion": _inclusion(view.get("num_decks"), view.get("potential_decks")),
    }
    for key in ("lift", "synergy", "trend_zscore"):  # lift: card lists, synergy: tag pages, trend: top pages
        if view.get(key) is not None:
            out[key] = view[key]
    return out


def _lists(payload: dict[str, Any], page_url: str) -> dict[str, dict[str, Any]]:
    """``container.json_dict.cardlists`` keyed by EDHREC's list id, in page order.

    Each list gets its ``anchor`` and ``url`` (``<page>#new-commanders`` ...).
    """
    out: dict[str, dict[str, Any]] = {}
    for cardlist in payload.get("container", {}).get("json_dict", {}).get("cardlists", []):
        header = cardlist.get("header") or cardlist["tag"]
        out[cardlist["tag"]] = {
            "header": header,
            "anchor": anchor(header),
            "url": f"{page_url}#{anchor(header)}",
            "cards": [_cardview(v) for v in cardlist.get("cardviews", [])],
        }
    return out


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_card(slug: str, payload: dict[str, Any], *, oracle_id: str | None = None) -> dict[str, Any]:
    card = payload["container"]["json_dict"]["card"]
    panels = payload.get("panels", {})
    page_url = f"{SITE_URL}/cards/{slug}"
    return {
        "provider": PROVIDER,
        "kind": "card",
        "slug": slug,
        "oracle_id": oracle_id,
        "source_url": page_url,
        "similar_cards_url": f"{page_url}/similar-cards",
        "fetched_at": _now(),
        "card": {
            "scryfall_id": card.get("id"),
            "name": card.get("name"),
            "num_decks": card.get("num_decks"),
            "potential_decks": card.get("potential_decks"),
            "inclusion": _inclusion(card.get("num_decks"), card.get("potential_decks")),
            "salt": card.get("salt"),
            "color_identity": card.get("color_identity"),
            "prices": card.get("prices"),
        },
        # ordered, best first (names only: EDHREC gives no ids here)
        "similar": payload.get("similar", []),
        # in how many decks of each colour identity the card appears
        "color_identity_decks": [
            {"slug": c.get("slug"), "name": c.get("value"), "count": c.get("count")}
            for c in panels.get("colorlinks", [])
        ],
        # average number of each card type in decks that play this card
        "average_type_counts": {
            k: payload[k]
            for k in ("creature", "instant", "sorcery", "artifact", "enchantment",
                      "battle", "planeswalker", "land", "basic", "nonbasic")
            if k in payload
        },
        "lists": _lists(payload, page_url),
    }


def parse_list_page(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    """A plain list page such as ``top/enchantments/core/month`` (``path`` is the URL path)."""
    page_url = f"{SITE_URL}/{path}"
    return {
        "provider": PROVIDER,
        "kind": "list",
        "slug": path,
        "source_url": page_url,
        "fetched_at": _now(),
        "page": {"name": payload.get("header"), "bracket_counts": payload.get("bracket_counts")},
        "lists": _lists(payload, page_url),
    }


def parse_tag(path: str, payload: dict[str, Any], *, name: str | None = None,
              source_url: str | None = None) -> dict[str, Any]:
    """``path`` is everything below /tags: ``tokens``, ``tokens/budget``, ``artifacts/azorius/expensive``.

    ``name`` / ``source_url`` override the page header and URL for the extra
    card-list pages in :data:`EXTRA_TAG_PAGES`.
    """
    page_url = source_url or f"{SITE_URL}/tags/{path}"
    return {
        "provider": PROVIDER,
        "kind": "tag",
        "slug": path,
        "source_url": page_url,
        "fetched_at": _now(),
        "tag": {
            "name": name or payload.get("header"),
            "budget_counts": payload.get("budget_counts"),
        },
        # decks per colour identity group, linking to the colour-filtered tag page
        "color_breakdown": [
            {
                "group": group.get("header"),
                "items": [
                    {"name": i.get("textLeft"), "colors": i.get("colors"),
                     "count": i.get("count"), "url": i.get("url")}
                    for i in group.get("items", [])
                ],
            }
            for group in payload.get("related_info", [])
        ],
        "lists": _lists(payload, page_url),
    }


# --------------------------------------------------------------------------- sources

def load_db_cards(artdb: Path, legalities: Iterable[str] = COMMANDER_LEGALITIES) -> list[dict[str, str]]:
    """One entry per gameplay card (``oracle_id``) that EDHREC can have a page for.

    The name is the card-level name from ``card_json`` (``printings.name`` is per face).
    """
    marks = ",".join("?" for _ in legalities)
    conn = sqlite3.connect(f"file:{artdb}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            f"""SELECT oracle_id, json_extract(card_json, '$.name')
                FROM printings
                WHERE oracle_id IS NOT NULL AND lang = 'en'
                  AND json_extract(card_json, '$.legalities.commander') IN ({marks})
                GROUP BY oracle_id""",
            tuple(legalities),
        ).fetchall()
    finally:
        conn.close()
    cards = [{"oracle_id": oid, "name": name} for oid, name in rows if name]
    cards.sort(key=lambda c: c["name"])
    return cards


def load_tag_paths(links_tsv: Path, *, sitemap_only: bool = False) -> list[str]:
    """Tag page paths (below /tags) from ``edhrec-links.tsv``, base tags before their variants."""
    paths: list[str] = []
    with links_tsv.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh, delimiter="\t"):
            if row["type"] != "tags" or (sitemap_only and row["source"] != "sitemap"):
                continue
            path = urlparse(row["url"]).path.removeprefix("/tags").strip("/")
            if path:
                paths.append(path)
    paths.sort(key=lambda p: (p.count("/"), p))
    return paths


# --------------------------------------------------------------------------- output

def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read_missing(path: Path) -> set[str]:
    if not path.exists():
        return set()
    return {json.loads(line)["key"] for line in path.read_text(encoding="utf-8").splitlines() if line}


def _log_missing(path: Path, key: str, **extra: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"key": key, "at": _now(), **extra}, ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------- scraping

def scrape_card(slug: str, output_dir: Path = DEFAULT_OUTPUT_DIR, *, oracle_id: str | None = None,
                raw: bool = False, session: requests.Session | None = None,
                timeout: float = 30.0) -> Path:
    session = session or _session()
    payload = fetch_json(session, f"cards/{slug}", timeout=timeout)
    if raw:
        _write_json(output_dir / "raw" / "cards" / f"{slug}.json", payload)
    path = output_dir / "cards" / f"{slug}.json"
    _write_json(path, parse_card(slug, payload, oracle_id=oracle_id))
    return path


def scrape_tag(tag_path: str, output_dir: Path = DEFAULT_OUTPUT_DIR, *, raw: bool = False,
               session: requests.Session | None = None, timeout: float = 30.0) -> Path:
    session = session or _session()
    extra = EXTRA_TAG_PAGES.get(tag_path)
    json_path = extra[0] if extra else f"tags/{tag_path}"
    payload = fetch_json(session, json_path, timeout=timeout)
    if raw:
        _write_json(output_dir / "raw" / "tags" / f"{tag_path}.json", payload)
    path = output_dir / "tags" / f"{tag_path}.json"
    _write_json(path, parse_tag(
        tag_path, payload,
        name=extra[1] if extra else None,
        source_url=extra[2] if extra else None))
    return path


def scrape(cards: list[str], tags: list[str], output_dir: Path = DEFAULT_OUTPUT_DIR, *,
           raw: bool = False, delay: float = 1.0, timeout: float = 30.0) -> list[Path]:
    """Scrape explicit card slugs and tag paths, ``delay`` seconds apart (no resume logic)."""
    session = _session()
    jobs = [(scrape_card, s) for s in cards] + [(scrape_tag, s) for s in tags]
    written: list[Path] = []
    for i, (func, key) in enumerate(jobs):
        if i:
            time.sleep(delay)
        try:
            written.append(func(key, output_dir, raw=raw, session=session, timeout=timeout))
        except Missing as exc:
            _log.warning("no EDHREC page: %s", exc)
    return written


def _sample(items: list[Any], limit: int | None, shuffle_seed: int | None) -> list[Any]:
    if shuffle_seed is not None:
        items = items[:]
        random.Random(shuffle_seed).shuffle(items)
    return items[:limit] if limit else items


def scrape_db_cards(artdb: Path = DEFAULT_ARTDB, output_dir: Path = DEFAULT_OUTPUT_DIR, *,
                    limit: int | None = None, shuffle_seed: int | None = None,
                    refresh: bool = False, retry_missing: bool = False, raw: bool = False,
                    delay: float = 1.0, timeout: float = 30.0) -> dict[str, int]:
    """Scrape every commander-legal card of the DB; resumable.

    Already scraped cards (file exists) and cards EDHREC has no page for (listed in
    ``cards/_missing.jsonl``) are skipped unless ``refresh`` / ``retry_missing``.
    ``limit`` counts cards that are actually requested this run.
    """
    cards = _sample(load_db_cards(artdb), None, shuffle_seed)
    missing_log = output_dir / "cards" / "_missing.jsonl"
    known_missing = set() if retry_missing else _read_missing(missing_log)
    session = _session()
    stats = {"db_cards": len(cards), "scraped": 0, "missing": 0, "skipped": 0, "errors": 0}
    requested = 0
    for card in cards:
        if limit and requested >= limit:
            break
        slugs = card_slug_candidates(card["name"])
        if not refresh and any((output_dir / "cards" / f"{s}.json").exists() for s in slugs):
            stats["skipped"] += 1
            continue
        if card["oracle_id"] in known_missing:
            stats["skipped"] += 1
            continue
        if requested:
            time.sleep(delay)
        requested += 1
        for slug in slugs:
            try:
                scrape_card(slug, output_dir, oracle_id=card["oracle_id"], raw=raw,
                            session=session, timeout=timeout)
            except Missing:
                continue
            except Exception:
                _log.exception("card %s (%s) failed", card["name"], slug)
                stats["errors"] += 1
                break
            stats["scraped"] += 1
            _log.info("card %-40s -> %s", card["name"], slug)
            break
        else:
            stats["missing"] += 1
            _log_missing(missing_log, card["oracle_id"], name=card["name"], tried=slugs)
            _log.info("card %-40s no EDHREC page (tried %s)", card["name"], ", ".join(slugs))
    return stats


def all_tag_paths(links_tsv: Path = DEFAULT_LINKS_TSV, *, sitemap_only: bool = False) -> list[str]:
    """Tag paths from ``edhrec-links.tsv`` plus the extra card-list tags (mana rocks, game changers)."""
    paths = load_tag_paths(links_tsv, sitemap_only=sitemap_only)
    extras = [key for key in EXTRA_TAG_PAGES if key not in paths]
    return extras + paths


def _scrape_tag_paths(paths: list[str], output_dir: Path, *, limit: int | None = None,
                      shuffle_seed: int | None = None, refresh: bool = False,
                      retry_missing: bool = False, raw: bool = False, delay: float = 1.0,
                      timeout: float = 30.0) -> dict[str, int]:
    """Scrape ``paths`` under ``tags/``; resumable, ``refresh`` re-scrapes existing files."""
    paths = _sample(paths, None, shuffle_seed)
    missing_log = output_dir / "tags" / "_missing.jsonl"
    known_missing = set() if retry_missing else _read_missing(missing_log)
    session = _session()
    stats = {"tag_pages": len(paths), "scraped": 0, "missing": 0, "skipped": 0, "errors": 0}
    requested = 0
    for path in paths:
        if limit and requested >= limit:
            break
        if (not refresh and (output_dir / "tags" / f"{path}.json").exists()) or path in known_missing:
            stats["skipped"] += 1
            continue
        if requested:
            time.sleep(delay)
        requested += 1
        try:
            scrape_tag(path, output_dir, raw=raw, session=session, timeout=timeout)
        except Missing:
            stats["missing"] += 1
            _log_missing(missing_log, path)
            _log.info("tag  %-50s no EDHREC page", path)
        except Exception:
            _log.exception("tag %s failed", path)
            stats["errors"] += 1
        else:
            stats["scraped"] += 1
            _log.info("tag  %s", path)
    return stats


def scrape_tag_pages(links_tsv: Path = DEFAULT_LINKS_TSV, output_dir: Path = DEFAULT_OUTPUT_DIR, *,
                     sitemap_only: bool = False, limit: int | None = None,
                     shuffle_seed: int | None = None, refresh: bool = False,
                     retry_missing: bool = False, raw: bool = False, delay: float = 1.0,
                     timeout: float = 30.0) -> dict[str, int]:
    """Scrape the tag pages of ``edhrec-links.tsv`` (base tag, colour and budget/expensive variants); resumable."""
    return _scrape_tag_paths(
        all_tag_paths(links_tsv, sitemap_only=sitemap_only), output_dir,
        limit=limit, shuffle_seed=shuffle_seed, refresh=refresh,
        retry_missing=retry_missing, raw=raw, delay=delay, timeout=timeout)


def scrape_extra_tag_pages(output_dir: Path = DEFAULT_OUTPUT_DIR, *, limit: int | None = None,
                           shuffle_seed: int | None = None, refresh: bool = False,
                           retry_missing: bool = False, raw: bool = False, delay: float = 1.0,
                           timeout: float = 30.0) -> dict[str, int]:
    """Scrape only the extra card-list tags (``EXTRA_TAG_PAGES``: all-mana-rocks, game-changers).

    No limit by default; ``refresh=True`` re-scrapes existing files (-f/--refresh).
    """
    return _scrape_tag_paths(
        list(EXTRA_TAG_PAGES), output_dir,
        limit=limit, shuffle_seed=shuffle_seed, refresh=refresh,
        retry_missing=retry_missing, raw=raw, delay=delay, timeout=timeout)


def status(artdb: Path = DEFAULT_ARTDB, links_tsv: Path = DEFAULT_LINKS_TSV,
           output_dir: Path = DEFAULT_OUTPUT_DIR, *, sitemap_only: bool = False) -> dict[str, dict[str, int]]:
    """Progress of the card and tag crawls: done (file exists), missing (no EDHREC page), remaining."""
    cards = load_db_cards(artdb)
    missing = _read_missing(output_dir / "cards" / "_missing.jsonl")
    done = sum(
        1 for c in cards
        if any((output_dir / "cards" / f"{s}.json").exists() for s in card_slug_candidates(c["name"]))
    )
    card_missing = sum(1 for c in cards if c["oracle_id"] in missing)
    paths = load_tag_paths(links_tsv, sitemap_only=sitemap_only)
    paths += [key for key in EXTRA_TAG_PAGES if key not in paths]
    tag_missing_keys = _read_missing(output_dir / "tags" / "_missing.jsonl")
    tag_done = sum(1 for p in paths if (output_dir / "tags" / f"{p}.json").exists())
    tag_missing = sum(1 for p in paths if p in tag_missing_keys)
    return {
        "cards": {"total": len(cards), "done": done, "missing": card_missing,
                  "remaining": len(cards) - done - card_missing},
        "tags": {"total": len(paths), "done": tag_done, "missing": tag_missing,
                 "remaining": len(paths) - tag_done - tag_missing},
    }


# --------------------------------------------------------------------------- variants / generic pages

COLORS = (
    "colorless", "mono-white", "mono-blue", "mono-black", "mono-red", "mono-green",
    "azorius", "boros", "dimir", "golgari", "gruul", "izzet", "orzhov", "rakdos", "selesnya", "simic",
    "bant", "esper", "grixis", "jund", "naya", "abzan", "jeskai", "sultai", "mardu", "temur",
    "glint-eye", "dune-brood", "ink-treader", "witch-maw", "yore-tiller", "five-color",
)
BRACKETS = ("core", "exhibition", "optimized", "upgraded", "cedh")
TIMEFRAMES = ("week", "month")


def tag_variants(tag: str) -> list[str]:
    """``tokens`` plus its budget/expensive and per-colour variants (99 paths, many do not exist)."""
    out = [tag, f"{tag}/budget", f"{tag}/expensive"]
    for color in COLORS:
        out += [f"{tag}/{color}", f"{tag}/{color}/budget", f"{tag}/{color}/expensive"]
    return out


def top_variants(path: str) -> list[str]:
    """``top/enchantments`` plus bracket, week/month and bracket+week/month variants (18 pages)."""
    out = [path, *(f"{path}/{b}" for b in BRACKETS), *(f"{path}/{t}" for t in TIMEFRAMES)]
    for bracket in BRACKETS:
        out += [f"{path}/{bracket}/{t}" for t in TIMEFRAMES]
    return out


def scrape_jobs(jobs: list[tuple[str, str]], output_dir: Path = DEFAULT_OUTPUT_DIR, *,
                refresh: bool = False, retry_missing: bool = False, raw: bool = False,
                delay: float = 1.0, timeout: float = 30.0) -> dict[str, int]:
    """Resumable scrape of ``("tag", path)`` and ``("page", path)`` jobs.

    ``page`` jobs are plain list pages (``top/enchantments``) stored under ``pages/``.
    Existing files and pages logged as missing are skipped.
    """
    session = _session()
    stats = {"jobs": len(jobs), "scraped": 0, "missing": 0, "skipped": 0, "errors": 0}
    known_missing = {
        kind: (set() if retry_missing else _read_missing(output_dir / folder / "_missing.jsonl"))
        for kind, folder in (("tag", "tags"), ("page", "pages"))
    }
    requested = 0
    for kind, path in jobs:
        folder = "tags" if kind == "tag" else "pages"
        if (not refresh and (output_dir / folder / f"{path}.json").exists()) or path in known_missing[kind]:
            stats["skipped"] += 1
            continue
        if requested:
            time.sleep(delay)
        requested += 1
        try:
            if kind == "tag":
                scrape_tag(path, output_dir, raw=raw, session=session, timeout=timeout)
            else:
                payload = fetch_json(session, path, timeout=timeout)
                if raw:
                    _write_json(output_dir / "raw" / "pages" / f"{path}.json", payload)
                _write_json(output_dir / "pages" / f"{path}.json", parse_list_page(path, payload))
        except Missing:
            stats["missing"] += 1
            _log_missing(output_dir / folder / "_missing.jsonl", path)
            _log.info("%-4s %-50s no EDHREC page", kind, path)
        except Exception:
            _log.exception("%s %s failed", kind, path)
            stats["errors"] += 1
        else:
            stats["scraped"] += 1
            _log.info("%-4s %s", kind, path)
    return stats
