#!/usr/bin/env python3
"""Merge a completed Cardmarket availability checkpoint into the 60-card catalog."""

from __future__ import annotations

import argparse
import json
import logging
import re
import shutil
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

_log = logging.getLogger(__name__)
DECKS_START = "const DECKS = "
DECKS_END = "];\n    const state ="


def _normalise(value: str | None) -> str:
    value = unicodedata.normalize("NFKD", value or "")
    value = value.encode("ascii", "ignore").decode("ascii")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", value.casefold()).split())


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _product_matches(deck: dict, product: dict, expansion_name: str) -> bool:
    if _normalise(deck.get("setName")) != _normalise(expansion_name):
        return False
    deck_name = _normalise(deck.get("name"))
    product_name = _normalise(product.get("name") or product.get("display_name"))
    deck_type = _normalise(deck.get("type"))
    return bool(deck_name and deck_name in product_name and deck_type in product_name)


def _build_product_index(availability: dict) -> dict[str, list[dict]]:
    index: dict[str, list[dict]] = {}
    for expansion in availability.get("expansions", []):
        if expansion.get("scraped") is not True:
            continue
        index[str(expansion["id"])] = list(expansion.get("products", []))
    return index


def _attach_availability(decks: list[dict], availability: dict) -> tuple[list[dict], int, int]:
    expansions = {str(expansion["id"]): expansion for expansion in availability["expansions"]}
    products_by_expansion = _build_product_index(availability)
    matched = 0
    unmatched = 0

    updated: list[dict] = []
    for deck in decks:
        matches: list[dict] = []
        for expansion in availability["expansions"]:
            for product in products_by_expansion.get(str(expansion["id"]), []):
                if _product_matches(deck, product, expansion["name"]):
                    matches.append(product)

        if matches:
            matches.sort(key=lambda product: (
                product.get("price_eur") is None,
                product.get("price_eur") if product.get("price_eur") is not None else float("inf")))
            product = matches[0]
            deck["cardmarket"] = {
                "available": True,
                "priceFrom": product.get("price_from"),
                "priceEur": product.get("price_eur"),
                "url": product.get("url"),
                "expansionId": product.get("expansion_id"),
                "expansionName": product.get("expansion_name"),
            }
            matched += 1
        else:
            expansion_id = next(
                (str(expansion["id"]) for expansion in availability["expansions"]
                 if _normalise(expansion.get("name")) == _normalise(deck.get("setName"))),
                None)
            deck["cardmarket"] = {
                "available": False,
                "priceFrom": None,
                "priceEur": None,
                "url": None,
                "expansionId": expansion_id,
                "expansionName": deck.get("setName"),
            }
            unmatched += 1
        updated.append(deck)
    return updated, matched, unmatched


def _replace_embedded_decks(html: str, decks: list[dict]) -> str:
    start = html.find(DECKS_START)
    if start < 0:
        raise ValueError("Could not find the embedded DECKS array")
    start += len(DECKS_START)
    end = html.find(DECKS_END, start)
    if end < 0:
        raise ValueError("Could not find the end of the embedded DECKS array")
    encoded = json.dumps(decks, indent=2, ensure_ascii=False)
    return html[:start] + encoded + html[end + 1:]


def _update_controls(html: str, scraped_at: str) -> str:
    if 'id="availabilityFilter"' not in html:
        marker = '<label class="select-wrap"><span class="sr-only">Filter by product type</span>'
        marker_start = html.find(marker)
        if marker_start < 0:
            raise ValueError("Could not find the catalog filter controls")
        marker_end = html.find("</label>", marker_start) + len("</label>")
        availability = '''
          <label class="select-wrap"><span class="sr-only">Filter by Cardmarket availability</span><select id="availabilityFilter"><option value="">Cardmarket: All</option><option value="available">Cardmarket: Available</option><option value="unavailable">Cardmarket: Not available</option></select></label>'''
        html = html[:marker_end] + availability + html[marker_end:]

    if ".badge.available" not in html:
        html = html.replace(
            "    .badge { display: inline-flex;",
            "    .badge.available { color: var(--green); border-color: rgba(143,224,173,.35); background: rgba(143,224,173,.08); }\n"
            "    .badge.unavailable { color: var(--muted); border-color: var(--line); background: rgba(157,165,180,.06); }\n"
            "    .badge { display: inline-flex;",
            1)

    html = re.sub(
        r"const state = \{[^;]+\};",
        "const state = { query: '', type: '', availability: '', decade: 'all', sort: 'date-asc' };",
        html,
        count=1)

    if "const availabilityOf =" not in html:
        marker = "    const lookupQuery = (deck) => [deck.name, deck.setName || deck.code, deck.type].filter(Boolean).join(' ');"
        additions = '''
    const availabilityOf = (deck) => deck.cardmarket && deck.cardmarket.available === true ? 'available' : 'unavailable';
    const availabilityBadge = (deck) => {
      const info = deck.cardmarket || {};
      return info.available
        ? `<span class="badge available">Cardmarket · From ${escapeHtml(info.priceFrom || 'price unavailable')}</span>`
        : '<span class="badge unavailable">Cardmarket · Not available</span>';
    };
    const cardmarketAction = (deck) => deck.cardmarket && deck.cardmarket.url
      ? `<a class="action" href="${escapeHtml(deck.cardmarket.url)}" target="_blank" rel="noreferrer">Cardmarket ↗</a>`
      : '';'''
        if marker not in html:
            raise ValueError("Could not find the catalog lookup helper")
        html = html.replace(marker, marker + additions, 1)

    html = html.replace(
        "const deckText = (deck) => [deck.name, deck.type, deck.code, deck.setName, ...aggregatedCards(deck).map((card) => card.name)].join(' ').toLowerCase();",
        "const deckText = (deck) => [deck.name, deck.type, deck.code, deck.setName, availabilityOf(deck), ...aggregatedCards(deck).map((card) => card.name)].join(' ').toLowerCase();",
        1)
    html = html.replace(
        "return DECKS.filter((deck) => (!state.type || deck.type === state.type) && (state.decade === 'all' || String(yearOf(deck)).startsWith(state.decade.slice(0, 3))) && (!q || deckText(deck).includes(q)))",
        "return DECKS.filter((deck) => (!state.type || deck.type === state.type) && (!state.availability || availabilityOf(deck) === state.availability) && (state.decade === 'all' || String(yearOf(deck)).startsWith(state.decade.slice(0, 3))) && (!q || deckText(deck).includes(q)))",
        1)
    html = html.replace(
        '<div class="deck-meta"><span class="badge">${escapeHtml(deck.type)}</span><span>${escapeHtml(cleanDate(deck.releaseDate))}</span></div>',
        '<div class="deck-meta"><span class="badge">${escapeHtml(deck.type)}</span>${availabilityBadge(deck)}<span>${escapeHtml(cleanDate(deck.releaseDate))}</span></div>',
        1)
    html = html.replace(
        '${deck.source ? `<a class="action" href="${escapeHtml(deck.source)}" target="_blank" rel="noreferrer">Source ↗</a>` : \'\'}</div>',
        '${deck.source ? `<a class="action" href="${escapeHtml(deck.source)}" target="_blank" rel="noreferrer">Source ↗</a>` : \'\'}${cardmarketAction(deck)}</div>',
        1)
    html = html.replace(
        "$('#typeFilter').addEventListener('change', (event) => { state.type = event.target.value; render(); });",
        "$('#typeFilter').addEventListener('change', (event) => { state.type = event.target.value; render(); });\n    $('#availabilityFilter').addEventListener('change', (event) => { state.availability = event.target.value; render(); });",
        1)
    html = html.replace(
        "$('#snapshot').textContent = 'MTGJSON · 2026-09-28';",
        f"$('#snapshot').textContent = 'MTGJSON · 2026-09-28 · Cardmarket {scraped_at}';",
        1)
    html = html.replace(
        "$('#footerSnapshot').textContent = 'MTGJSON 5.3.0 · 2026-09-28';",
        f"$('#footerSnapshot').textContent = 'MTGJSON 5.3.0 · 2026-09-28 · Cardmarket {scraped_at}';",
        1)
    return html


def update_catalog(catalog_path: Path, availability_path: Path, *, allow_incomplete: bool = False) -> tuple[str, int, int]:
    availability = _load_json(availability_path)
    if not availability.get("complete") and not allow_incomplete:
        raise RuntimeError(
            "Cardmarket JSON is not complete. Finish the scraper first or pass "
            "--allow-incomplete explicitly.")
    html = catalog_path.read_text(encoding="utf-8")
    start = html.find(DECKS_START)
    end = html.find(DECKS_END, start + len(DECKS_START))
    if start < 0 or end < 0:
        raise ValueError("Could not locate the embedded catalog deck data")
    decks = json.loads(html[start + len(DECKS_START):end + 1])
    decks, matched, unmatched = _attach_availability(decks, availability)
    scraped_at = availability.get("updated_at") or datetime.now(timezone.utc).isoformat()
    updated_html = _replace_embedded_decks(html, decks)
    updated_html = _update_controls(updated_html, scraped_at)
    return updated_html, matched, unmatched


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--availability", type=Path,
        default=Path("var/output/cardmarket_preconstructed_decks.json"),
        help="completed Cardmarket JSON (default: %(default)s)")
    parser.add_argument(
        "--catalog", type=Path,
        default=Path("../mtg-db/data/precon-source/preconstructed-60-catalog.html"),
        help="catalog HTML to update (default: %(default)s)")
    parser.add_argument(
        "--output", type=Path,
        help="write to another HTML path instead of updating --catalog in place")
    parser.add_argument(
        "--allow-incomplete", action="store_true",
        help="allow mapping before the Cardmarket checkpoint is complete")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="report matches without writing HTML")
    parser.add_argument("--verbose", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    output = args.output or args.catalog
    updated_html, matched, unmatched = update_catalog(
        args.catalog, args.availability, allow_incomplete=args.allow_incomplete)
    _log.info("Matched %d catalog decks to available Cardmarket products", matched)
    _log.info("Marked %d catalog decks as not currently available", unmatched)
    if args.dry_run:
        _log.info("Dry run: did not write %s", output)
        return 0
    output.parent.mkdir(parents=True, exist_ok=True)
    if output == args.catalog:
        backup = args.catalog.with_suffix(args.catalog.suffix + ".bak")
        shutil.copy2(args.catalog, backup)
        _log.info("Created backup: %s", backup)
    output.write_text(updated_html, encoding="utf-8")
    _log.info("Updated catalog: %s", output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
