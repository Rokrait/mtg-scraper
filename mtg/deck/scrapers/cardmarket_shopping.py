"""Scrape every offer for a wanted card across all its expansions.

This is the data-collection half of a Cardmarket "Shopping Wizard".  For one
wanted card it:

1. searches Cardmarket and lists every expansion that has the card, e.g.
   ``https://www.cardmarket.com/en/Magic/Products/Search?...&searchString=Adarkar+Wastes...``
   (Art Series products are skipped — their name is ``Art Series: <card>``);
2. opens each expansion's Singles page with the buyer filters
   (seller country/type/reputation, language and minimum condition), e.g.
   ``https://www.cardmarket.com/en/Magic/Products/Singles/Ninth-Edition/Adarkar-Wastes?sellerCountry=...``
   and clicks **Show more results** until every offer is rendered;
3. turns each offer row into a record (seller, seller country, seller
   reputation, condition, language, available copies and price).

The offers are handed to a callback so the CLI can persist them in a separate
SQLite DB; the shipping-aware optimisation is intentionally left to a later
step.

A wants list can also be a list of Cardmarket links (``parse_links``): a
``/Products/Singles/<expansion>/<card>`` link is that exact printing and is
scraped directly (no search), a ``/Cards/<card>`` link means any printing.  A
repeated link means one more copy; ``url1|url2`` groups alternative printings
whose copies may be split between them in any mix.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from mtg.deck.scrapers.cardmarket_base import (
    CardmarketFetcher,
    DEFAULT_BROWSER_WAIT,
    DEFAULT_CHALLENGE_WAIT,
    DEFAULT_DELAY,
    clean_text,
    parse_price,
)
from mtg.deck.scrapers.cardmarket_user_offers import (
    WantedCard,
    normalize_card_name,
    parse_wants,
)

_log = logging.getLogger(__name__)

SEARCH_URL = "https://www.cardmarket.com/en/Magic/Products/Search"
SEARCH_RESULT_SELECTOR = "a.card[href*='/Products/Singles/']"
OFFER_ROW_SELECTOR = "div.article-row"
ARTICLE_ROW_ID_RE = re.compile(r"articleRow(\d+)")
PAGE_RE = re.compile(r"\bPage\s+(\d+)\s+of\s+(\d+)\b", re.IGNORECASE)
# Art Series products are not real playable cards: skip them.
ART_SERIES_RE = re.compile(r"art[\s-]*series", re.IGNORECASE)
# A Singles product page: /Magic/Products/Singles/<expansion>/<card>
SINGLES_PRODUCT_RE = re.compile(r"/Magic/Products/Singles/([^/?#]+)/([^/?#]+)")
# A sealed precon page: /Magic/Products/Preconstructed-Decks/<deck>.  It is an
# exact product like a Singles page (one fixed printing, offers per seller).
PRECON_PRODUCT_RE = re.compile(r"/Magic/Products/Preconstructed-Decks/([^/?#]+)")
PRECON_PATH = "/Products/Preconstructed-Decks/"
# A wanted link: an exact Singles product or a card overview (any printing),
# in any site language; the query string (filters) is ignored.
WANTED_LINK_RE = re.compile(
    r"^https?://(?:www\.)?cardmarket\.com/[a-z]{2}/Magic/"
    r"(?P<path>Products/Singles/[^/?#\s]+/[^/?#\s]+"
    r"|Products/Preconstructed-Decks/[^/?#\s]+"
    r"|Cards/[^/?#\s]+)/?(?:[?#]\S*)?$")
SITE_URL = "https://www.cardmarket.com/en/Magic"
SHOW_MORE_TEXT = "show more results"

def is_precon_url(url: str) -> bool:
    """``True`` for a Cardmarket preconstructed-deck product link."""
    return PRECON_PATH in url


def is_product_url(url: str) -> bool:
    """``True`` for an exact product link (a Singles printing or a precon deck)."""
    return "/Products/Singles/" in url or is_precon_url(url)


# The buyer filters the Shopping Wizard should honour.  Kept ordered so the
# generated URL matches the one on the Cardmarket website.
DEFAULT_OFFER_FILTERS: tuple[tuple[str, str], ...] = (
    ("sellerCountry", "1,2,35,8,12,7,17,23,10"),
    ("sellerType", "0,1,2"),
    ("sellerReputation", "4"),
    ("language", "1"),
    ("minCondition", "4"),
)


def sealed_offer_filters(
        filters: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    """The buyer filters a sealed product page can use (no condition filter).

    A sealed deck has one fixed condition, so ``minCondition`` would only hide
    offers.  ``offers_url`` and the precon price scrape both use this helper so
    the recorded filters are exactly the query Cardmarket received.
    """
    return [item for item in filters if item[0] != "minCondition"]


@dataclass(frozen=True)
class Product:
    """One card/expansion pair found by the search (a Singles product page)."""

    card_name: str
    expansion: str
    url: str


@dataclass(frozen=True)
class SinglesOffer:
    """One offer row on a card's Singles page."""

    seller: str | None
    seller_country: str | None
    seller_reputation: str | None
    condition: str | None
    condition_text: str | None
    language: str | None
    quantity: int | None
    price_text: str | None
    price_eur: float | None
    article_id: int | None = None
    # False when the cart button is greyed out ("the seller does not ship to
    # your country", or a blacklist); None when the page shows no cart action.
    buyable: bool | None = None


@dataclass(frozen=True)
class WantedLink:
    """Wanted Cardmarket link(s) (canonical ``/en/`` URLs, no query) and copies.

    ``alternatives`` holds further exact printings; the copies may be bought
    from any of them, in any mix.
    """

    url: str
    quantity: int
    alternatives: tuple[str, ...] = ()

    @property
    def urls(self) -> tuple[str, ...]:
        return (self.url, *self.alternatives)

    @property
    def key(self) -> str:
        """Stable demand key: the URL alone, or all URLs of a printing group."""
        if not self.alternatives:
            return self.url
        return "|".join(sorted(self.urls))

    @property
    def is_product(self) -> bool:
        """``True`` for exact printings, ``False`` for a ``/Cards/`` link."""
        return is_product_url(self.url)

    @property
    def slug_name(self) -> str:
        """Best-effort card name from the URL, for messages before a scrape."""
        return self.url.rstrip("/").rsplit("/", 1)[-1].replace("-", " ")


def canonical_link(url: str) -> str | None:
    """``https://www.cardmarket.com/en/Magic/...`` without query, or ``None``."""
    match = WANTED_LINK_RE.match(url.strip())
    return f"{SITE_URL}/{match.group('path')}" if match else None


def _canonical_links(values: Iterable[str], where: str = "") -> list[str]:
    """Canonical URLs of one row; ``|`` separates alternative printings."""
    urls: list[str] = []
    for value in values:
        for part in value.split("|"):
            part = part.strip()
            if not part:
                continue
            url = canonical_link(part)
            if url is None:
                raise ValueError(f"{where}not a Cardmarket card link: {part!r}")
            if url not in urls:
                urls.append(url)
    if not urls:
        raise ValueError(f"{where}missing Cardmarket link")
    if len(urls) > 1 and not all(is_product_url(url) for url in urls):
        raise ValueError(
            f"{where}alternative printings must be exact Cardmarket product links")
    return urls


def parse_links(text: str) -> list[WantedLink]:
    """Parse one Cardmarket link per line; a repeated link is one more copy.

    ``2 <url>`` / ``2x <url>`` also set the copies.  ``url1|url2`` on one line
    means either exact printing may cover the copies.  Blank lines and lines
    starting with ``#`` are ignored; other lines raise ``ValueError``.  The
    order of first appearance is kept.
    """
    quantities: dict[tuple[str, ...], int] = {}
    representatives: dict[tuple[str, ...], tuple[str, ...]] = {}
    order: list[tuple[str, ...]] = []
    for number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        quantity = 1
        match = re.match(r"^(\d+)\s*x?\s+(.+)$", line, re.IGNORECASE)
        if match:
            quantity, line = int(match.group(1)), match.group(2).strip()
        urls = tuple(_canonical_links([line], f"line {number}: "))
        key = tuple(sorted(urls))
        if key not in quantities:
            order.append(key)
            representatives[key] = urls
            quantities[key] = 0
        quantities[key] += quantity
    return [WantedLink(representatives[key][0], quantities[key], representatives[key][1:])
            for key in order]


BASIC_LAND_NAMES = frozenset({
    "plains", "island", "swamp", "mountain", "forest", "wastes",
    "snow covered plains", "snow covered island", "snow covered swamp",
    "snow covered mountain", "snow covered forest", "snow covered wastes"})


def is_basic_land(name: str) -> bool:
    """``True`` for a basic land name (Plains ... Wastes, also Snow-Covered).

    Basics have dozens of expansions and cost cents, so searching them is slow
    and pointless: the scraper, wizard and cart skip name rows of basic lands.
    """
    return normalize_card_name(name) in BASIC_LAND_NAMES


def split_wants(
        cards: Iterable[WantedCard], *, skip_basic_lands: bool = True,
) -> tuple[list[WantedCard], list[WantedLink]]:
    """Split parsed wants rows into name searches and exact-printing links.

    A row with links becomes a :class:`WantedLink` and buys only those
    printings, in any mix (repeated rows add copies); a row without one keeps
    its name and is searched across every expansion.  Name rows of basic lands
    are dropped (``skip_basic_lands``); a basic with a link is kept.
    """
    names: list[WantedCard] = []
    quantities: dict[tuple[str, ...], int] = {}
    representatives: dict[tuple[str, ...], tuple[str, ...]] = {}
    order: list[tuple[str, ...]] = []
    for card in cards:
        if card.links:
            urls = tuple(_canonical_links(card.links, f"{card.name!r}: "))
            key = tuple(sorted(urls))
            if key not in quantities:
                order.append(key)
                representatives[key] = urls
                quantities[key] = 0
            quantities[key] += card.quantity
        elif skip_basic_lands and is_basic_land(card.name):
            _log.info("Skipping basic land %r (not scraped or planned)", card.name)
        else:
            names.append(card)
    return names, [WantedLink(representatives[key][0], quantities[key], representatives[key][1:])
                   for key in order]


def parse_product_header(soup: BeautifulSoup) -> tuple[str | None, str | None]:
    """``(card name, expansion)`` from a product page's ``<h1>``.

    The heading reads ``Card Name<span> Expansion - Singles</span>``; a card
    overview page (``/Cards/``) has no expansion.
    """
    heading = soup.select_one("h1")
    if heading is None:
        return None, None
    span = heading.find("span")
    expansion = None
    if span is not None:
        expansion = re.sub(
            r"\s*-\s*(Singles|Preconstructed Decks)$", "",
            clean_text(span.get_text(" ", strip=True)))
    name = clean_text(" ".join(
        str(part) for part in heading.find_all(string=True, recursive=False)))
    return name or None, expansion or None


def search_name(card_name: str) -> str:
    """Return the name to search for.

    Multi-face cards are stored as ``Front // Back`` or ``Front / Back``; their
    only Singles product is the front face, so searching the whole string finds
    nothing.
    """
    for separator in (" // ", " / "):
        if separator in card_name:
            return card_name.split(separator, 1)[0].strip()
    return card_name


def product_card_name(title: str) -> str:
    """The card a product title is for: front face, no version suffix.

    ``"Pantlaza, Sun-Favored (V.1)"`` -> ``"Pantlaza, Sun-Favored"`` and
    ``"Lone Rider // It That Rides as One"`` -> ``"Lone Rider"``.
    """
    name = title.split(" // ", 1)[0]
    while True:
        stripped = re.sub(r"\s*\([^()]*\)\s*$", "", name)
        if stripped == name:
            return name.strip()
        name = stripped


def parse_expansions(
        soup: BeautifulSoup,
        card_name: str,
        base_url: str = SEARCH_URL) -> list[Product]:
    """Parse a search-results page into the card's expansion products."""
    wanted = normalize_card_name(search_name(card_name))
    products: list[Product] = []
    seen: set[str] = set()
    for link in soup.select(SEARCH_RESULT_SELECTOR):
        href = link.get("href", "")
        title = link.select_one(".card-title") or link.select_one("h2")
        if not href or title is None:
            continue
        name = clean_text(title.get_text(" ", strip=True))
        if ART_SERIES_RE.search(name) or ART_SERIES_RE.search(href):
            continue
        # The search is fuzzy ("Solitude" also returns "Tempered in Solitude"),
        # so keep only the products whose name actually contains the wanted one.
        if wanted and normalize_card_name(product_card_name(name)) != wanted:
            continue
        symbol = title.select_one(".expansion-symbol")
        expansion = ""
        if symbol is not None:
            expansion = clean_text(
                symbol.get("aria-label")
                or symbol.get("data-bs-original-title")
                or symbol.get("title"))
        if not expansion:
            match = re.search(r"/Products/Singles/([^/]+)/", href)
            expansion = match.group(1).replace("-", " ") if match else ""
        url = urljoin(base_url, href)
        if url in seen:
            continue
        seen.add(url)
        products.append(Product(card_name=card_name, expansion=expansion, url=url))
    return products


def _seller_reputation(row) -> str | None:
    tag = row.select_one(".col-seller [class*='seller-rating']")
    if tag is None:
        return None
    for css_class in tag.get("class") or ():
        match = re.search(r"seller-rating-(.+)$", css_class)
        if match:
            return match.group(1).replace("-", " ").title()
    return clean_text(tag.get("aria-label")) or None


def _seller_country(row) -> str | None:
    tag = row.select_one(".col-seller [aria-label^='Item location:']")
    if tag is None:
        return None
    return clean_text((tag.get("aria-label") or "").split(":", 1)[-1]) or None


def _article_id(row) -> int | None:
    """Cardmarket's article id from the row id, e.g. ``articleRow2179795619``."""
    match = ARTICLE_ROW_ID_RE.fullmatch(row.get("id") or "")
    return int(match.group(1)) if match else None


def offer_buyable(row) -> bool | None:
    """Whether the logged-in buyer can put the row's article into the cart."""
    actions = row.select_one(".col-offer .actions-container")
    if actions is None:
        return None
    if actions.select_one("form button[type=submit]") is not None:
        return True
    if actions.select_one("a.btn-grey, [aria-label^='You cannot buy']") is not None:
        return False
    return None


def parse_singles_offers(soup: BeautifulSoup) -> list[SinglesOffer]:
    """Parse every offer row from one card's Singles page."""
    offers: list[SinglesOffer] = []
    for row in soup.select(OFFER_ROW_SELECTOR):
        seller_tag = row.select_one(".col-seller a[href*='/Users/']")
        seller = clean_text(seller_tag.get_text(" ", strip=True)) if seller_tag else None

        condition_tag = row.select_one(".col-product a.article-condition")
        condition = clean_text(condition_tag.get_text(" ", strip=True)) if condition_tag else None
        condition_text = condition_tag.get("data-bs-original-title") if condition_tag else None

        language_tag = row.select_one(".col-product .product-attributes span[aria-label]")
        language = clean_text(language_tag.get("aria-label")) if language_tag else None

        quantity = None
        quantity_tag = row.select_one(".col-offer .amount-container .item-count")
        if quantity_tag is not None:
            match = re.search(r"\d+", clean_text(quantity_tag.get_text(" ", strip=True)))
            if match:
                quantity = int(match.group())

        price_tag = (
            row.select_one(".col-offer .price-container .color-primary")
            or row.select_one(".col-offer .color-primary")
        )
        price_text = clean_text(price_tag.get_text(" ", strip=True)) if price_tag else None

        offers.append(SinglesOffer(
            seller=seller,
            seller_country=_seller_country(row),
            seller_reputation=_seller_reputation(row),
            condition=condition,
            condition_text=clean_text(condition_text) or None,
            language=language,
            quantity=quantity,
            price_text=price_text,
            price_eur=parse_price(price_text),
            article_id=_article_id(row),
            buyable=offer_buyable(row)))
    return offers


class CardmarketShoppingScraper(CardmarketFetcher):
    """Collect every offer for wanted cards across all their expansions."""

    def __init__(
            self,
            *,
            offer_filters: Iterable[tuple[str, str]] | None = None,
            per_site: int = 100,
            max_offer_clicks: int = 0,
            max_search_pages: int = 0,
            delay: float = DEFAULT_DELAY,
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
        super().__init__(
            SEARCH_URL,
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
        self.offer_filters = list(offer_filters) if offer_filters else list(DEFAULT_OFFER_FILTERS)
        self.per_site = per_site
        self.max_offer_clicks = max_offer_clicks
        self.max_search_pages = max_search_pages
        self.dump_dir = Path(dump_dir) if dump_dir else None

    def search_url(self, card_name: str, page: int = 1) -> str:
        params = [
            ("searchMode", "v2"),
            ("idCategory", "0"),
            ("idExpansion", "0"),
            ("searchString", card_name),
            ("onlyAvailable", "on"),
            ("idRarity", "0"),
            ("sortBy", "price_asc"),
            ("perSite", str(self.per_site)),
        ]
        if page > 1:
            params.append(("site", str(page)))
        return f"{SEARCH_URL}?{urlencode(params)}"

    def offers_url(self, product_url: str) -> str:
        filters = self.offer_filters
        if is_precon_url(product_url):
            # a sealed deck has no condition, so that filter could hide offers;
            # the query string of the link itself (``?language=1``) is replaced
            filters = sealed_offer_filters(filters)
            product_url = product_url.split("?", 1)[0]
        separator = "&" if urlsplit(product_url).query else "?"
        return f"{product_url}{separator}{urlencode(filters)}"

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

    def _dump(self, url: str, soup: BeautifulSoup) -> None:
        if self.dump_dir is None:
            return
        self.dump_dir.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", url)[-120:].strip("_")
        (self.dump_dir / f"{slug}.html").write_text(soup.prettify(), encoding="utf-8")

    @staticmethod
    def _expansion_from_product(soup: BeautifulSoup, slug: str) -> str:
        tag = soup.select_one(".expansion-symbol[aria-label]")
        if tag is not None:
            name = clean_text(tag.get("aria-label"))
            if name:
                return name
        return slug.replace("-", " ")

    def _redirect_product(self, soup: BeautifulSoup, card_name: str) -> Product | None:
        """Detect a search that redirects straight to a single Singles page.

        A card that exists in only one expansion has no results grid: Cardmarket
        sends the search straight to ``/Magic/Products/Singles/<expansion>/<card>``.
        """
        final = self.last_url or ""
        match = SINGLES_PRODUCT_RE.search(urlsplit(final).path)
        if match is None:
            return None
        split = urlsplit(final)
        url = f"{split.scheme}://{split.netloc}{split.path}"
        return Product(
            card_name=card_name,
            expansion=self._expansion_from_product(soup, match.group(1)),
            url=url)

    def search_expansions(self, card_name: str) -> list[Product]:
        """Return every expansion product that has ``card_name``."""
        products: list[Product] = []
        seen: set[str] = set()
        query = search_name(card_name)
        page = 1
        total_pages: int | None = None
        while True:
            if self.max_search_pages and page > self.max_search_pages:
                break
            url = self.search_url(query, page)
            soup = self.fetch(url)
            self._dump(url, soup)
            redirect = self._redirect_product(soup, card_name)
            if redirect is not None:
                if redirect.url not in seen:
                    seen.add(redirect.url)
                    products.append(redirect)
                break
            for product in parse_expansions(soup, card_name):
                if product.url not in seen:
                    seen.add(product.url)
                    products.append(product)
            total_pages = total_pages or self._total_pages(soup)
            if total_pages is None or page >= total_pages:
                break
            page += 1
        return products

    def _throttle(self) -> None:
        """Wait so at least ``self.delay`` seconds pass between server hits.

        Used for the "Show more results" clicks as well as page fetches so the
        scrape stays slow enough to avoid the Cloudflare bot challenge.
        """
        if self._last_request_at is None:
            return
        elapsed = time.monotonic() - self._last_request_at
        if elapsed < self.delay:
            time.sleep(self.delay - elapsed)

    def _click_show_more(self) -> int:
        """Click **Show more results** until every offer row is rendered."""
        page = self._browser_page
        if page is None:
            return 0
        clicks = 0
        while self.max_offer_clicks == 0 or clicks < self.max_offer_clicks:
            index = page.evaluate(
                """(text) => {
                    const buttons = document.querySelectorAll('button');
                    for (let i = 0; i < buttons.length; i++) {
                        const button = buttons[i];
                        const style = getComputedStyle(button);
                        if (style.display !== 'none' && style.visibility !== 'hidden'
                                && button.getBoundingClientRect().height > 0
                                && (button.textContent || '').trim().toLowerCase().includes(text)) {
                            return i;
                        }
                    }
                    return -1;
                }""",
                SHOW_MORE_TEXT)
            if index < 0:
                break
            self._throttle()
            before = page.eval_on_selector_all(OFFER_ROW_SELECTOR, "els => els.length")
            try:
                page.locator("button").nth(index).click(timeout=5_000)
            except Exception:  # noqa: BLE001 - the button may disappear mid-click
                break
            self._last_request_at = time.monotonic()
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                page.wait_for_timeout(500)
                if page.eval_on_selector_all(OFFER_ROW_SELECTOR, "els => els.length") > before:
                    break
            clicks += 1
        return clicks

    def _offers_page(self, product_url: str) -> BeautifulSoup:
        """Fetch a product page with the buyer filters and every offer shown."""
        url = self.offers_url(product_url)
        soup = self.fetch(url)
        self._dump(url, soup)
        if self.use_browser and self._browser_page is not None:
            clicks = self._click_show_more()
            if clicks:
                _log.debug("Expanded %s with %d 'Show more results' click(s)", url, clicks)
                soup = BeautifulSoup(self._browser_content(), "lxml")
        return soup

    def scrape_offers(self, product: Product) -> list[SinglesOffer]:
        """Fetch one product page (all offers) and parse the offer rows."""
        return parse_singles_offers(self._offers_page(product.url))

    def scrape_product_page(
            self, url: str) -> tuple[Product, list[SinglesOffer], BeautifulSoup]:
        """Fetch an exact product link once and return its page parsed too.

        Callers that also need the product page itself (a precon's trend and
        30-day average live outside the offer rows) use this instead of fetching
        the same filtered URL twice.
        """
        soup = self._offers_page(url)
        name, expansion = parse_product_header(soup)
        slug = SINGLES_PRODUCT_RE.search(url)
        product = Product(
            card_name=name or WantedLink(url, 1).slug_name,
            expansion=expansion or (
                slug.group(1).replace("-", " ") if slug
                else "Preconstructed Decks" if is_precon_url(url) else ""),
            url=url)
        return product, parse_singles_offers(soup), soup

    def scrape_product_link(self, url: str) -> tuple[Product, list[SinglesOffer]]:
        """Scrape an exact product link; card and expansion come from the page."""
        product, offers, _ = self.scrape_product_page(url)
        return product, offers

    def card_link_name(self, url: str) -> str:
        """The card name of a ``/Cards/`` overview link (falls back to the slug)."""
        soup = self.fetch(url)
        self._dump(url, soup)
        name, _ = parse_product_header(soup)
        return name or WantedLink(url, 1).slug_name

    def scrape(
            self,
            wants: Iterable[WantedCard],
            *,
            sink: Callable[[Product, list[SinglesOffer]], None] | None = None,
            product_filter: Callable[[Product], bool] | None = None,
            on_search: Callable[[WantedCard, list[Product]], None] | None = None,
            close: bool = False) -> dict:
        """Scrape every wanted card and hand each product's offers to ``sink``.

        ``product_filter`` is consulted before fetching a product page; when it
        returns ``False`` that page is skipped (used to resume a partial run).
        ``on_search`` receives each card's search result before its pages are
        fetched (used to forget products the search no longer lists).
        """
        wanted_list = list(wants)
        try:
            card_reports: list[dict] = []
            for index, wanted in enumerate(wanted_list, start=1):
                products = self.search_expansions(wanted.name)
                _log.info(
                    "Card %r (%d/%d): %d expansion(s)",
                    wanted.name, index, len(wanted_list), len(products))
                if on_search is not None:
                    on_search(wanted, products)
                expansion_reports: list[dict] = []
                for product in products:
                    if product_filter is not None and not product_filter(product):
                        _log.info("Skipping already-scraped product: %s", product.url)
                        continue
                    offers = self.scrape_offers(product)
                    if sink is not None:
                        sink(product, offers)
                    expansion_reports.append({
                        **asdict(product),
                        "offer_count": len(offers),
                        "offers": [asdict(offer) for offer in offers],
                    })
                card_reports.append({
                    "query": wanted.name,
                    "wanted": wanted.quantity,
                    "expansions": expansion_reports,
                })
            return {
                "source": SEARCH_URL,
                "scraped_at": datetime.now(timezone.utc).isoformat(),
                "filters": dict(self.offer_filters),
                "cards": card_reports,
                "summary": {
                    "cards": len(card_reports),
                    "expansions": sum(len(card["expansions"]) for card in card_reports),
                    "offers": sum(
                        expansion["offer_count"]
                        for card in card_reports
                        for expansion in card["expansions"]),
                },
            }
        finally:
            if close:
                self.close()


__all__ = [
    "DEFAULT_OFFER_FILTERS",
    "SEARCH_URL",
    "WantedLink",
    "BASIC_LAND_NAMES",
    "canonical_link",
    "is_basic_land",
    "is_precon_url",
    "is_product_url",
    "offer_buyable",
    "parse_links",
    "split_wants",
    "parse_product_header",
    "sealed_offer_filters",
    "Product",
    "SinglesOffer",
    "CardmarketShoppingScraper",
    "normalize_card_name",
    "parse_expansions",
    "parse_singles_offers",
    "parse_wants",
]
