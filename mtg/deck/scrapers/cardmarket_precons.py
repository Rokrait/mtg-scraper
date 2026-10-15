"""Scrape the Cardmarket Magic preconstructed-deck product catalog.

This is deliberately separate from :mod:`cardmarket`, which parses decklists
embedded in Cardmarket Insight articles.  The product catalog is useful for
availability and sealed-product prices, and does not contain card lists.
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Iterable
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from mtg.deck.scrapers.cardmarket_base import (
    DEFAULT_BROWSER_WAIT,
    DEFAULT_CHALLENGE_WAIT,
    DEFAULT_DELAY,
    CardmarketFetcher,
    clean_text,
    find_installed_chrome,
    parse_price,
)

_log = logging.getLogger(__name__)

BASE_URL = "https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks"
CATEGORY_ID = "18"
DEFAULT_PER_SITE = 30
PAGE_RE = re.compile(r"\bPage\s+(\d+)\s+of\s+(\d+)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Expansion:
    """A Cardmarket expansion option that can be used as a filter."""

    id: str
    name: str


@dataclass(frozen=True)
class Product:
    """An available sealed preconstructed product shown by Cardmarket."""

    name: str
    display_name: str
    expansion_id: str
    expansion_name: str
    url: str
    price_from: str | None
    price_eur: float | None
    available: bool = True


def _without_expansion_prefix(display_name: str, expansion_name: str) -> str:
    prefix = f"{expansion_name}:"
    if display_name.casefold().startswith(prefix.casefold()):
        return display_name[len(prefix):].strip()
    return display_name


class CardmarketPreconstructedScraper(CardmarketFetcher):
    """Discover expansions and scrape all available products in each one.

    Cardmarket uses ``site`` as a one-based page number.  The first page has no
    ``site`` parameter in the supplied URLs; subsequent pages use
    ``site=2``, ``site=3``, and so on.
    """

    def __init__(
            self,
            base_url: str = BASE_URL,
            *,
            delay: float = DEFAULT_DELAY,
            per_site: int = DEFAULT_PER_SITE,
            session=None,
            use_browser: bool = False,
            browser_headless: bool = False,
            browser_profile: str | None = None,
            browser_wait: float = DEFAULT_BROWSER_WAIT,
            challenge_wait: float = DEFAULT_CHALLENGE_WAIT,
            chrome_executable: str | None = None,
            chrome_cdp_url: str | None = None,
            launch_chrome: bool = False,
            chrome_user_data_dir: str | None = None) -> None:
        if per_site < 1:
            raise ValueError("per_site must be positive")
        self.per_site = per_site
        super().__init__(
            base_url,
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

    @staticmethod
    def discover_expansions(soup: BeautifulSoup) -> list[Expansion]:
        """Read every non-``All`` option from Cardmarket's expansion select."""
        select = soup.select_one("select[id^='idExpansion'], select[name='idExpansion']")
        if not select:
            raise ValueError("Cardmarket expansion selector was not found")

        expansions: list[Expansion] = []
        seen: set[str] = set()
        for option in select.select("option"):
            expansion_id = (option.get("value") or "").strip()
            name = clean_text(option.get_text(" ", strip=True))
            if not expansion_id or expansion_id == "0" or not name or name.casefold() == "all":
                continue
            if expansion_id in seen:
                continue
            seen.add(expansion_id)
            expansions.append(Expansion(expansion_id, name))
        return expansions

    def expansion_url(self, expansion: Expansion, page: int = 1) -> str:
        """Build a stable available-products URL for one expansion page."""
        params = {
            "searchMode": "v2",
            "idCategory": CATEGORY_ID,
            "idExpansion": expansion.id,
            "onlyAvailable": "on",
            "sortBy": "date_asc",
            "perSite": str(self.per_site),
        }
        if page > 1:
            params["site"] = str(page)
        return f"{self.base_url}?{urlencode(params)}"

    @staticmethod
    def _page_count(soup: BeautifulSoup) -> int | None:
        match = PAGE_RE.search(clean_text(soup.get_text(" ", strip=True)))
        return int(match.group(2)) if match else None

    @staticmethod
    def _next_page(soup: BeautifulSoup, current_page: int) -> int | None:
        candidates: list[int] = []
        for link in soup.select("a.pagination-control[href]"):
            query = parse_qs(urlsplit(link["href"]).query)
            for value in query.get("site", []):
                if value.isdigit() and int(value) > current_page:
                    candidates.append(int(value))
        return min(candidates) if candidates else None

    @staticmethod
    def parse_products(
            soup: BeautifulSoup,
            expansion: Expansion,
            *,
            source_url: str) -> list[Product]:
        """Parse available product cards from one results page."""
        products: list[Product] = []
        for card in soup.select("a.galleryBox[href]"):
            href = card.get("href", "")
            if "/Magic/Products/Preconstructed-Decks/" not in href:
                continue
            title_tag = card.select_one("h2.card-title")
            if not title_tag:
                continue
            display_name = clean_text(title_tag.get_text(" ", strip=True))
            expansion_label = title_tag.select_one(".expansion-symbol[aria-label]")
            card_expansion_name = clean_text(
                expansion_label.get("aria-label") if expansion_label else expansion.name)
            price_tag = card.select_one("p.card-text b")
            price_from = clean_text(price_tag.get_text(" ", strip=True)) if price_tag else None
            products.append(Product(
                name=_without_expansion_prefix(display_name, card_expansion_name),
                display_name=display_name,
                expansion_id=expansion.id,
                expansion_name=card_expansion_name or expansion.name,
                url=urljoin(source_url, href),
                price_from=price_from,
                price_eur=parse_price(price_from),
            ))
        return products

    def scrape_expansion(self, expansion: Expansion, *, max_pages: int = 0) -> dict:
        """Scrape every available product for one expansion, including empty ones."""
        products: list[Product] = []
        seen_urls: set[str] = set()
        page = 1
        total_pages: int | None = None
        pages_scraped = 0

        while True:
            if max_pages and page > max_pages:
                break
            url = self.expansion_url(expansion, page)
            soup = self.fetch(url)
            page_products = self.parse_products(soup, expansion, source_url=url)
            for product in page_products:
                if product.url not in seen_urls:
                    seen_urls.add(product.url)
                    products.append(product)
            pages_scraped += 1
            total_pages = total_pages or self._page_count(soup)

            next_page = self._next_page(soup, page)
            if total_pages is not None:
                next_page = page + 1 if page < total_pages else None
            elif next_page is None and len(page_products) >= self.per_site:
                next_page = page + 1
            if not next_page:
                break
            page = next_page

        return {
            "id": expansion.id,
            "name": expansion.name,
            "url": self.expansion_url(expansion),
            "pages": pages_scraped,
            "scraped": True,
            "scraped_at": datetime.now(timezone.utc).isoformat(),
            "products": [asdict(product) for product in products],
        }

    def scrape(
            self,
            *,
            expansions: Iterable[Expansion] | None = None,
            max_expansions: int = 0,
            max_pages: int = 0) -> dict:
        """Discover expansions and return a JSON-serializable availability catalog."""
        if expansions is None:
            catalog_soup = self.fetch(self.base_url)
            discovered = self.discover_expansions(catalog_soup)
        else:
            discovered = list(expansions)
        if max_expansions:
            discovered = discovered[:max_expansions]

        try:
            results = []
            total_expansions = len(discovered)
            for index, expansion in enumerate(discovered, start=1):
                result = self.scrape_expansion(expansion, max_pages=max_pages)
                results.append(result)
                _log.info(
                    "Scraped %d available decks from %s (%s) [%d/%d]",
                    len(result["products"]), expansion.name, expansion.id,
                    index, total_expansions)
            return {
                "source": self.base_url,
                "category": "Preconstructed Decks",
                "only_available": True,
                "sort": "date_asc",
                "per_site": self.per_site,
                "scraped_at": datetime.now(timezone.utc).isoformat(),
                "expansions": results,
            }
        finally:
            self.close()


__all__ = [
    "BASE_URL",
    "CATEGORY_ID",
    "CardmarketPreconstructedScraper",
    "DEFAULT_BROWSER_WAIT",
    "DEFAULT_CHALLENGE_WAIT",
    "Expansion",
    "Product",
    "find_installed_chrome",
]
