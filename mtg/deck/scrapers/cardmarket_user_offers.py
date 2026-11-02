"""Search Cardmarket sellers' Singles offers for a wants list.

Cardmarket's public shop pages look like::

    https://www.cardmarket.com/en/Magic/Users/<user>/Offers/Singles

You can narrow a shop with the same query parameters as the website, for
example ``?idLanguages=1&sortBy=price_asc&condition=5``.  Adding ``name=<card>``
searches that seller's stock for one card, which is exactly what this scraper
does for every entry of a wants list.

It accepts several sellers at once and answers one question per wanted card:
which seller has it, for how much, and (best-effort) which single seller to buy
it from.  The result is a per-card seller matrix plus a buying plan grouped by
seller, so a shopping run can be split across the cheapest shops.

Example::

    sellers = [
        "https://www.cardmarket.com/en/Magic/Users/cernyrytir/Offers/Singles",
        "someothershop",
    ]
    wants = [WantedCard("Vines of Vastwood", 3), WantedCard("Naturalize", 1)]
    scraper = CardmarketUserOffersScraper(
        sellers, filters={"idLanguages": "1"}, use_browser=True, launch_chrome=True)
    try:
        report = scraper.search(wants)
    finally:
        scraper.close()

The shops are Cloudflare-protected, so run with ``use_browser=True`` (and either
``launch_chrome=True`` or ``chrome_cdp_url``) to leave a visible Chrome window
open until the "verify you are human" challenge is solved once for the session.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from mtg.deck.scrapers.cardmarket_base import (
    DEFAULT_BROWSER_WAIT,
    DEFAULT_CHALLENGE_WAIT,
    DEFAULT_DELAY,
    CardmarketFetcher,
    clean_text,
    parse_price,
)

_log = logging.getLogger(__name__)

USER_OFFERS_URL = "https://www.cardmarket.com/en/Magic/Users/{user}/Offers/Singles"
PAGE_RE = re.compile(r"\bPage\s+(\d+)\s+of\s+(\d+)\b", re.IGNORECASE)
ROW_SELECTOR = "div.article-row"
PRODUCT_LINK_SELECTOR = "a[href*='/Products/Singles/']"

# Longest / most specific labels first so "near mint" wins over "mint" and
# "slightly played" wins over "played".
CONDITION_LABELS: tuple[tuple[str, str], ...] = (
    ("near mint", "NM"),
    ("light played", "LP"),
    ("slightly played", "SP"),
    ("moderately played", "MP"),
    ("heavily played", "HP"),
    ("excellent", "EX"),
    ("mint", "MT"),
    ("good", "GD"),
    ("played", "PL"),
    ("poor", "PO"),
    ("nm", "NM"),
    ("mt", "MT"),
    ("ex", "EX"),
    ("gd", "GD"),
    ("lp", "LP"),
    ("sp", "SP"),
    ("mp", "MP"),
    ("hp", "HP"),
    ("pl", "PL"),
    ("po", "PO"),
)
LANGUAGE_LABELS: tuple[tuple[str, str], ...] = (
    ("simplified chinese", "Chinese"),
    ("traditional chinese", "Traditional Chinese"),
    ("english", "English"),
    ("french", "French"),
    ("german", "German"),
    ("spanish", "Spanish"),
    ("italian", "Italian"),
    ("chinese", "Chinese"),
    ("japanese", "Japanese"),
    ("portuguese", "Portuguese"),
    ("russian", "Russian"),
    ("korean", "Korean"),
)


@dataclass(frozen=True)
class WantedCard:
    """One entry of a wants list: a card name and how many copies are needed.

    ``link`` pins the printing to one Cardmarket product (or ``/Cards/``
    overview for any printing); ``alternatives`` lists further exact printings
    that may cover the same copies.  When both are empty every expansion is
    wanted.
    """

    name: str
    quantity: int = 1
    link: str | None = None
    alternatives: tuple[str, ...] = ()

    @property
    def links(self) -> tuple[str, ...]:
        """The pinned product links; more than one means any of them is fine."""
        return ((self.link,) if self.link else ()) + self.alternatives


@dataclass(frozen=True)
class Seller:
    """A Cardmarket seller shop that can be searched for cards."""

    user: str
    base_url: str


@dataclass(frozen=True)
class Offer:
    """A single offer row from a Cardmarket seller's Singles page."""

    name: str
    url: str | None
    condition: str | None
    language: str | None
    price_text: str | None
    price_eur: float | None
    quantity: int | None
    expansion: str | None
    foil: bool
    seller_comment: str | None
    name_match: bool = False
    seller: str | None = None


def normalize_card_name(name: str) -> str:
    """Casefold and strip punctuation so fuzzy Cardmarket names can be compared."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^a-z0-9]+", " ", ascii_name.casefold())
    return " ".join(cleaned.split())


def parse_wants(text: str) -> list[WantedCard]:
    """Parse a wants list such as ``"3 Vines of Vastwood\\n1 Naturalize"``.

    Accepts a leading quantity separated by a tab or spaces (``3<TAB>Name``);
    when the quantity is omitted it defaults to ``1``.  A line may instead be
    semicolon-separated (``qty;name[;link]``), which allows commas in card
    names and pins the printing with an optional Cardmarket link.  Blank lines
    and lines starting with ``#`` are ignored.
    """
    cards: list[WantedCard] = []
    for number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if ";" in line:
            fields = [field.strip() for field in line.split(";")]
            if len(fields) > 3:
                raise ValueError(
                    f"line {number}: expected 'qty;name[;link]', got: {raw_line!r}")
            if fields[0].isdigit():
                quantity = int(fields.pop(0))
            else:
                quantity = 1
            if len(fields) > 2:
                raise ValueError(
                    f"line {number}: expected 'qty;name[;link]', got: {raw_line!r}")
            if not fields or not fields[0]:
                raise ValueError(f"line {number}: missing card name: {raw_line!r}")
            link = fields[1] if len(fields) > 1 and fields[1] else None
            cards.append(WantedCard(fields[0], quantity, link))
            continue
        quantity = 1
        match = re.match(r"^(\d+)\s+(.+)$", line)
        if match:
            quantity = int(match.group(1))
            line = match.group(2).strip()
        if not line:
            continue
        cards.append(WantedCard(line, quantity))
    return cards


def parse_wants_json(text: str) -> list[WantedCard]:
    """Parse a JSON wants list with optional alternative printings.

    The document is either a list of card objects or an object with a
    ``"cards"`` list::

        {
          "cards": [
            {"name": "Snakeskin Veil", "quantity": 4,
             "printings": ["https://.../Snakeskin-Veil-V1",
                           "https://.../Snakeskin-Veil-V3"]},
            {"name": "Nix", "quantity": 4}
          ]
        }

    ``quantity`` defaults to ``1``.  ``printings`` may be a list or a single
    URL; all of them are interchangeable.  Without ``printings`` every printing
    of the card is wanted, exactly like a ``qty name`` row.  ``"links"`` and
    ``"link"`` are accepted as aliases.
    """
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(
            f"invalid JSON at line {error.lineno}, column {error.colno}: "
            f"{error.msg}") from None
    if isinstance(data, dict):
        data = data.get("cards", data.get("wants"))
        if data is None:
            raise ValueError('expected a list of cards or an object with "cards"')
    if not isinstance(data, list):
        raise ValueError('expected a list of cards or an object with "cards"')

    cards: list[WantedCard] = []
    for index, entry in enumerate(data, start=1):
        where = f"card {index}: "
        if not isinstance(entry, dict):
            raise ValueError(f"{where}expected an object with a card name")
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{where}missing card name")
        quantity = entry.get("quantity", 1)
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
            raise ValueError(f"{where}quantity must be a positive integer")
        printings = entry.get("printings", entry.get("links", []))
        if printings is None:
            printings = []
        elif isinstance(printings, str):
            printings = [printings]
        if not isinstance(printings, list) or not all(
                isinstance(url, str) and url.strip() for url in printings):
            raise ValueError(f"{where}'printings' must be a list of Cardmarket links")
        link = entry.get("link")
        if link is not None:
            if not isinstance(link, str) or not link.strip():
                raise ValueError(f"{where}'link' must be a Cardmarket link")
            printings = [link, *printings]
        links = [url.strip() for url in printings]
        cards.append(WantedCard(
            name.strip(), quantity, links[0] if links else None, tuple(links[1:])))
    return cards


def load_wants_file(path: Path) -> list[WantedCard]:
    """Read a wants file, using the JSON format for a ``.json`` suffix."""
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        return parse_wants_json(text)
    return parse_wants(text)


def _has_word(haystack: str, needle: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", haystack) is not None


def _classify_tokens(tokens: Iterable[str]) -> tuple[str | None, str | None, bool]:
    """Return ``(condition, language, foil)`` guessed from attribute text."""
    condition: str | None = None
    language: str | None = None
    foil = False
    for token in tokens:
        low = token.casefold()
        if _has_word(low, "foil"):
            foil = True
        if condition is None:
            condition = next(
                (code for label, code in CONDITION_LABELS if _has_word(low, label)), None)
        if language is None:
            language = next(
                (name for label, name in LANGUAGE_LABELS if _has_word(low, label)), None)
    return condition, language, foil


def _row_quantity(row) -> int | None:
    """Read the number of available copies from a row's offer column."""
    for tag in row.select("[data-amount]"):
        amount = (tag.get("data-amount") or "").strip()
        if amount.isdigit():
            return int(amount)
    selectors = (
        ".col-offer .badge",
        ".col-offer [class*='amount']",
        ".col-offer [class*='quantity']",
        ".col-offer [class*='count']",
        ".col-offer .item-count",
    )
    for selector in selectors:
        tag = row.select_one(selector)
        if tag is None:
            continue
        match = re.search(r"\d+", tag.get_text(" ", strip=True))
        if match:
            return int(match.group())
    return None


def _cover_cost(offers: list[Offer], wanted: int) -> tuple[int, float]:
    """Cheapest cost to buy up to ``wanted`` copies from ``offers`` (price asc).

    Returns ``(covered_copies, total_eur)``.
    """
    covered = 0
    cost = 0.0
    priced = sorted(
        (offer for offer in offers if offer.price_eur is not None),
        key=lambda offer: offer.price_eur)
    for offer in priced:
        if covered >= wanted:
            break
        take = min(offer.quantity or 1, wanted - covered)
        covered += take
        cost += take * offer.price_eur
    return covered, cost


class CardmarketUserOffersScraper(CardmarketFetcher):
    """Search several Cardmarket sellers for a list of wanted cards."""

    def __init__(
            self,
            user_urls: str | Iterable[str],
            *,
            filters: dict[str, str | list[str]] | None = None,
            delay: float = DEFAULT_DELAY,
            max_pages: int = 0,
            session=None,
            dump_dir: str | Path | None = None,
            use_browser: bool = False,
            browser_headless: bool = False,
            browser_profile: str | None = None,
            browser_wait: float = DEFAULT_BROWSER_WAIT,
            challenge_wait: float = DEFAULT_CHALLENGE_WAIT,
            chrome_executable: str | None = None,
            chrome_cdp_url: str | None = None,
            launch_chrome: bool = False,
            chrome_user_data_dir: str | None = None) -> None:
        if isinstance(user_urls, str):
            user_urls = [user_urls]
        user_urls = [url for url in user_urls if url and url.strip()]
        if not user_urls:
            raise ValueError("At least one seller URL or username is required")

        sellers: list[Seller] = []
        query: dict[str, list[str]] = {}
        for raw in user_urls:
            base_url, user, url_query = self._parse_user_url(raw)
            sellers.append(Seller(user, base_url))
            query.update(url_query)
        query.pop("name", None)
        query.pop("site", None)
        if filters:
            for key, value in filters.items():
                query[key] = [value] if isinstance(value, str) else list(value)

        super().__init__(
            sellers[0].base_url,
            delay=delay,
            session=session,
            use_browser=use_browser,
            browser_headless=browser_headless,
            browser_profile=browser_profile,
            browser_wait=browser_wait,
            challenge_wait=challenge_wait,
            chrome_executable=chrome_executable,
            chrome_cdp_url=chrome_cdp_url,
            launch_chrome=launch_chrome,
            chrome_user_data_dir=chrome_user_data_dir)
        self.sellers = sellers
        self.filters = query
        self.max_pages = max_pages
        self.dump_dir = Path(dump_dir) if dump_dir else None

    @staticmethod
    def _parse_user_url(user_url: str) -> tuple[str, str, dict[str, list[str]]]:
        """Return ``(base_url, username, query)`` for a user shop URL or username."""
        if "://" not in user_url:
            user = user_url.strip().lstrip("@")
            if not user:
                raise ValueError("Cardmarket username cannot be empty")
            return USER_OFFERS_URL.format(user=user), user, {}
        split = urlsplit(user_url)
        if "/Users/" not in split.path:
            raise ValueError(
                "Expected a Cardmarket seller URL containing '/Users/<name>', "
                f"got: {user_url}")
        user = split.path.split("/Users/", 1)[1].split("/", 1)[0]
        if not user:
            raise ValueError(f"Could not read a username from: {user_url}")
        base_url = f"{split.scheme}://{split.netloc}{split.path}"
        query = parse_qs(split.query, keep_blank_values=True)
        return base_url, user, query

    def offers_url(self, seller: str | Seller, name: str | None = None, page: int = 1) -> str:
        """Build a seller-offers URL for one card search and page."""
        base_url = seller.base_url if isinstance(seller, Seller) else seller
        params: list[tuple[str, str]] = []
        for key, values in self.filters.items():
            params.extend((key, value) for value in values)
        if name:
            params.append(("name", name))
        if page > 1:
            params.append(("site", str(page)))
        query = urlencode(params)
        return f"{base_url}?{query}" if query else base_url

    @staticmethod
    def _total_pages(soup: BeautifulSoup) -> int | None:
        match = PAGE_RE.search(clean_text(soup.get_text(" ", strip=True)))
        if match:
            return int(match.group(2))
        pages: list[int] = []
        for link in soup.select("a.pagination-control[href], a[href*='site=']"):
            query = parse_qs(urlsplit(link.get("href", "")).query)
            for value in query.get("site", []):
                if value.isdigit():
                    pages.append(int(value))
        return max(pages) if pages else None

    @staticmethod
    def _parse_offer_row(row, source_url: str, query_key: str, seller: str | None) -> Offer | None:
        link = row.select_one(PRODUCT_LINK_SELECTOR)
        href = link.get("href") if link else None
        name = clean_text(link.get_text(" ", strip=True)) if link else ""
        if not name:
            name_tag = (
                row.select_one(".col-sellerProductInfo")
                or row.select_one(".col-product")
                or row.select_one(".col-seller")
            )
            name = clean_text(name_tag.get_text(" ", strip=True)) if name_tag else ""
        if not name:
            return None

        tokens: list[str] = []
        normalized_name = normalize_card_name(name)
        for element in row.select("[aria-label], [title], [data-bs-title], [data-original-title]"):
            for attr in ("aria-label", "data-bs-title", "data-original-title", "title"):
                value = element.get(attr)
                if not value or "<" in value:
                    continue
                # The product link often repeats the card name in a title/aria
                # attribute; a card like "Good Fortune" must not become "GD".
                if normalized_name and normalized_name in normalize_card_name(value):
                    continue
                tokens.append(value)
        condition, language, foil = _classify_tokens(tokens)

        expansion = None
        expansion_tag = row.select_one(".expansion-symbol[aria-label], [class*='expansion'][aria-label]")
        if expansion_tag:
            expansion = clean_text(expansion_tag.get("aria-label"))

        price_tag = (
            row.select_one(".col-offer .price-container .color-primary")
            or row.select_one(".col-offer .price-container")
            or row.select_one(".col-offer [class*='price']")
            or row.select_one(".col-offer")
        )
        price_text = clean_text(price_tag.get_text(" ", strip=True)) if price_tag else None

        comment_tag = row.select_one(".col-sellerComment, [class*='comment']")
        seller_comment = clean_text(comment_tag.get_text(" ", strip=True)) if comment_tag else None

        return Offer(
            name=name,
            url=urljoin(source_url, href) if href else None,
            condition=condition,
            language=language,
            price_text=price_text,
            price_eur=parse_price(price_text),
            quantity=_row_quantity(row),
            expansion=expansion,
            foil=foil,
            seller_comment=seller_comment or None,
            name_match=normalize_card_name(query_key) in normalize_card_name(name),
            seller=seller,
        )

    @classmethod
    def parse_offers(
            cls,
            soup: BeautifulSoup,
            *,
            source_url: str = "",
            query_key: str = "",
            seller: str | None = None) -> list[Offer]:
        """Parse every offer row from one seller-offers page."""
        offers: list[Offer] = []
        for row in soup.select(ROW_SELECTOR):
            offer = cls._parse_offer_row(row, source_url, query_key, seller)
            if offer is not None:
                offers.append(offer)
        return offers

    def _dump(self, url: str, soup: BeautifulSoup) -> None:
        if self.dump_dir is None:
            return
        self.dump_dir.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", url)[-120:].strip("_")
        path = self.dump_dir / f"{slug}.html"
        path.write_text(soup.prettify(), encoding="utf-8")
        _log.debug("Saved rendered page for inspection: %s", path)

    def search_seller_card(self, seller: Seller, wanted: WantedCard) -> list[Offer]:
        """Fetch every matching offer for one card at one seller (all pages)."""
        offers: list[Offer] = []
        seen: set[tuple] = set()
        page = 1
        total_pages: int | None = None
        while True:
            if self.max_pages and page > self.max_pages:
                break
            url = self.offers_url(seller, wanted.name, page)
            soup = self.fetch(url)
            self._dump(url, soup)
            for offer in self.parse_offers(
                    soup, source_url=url, query_key=wanted.name, seller=seller.user):
                key = (normalize_card_name(offer.name), offer.condition, offer.price_text,
                       offer.quantity, offer.url)
                if key not in seen:
                    seen.add(key)
                    offers.append(offer)
            total_pages = total_pages or self._total_pages(soup)
            if total_pages is None or page >= total_pages:
                break
            page += 1
        return offers

    @staticmethod
    def seller_summary(wanted: WantedCard, seller: Seller, offers: list[Offer]) -> dict:
        """Summarise one seller's offers for one card."""
        matching = [offer for offer in offers if offer.name_match]
        available = sum(offer.quantity or 1 for offer in matching)
        covered, cost = _cover_cost(matching, wanted.quantity)
        cheapest_unit = min(
            (offer.price_eur for offer in matching if offer.price_eur is not None),
            default=None)
        return {
            "seller": seller.user,
            "available_copies": available,
            "matching_offers": len(matching),
            "enough": available >= wanted.quantity,
            "cheapest_unit_eur": cheapest_unit,
            "cheapest_total_eur": round(cost, 2) if covered else None,
            "covered_copies": covered,
            "offers": [asdict(offer) for offer in offers],
        }

    @staticmethod
    def _card_result(wanted: WantedCard, summaries: list[dict]) -> dict:
        """Combine the per-seller summaries for one card and pick the best seller.

        "Best" is the cheapest seller that can cover the whole wanted quantity;
        if none can, the cheapest seller that covers the most.
        """
        def rank(summary: dict) -> tuple:
            total = summary["cheapest_total_eur"]
            return (
                0 if summary["enough"] else 1,
                total if total is not None else float("inf"),
                -summary["covered_copies"],
            )

        priced = [summary for summary in summaries if summary["cheapest_total_eur"] is not None]
        best = min(priced, key=rank) if priced else None
        covered = best["covered_copies"] if best else 0
        return {
            "query": wanted.name,
            "wanted": wanted.quantity,
            "available": any(summary["enough"] for summary in summaries),
            "best_seller": best["seller"] if best else None,
            "best_unit_eur": best["cheapest_unit_eur"] if best else None,
            "best_total_eur": best["cheapest_total_eur"] if best else None,
            "missing_copies": max(wanted.quantity - covered, 0),
            "offers": [
                offer
                for summary in summaries
                for offer in summary["offers"]
            ],
            "sellers": summaries,
        }

    @staticmethod
    def build_plan(cards: list[dict]) -> dict:
        """Group each card's chosen seller into a per-seller buying plan."""
        by_seller: dict[str, dict] = {}
        total_eur = 0.0
        cards_covered = 0
        cards_missing = 0
        for card in cards:
            best = next(
                (summary for summary in card["sellers"] if summary["seller"] == card["best_seller"]),
                None)
            if best is None:
                cards_missing += 1
                continue
            take = best["covered_copies"]
            total = best["cheapest_total_eur"] or 0.0
            total_eur += total
            if take >= card["wanted"]:
                cards_covered += 1
            else:
                cards_missing += 1
            entry = by_seller.setdefault(
                card["best_seller"], {"seller": card["best_seller"], "items": [], "total_eur": 0.0})
            entry["items"].append({
                "query": card["query"],
                "take": take,
                "unit_eur": best["cheapest_unit_eur"],
                "total_eur": round(total, 2),
            })
            entry["total_eur"] = round(entry["total_eur"] + total, 2)

        sellers = sorted(by_seller.values(), key=lambda entry: entry["total_eur"], reverse=True)
        for entry in sellers:
            entry["cards"] = len(entry["items"])

        return {
            "sellers": sellers,
            "total_eur": round(total_eur, 2),
            "cards_covered": cards_covered,
            "cards_missing": cards_missing,
        }

    def search(
            self,
            wants: Iterable[WantedCard],
            *,
            close: bool = False) -> dict:
        """Search every seller for every wanted card and return a JSON report."""
        wanted_list = list(wants)
        try:
            summaries: dict[str, list[dict]] = {wanted.name: [] for wanted in wanted_list}
            for index, seller in enumerate(self.sellers, start=1):
                _log.info(
                    "Searching seller %s (%d/%d) for %d card(s)",
                    seller.user, index, len(self.sellers), len(wanted_list))
                for wanted in wanted_list:
                    offers = self.search_seller_card(seller, wanted)
                    summaries[wanted.name].append(
                        self.seller_summary(wanted, seller, offers))

            cards = [
                self._card_result(wanted, summaries[wanted.name])
                for wanted in wanted_list
            ]
            plan = self.build_plan(cards)
            return {
                "source": self.base_url,
                "sellers": [seller.user for seller in self.sellers],
                "filters": {key: values for key, values in self.filters.items()},
                "scraped_at": datetime.now(timezone.utc).isoformat(),
                "cards": cards,
                "plan": plan,
                "summary": {
                    "sellers": len(self.sellers),
                    "cards_requested": len(cards),
                    "cards_available": sum(1 for card in cards if card["available"]),
                    "cards_missing": sum(1 for card in cards if not card["available"]),
                    "cheapest_total_eur": plan["total_eur"],
                },
            }
        finally:
            if close:
                self.close()


__all__ = [
    "CONDITION_LABELS",
    "LANGUAGE_LABELS",
    "Offer",
    "Seller",
    "USER_OFFERS_URL",
    "WantedCard",
    "CardmarketUserOffersScraper",
    "load_wants_file",
    "normalize_card_name",
    "parse_wants",
    "parse_wants_json",
]
