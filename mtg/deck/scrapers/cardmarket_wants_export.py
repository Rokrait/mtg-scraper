"""Turn scraped wants into a JSON wants file the buying workflow can read.

A Cardmarket want can be limited to one or several expansions: "4 Three Steps
Ahead, but only from Outlaws of Thunder Junction, ``: Extras``, ``: Promos
Version 1`` or ``: Promos Version 2``" means *four copies in any mix of those
four printings*.  The buying workflow already models exactly that as a card with
``printings`` (exact product links) and ``quantity``, so this module resolves the
wanted expansion names to those links::

    {"name": "Three Steps Ahead", "quantity": 4,
     "expansions": ["Outlaws of Thunder Junction", ...],     # as on Cardmarket
     "printings": ["https://.../Outlaws-of-Thunder-Junction/Three-Steps-Ahead", ...]}

A want without an expansion ("Any") has no ``printings``: every printing counts.
A restricted want whose expansions cannot be resolved must never fall back to
"any printing" (that would buy the wrong cards), so it is left out of ``cards``
and listed under ``unresolved`` instead.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Callable, Iterable
from pathlib import Path

from mtg.deck.scrapers.cardmarket_shopping import Product, product_card_name, search_name
from mtg.deck.scrapers.cardmarket_user_offers import normalize_card_name
from mtg.deck.scrapers.cardmarket_wants import WantedEntry

_log = logging.getLogger(__name__)

ProductLookup = Callable[[str], list[Product]]
_VERSION_RE = re.compile(r"^(?P<base>.+?)\s+Version\s+(?P<version>\d+)$", re.IGNORECASE)
_VERSION_SUFFIX_RE = re.compile(r"-V\d+$")


def match_expansion(wanted: str, products: Iterable[Product]) -> list[Product]:
    """The products of ``wanted`` (an expansion name as Cardmarket's wants show it).

    Wants name a card version as ``"<expansion> Version 2"``; its product page
    lives in ``<expansion>`` with a ``-V2`` link suffix.  Without a version, every
    product of the expansion counts.
    """
    products = list(products)
    key = normalize_card_name(wanted)
    exact = [p for p in products if normalize_card_name(p.expansion) == key]
    if exact:
        return exact
    match = _VERSION_RE.match(wanted.strip())
    if match is None:
        return []
    base = normalize_card_name(match["base"])
    in_expansion = [p for p in products if normalize_card_name(p.expansion) == base]
    versioned = [p for p in in_expansion if p.url.endswith(f"-V{match['version']}")]
    if versioned:
        return versioned
    # "Portal Version 1" of a card that has one unversioned product there.
    unversioned = [p for p in in_expansion if not _VERSION_SUFFIX_RE.search(p.url)]
    return unversioned if len(unversioned) == 1 else []


def database_lookup(db_path: str | Path) -> ProductLookup:
    """Look products up in the offers DB (no network); empty when the DB is missing."""
    path = Path(db_path)
    if not path.is_file():
        return lambda _name: []
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)

    def lookup(card_name: str) -> list[Product]:
        query = search_name(card_name)
        wanted = normalize_card_name(query)
        pattern = re.sub(r"([\\%_])", r"\\\1", query) + "%"
        rows = connection.execute(
            "SELECT card_name, expansion, url FROM products "
            "WHERE card_name LIKE ? ESCAPE '\\'", (pattern,)).fetchall()
        return [Product(*row) for row in rows
                if normalize_card_name(product_card_name(row[0])) == wanted]

    return lookup


def resolve_entry(
        entry: WantedEntry, lookups: Iterable[ProductLookup],
) -> tuple[list[str], list[str]]:
    """``(product links, expansions without a product)`` of a restricted want.

    The lookups are tried in order (cheap ones first); each wanted expansion
    stops at the first lookup that knows it.
    """
    lookups = list(lookups)
    cache: dict[int, list[Product]] = {}
    urls: list[str] = []
    missing: list[str] = []
    for expansion in entry.expansions:
        matches: list[Product] = []
        for index, lookup in enumerate(lookups):
            if index not in cache:
                try:
                    cache[index] = lookup(entry.name)
                except Exception as error:  # noqa: BLE001 - one failed search must not stop the export
                    _log.warning("Product lookup for %r failed: %s", entry.name, error)
                    cache[index] = []
            matches = match_expansion(expansion, cache[index])
            if matches:
                break
        if not matches:
            missing.append(expansion)
        for product in matches:
            if product.url not in urls:
                urls.append(product.url)
    return urls, missing


def build_wants_json(
        wants_list: dict, lookups: Iterable[ProductLookup], *, scraped_at: str | None = None,
) -> dict:
    """The JSON wants file of one scraped list (``report["lists"][i]``)."""
    lookups = list(lookups)
    cards: list[dict] = []
    unresolved: list[dict] = []
    entries = sorted(
        wants_list["cards"], key=lambda card: (card["name"].casefold(), card["quantity"]))
    for raw in entries:
        entry = WantedEntry(raw["name"], raw["quantity"], tuple(raw.get("expansions") or ()))
        card: dict = {"name": entry.name, "quantity": entry.quantity}
        if not entry.expansions:
            cards.append(card)
            continue
        urls, missing = resolve_entry(entry, lookups)
        card["expansions"] = list(entry.expansions)
        if missing:
            _log.warning(
                "%s: no product found for expansion(s) %s of %r",
                wants_list["name"], ", ".join(missing), entry.name)
        if not urls:
            unresolved.append({**card, "missing": missing})
            continue
        card["printings"] = urls
        if missing:
            card["missing"] = missing
        cards.append(card)
    return {
        "list": wants_list["name"],
        "id": wants_list.get("id"),
        "url": wants_list.get("url"),
        "scraped_at": scraped_at,
        "cards": cards,
        "unresolved": unresolved,
    }


__all__ = [
    "ProductLookup",
    "build_wants_json",
    "database_lookup",
    "match_expansion",
    "resolve_entry",
]
