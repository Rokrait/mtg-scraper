"""Put a Shopping Wizard plan into the Cardmarket shopping cart and read it back.

The wizard (``mtg/deck/market_wizard.py``) only *estimates* shipping.  The real
cost per seller is only known once the articles sit in a Cardmarket shopping
cart, so this module:

1. opens every product page of the plan (with the same buyer filters as the
   offers scrape), finds the planned seller's row (by Cardmarket article id
   when the plan has one, else by seller + price), picks the amount and clicks
   **Put in shopping cart**;
2. reads the shopping cart page: one shipment per seller with its article
   count, articles value and the shipping Cardmarket charges;
3. checks the cart against the wants list (``check_list``): every pinned
   printing link must be in the cart with its copies, every name row with
   its copies in any printing;
4. optionally empties the cart again (Cardmarket frowns on carts kept full
   without buying), seller by seller with **Remove articles from this seller**.

Nothing is ever bought.
The shipments are stored as ``shipping_quotes`` (see ``mtg/deck/market_db.py``)
so later wizard runs can estimate shipping per seller country.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from typing import Iterable
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from mtg.deck.scrapers.cardmarket_base import clean_text, parse_price
from mtg.deck.scrapers.cardmarket_shopping import (
    ARTICLE_ROW_ID_RE,
    OFFER_ROW_SELECTOR,
    CardmarketShoppingScraper,
    WantedLink,
    canonical_link,
    offer_buyable,
)
from mtg.deck.scrapers.cardmarket_user_offers import WantedCard, normalize_card_name

_log = logging.getLogger(__name__)

CART_URL = "https://www.cardmarket.com/en/Magic/ShoppingCart"
CART_EMPTY_TEXT = "your shopping cart is empty"
SHIPMENT_SELECTOR = "section.shipment-block"
REMOVE_SELLER_BUTTON = "form[data-ajax-action='ShoppingCart_RemoveSeller'] button[type=submit]"
# A planned price may have moved since the scrape; accept small increases.
DEFAULT_MAX_PRICE_INCREASE = 0.10
# A live replacement may cost this much more per copy than the planned one
# (shipping of a seller not in the cart yet included).
DEFAULT_MAX_SUBSTITUTE_EXTRA = 2.0
# Assumed shipping of a seller who is not in the cart yet (a domestic letter).
DEFAULT_NEW_SELLER_COST = 1.5
# Cardmarket only allows untracked shipping up to this order value.
TRACKED_FROM = 25.0
# Cardmarket names alternative printings "Void Mirror (V.3)" in the cart.
VERSION_SUFFIX_RE = re.compile(r"\s*\(V\.\s*\d+\)\s*$", re.IGNORECASE)
# Seconds to wait before retrying an add that Cardmarket refused (HTTP 403/429
# come in bursts when the cart is filled quickly).
DEFAULT_RETRY_WAIT = 20.0


@dataclass(frozen=True)
class PlannedArticle:
    """One plan line: buy ``quantity`` copies from ``seller`` on ``url``."""

    seller: str
    card: str
    url: str
    quantity: int
    unit_price: float
    article_id: int | None = None


@dataclass(frozen=True)
class OfferRow:
    """An offer row on a product page as far as adding it to the cart needs."""

    article_id: int
    seller: str | None
    price: float | None
    available: int
    buyable: bool | None = None


@dataclass
class CartResult:
    """What happened to one planned article."""

    article: PlannedArticle
    # added | partial | price_up | missing | unbuyable | failed | substitute | dry_run
    status: str
    added: int = 0
    article_id: int | None = None
    price: float | None = None
    seller: str | None = None  # who the copies come from, when not the planned seller

    def describe(self) -> str:
        a = self.article
        price = f"{self.price:.2f}" if self.price is not None else "?"
        via = f" from {self.seller}" if self.seller and self.seller != a.seller else ""
        return (f"{self.status:<10} {a.seller:<24} {self.added}/{a.quantity}x {a.card} "
                f"planned {a.unit_price:.2f} now {price}{via}")


@dataclass(frozen=True)
class CartShipment:
    """One seller's shipment in the shopping cart, as Cardmarket prices it."""

    seller: str
    seller_country: str | None
    article_count: int
    articles_value_eur: float
    shipping_eur: float
    shipping_method: str | None
    total_eur: float | None = None
    # every method Cardmarket offers for this shipment: ((name, price), ...)
    shipping_options: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True)
class CartLine:
    """One article in the shopping cart."""

    seller: str
    article_id: int
    card: str | None
    expansion: str | None
    url: str | None
    amount: int
    price: float


def parse_cart_lines(soup: BeautifulSoup) -> list[CartLine]:
    """Every article in the cart (each shipment lists its rows twice: desktop
    and mobile layout, so rows are de-duplicated per article id)."""
    lines: list[CartLine] = []
    for block in soup.select(SHIPMENT_SELECTOR):
        seller_tag = block.select_one(".seller-name a[href*='/Users/']")
        if seller_tag is None:
            continue
        seller = clean_text(seller_tag.get_text(" ", strip=True))
        seen: set[int] = set()
        for row in block.select("tr[data-article-id]"):
            try:
                article_id = int(row.get("data-article-id"))
            except (TypeError, ValueError):
                continue
            if article_id in seen:
                continue
            seen.add(article_id)
            link = row.select_one("a[href*='/Products/Singles/']")
            lines.append(CartLine(
                seller=seller, article_id=article_id,
                card=row.get("data-name"), expansion=row.get("data-expansion-name"),
                url=urljoin(CART_URL, link.get("href")) if link is not None else None,
                amount=int(row.get("data-amount") or 1),
                price=_data_float(row, "data-price") or 0.0))
    return lines


def _data_float(tag, name: str) -> float | None:
    try:
        return float(tag.get(name))
    except (TypeError, ValueError):
        return None


def parse_cart(soup: BeautifulSoup) -> list[CartShipment]:
    """Every shipment block of the shopping cart page.

    The summary carries machine-readable ``data-article-count``,
    ``data-item-value`` and ``data-shipping-price`` attributes; the selected
    option of the shipping-method select names the method.
    """
    shipments: list[CartShipment] = []
    for block in soup.select(SHIPMENT_SELECTOR):
        seller_tag = block.select_one(".seller-name a[href*='/Users/']")
        summary = block.select_one(".summary[data-shipping-price]")
        if seller_tag is None or summary is None:
            continue
        location = block.select_one(".seller-name [aria-label^='Item location:']")
        country = (clean_text(location.get("aria-label").split(":", 1)[1])
                   if location is not None else None)
        method_tag = block.select_one("select[name=idShippingMethod] option[selected]")
        method = None
        if method_tag is not None:
            method, _ = _shipping_option(method_tag)
        options = []
        for option in block.select("select[name=idShippingMethod] option"):
            name, price = _shipping_option(option)
            if name and price is not None and (name, price) not in options:
                options.append((name, price))
        shipments.append(CartShipment(
            seller=clean_text(seller_tag.get_text(" ", strip=True)),
            seller_country=country or None,
            article_count=int(summary.get("data-article-count") or 0),
            articles_value_eur=_data_float(summary, "data-item-value") or 0.0,
            shipping_eur=_data_float(summary, "data-shipping-price") or 0.0,
            shipping_method=method or None,
            total_eur=_data_float(summary, "data-total-price"),
            shipping_options=tuple(options)))
    return shipments


def _shipping_option(option) -> tuple[str | None, float | None]:
    """``"Tracked Letter (3,95 €)"`` -> ``("Tracked Letter", 3.95)``."""
    text = clean_text(option.get_text(" ", strip=True))
    match = re.match(r"^(.*?)\s*\(([^)]*)\)\s*$", text)
    if match is None:
        return text or None, None
    return match.group(1) or None, parse_price(match.group(2))


def lines_added(before: Iterable[CartLine], after: Iterable[CartLine]) -> list[CartLine]:
    """The cart articles ``after`` a fill that were not in the cart ``before``."""
    had: dict[int, int] = {}
    for line in before:
        had[line.article_id] = had.get(line.article_id, 0) + line.amount
    added = []
    for line in after:
        amount = line.amount - had.get(line.article_id, 0)
        if amount > 0:
            added.append(CartLine(line.seller, line.article_id, line.card, line.expansion,
                                  line.url, amount, line.price))
    return added


def check_list(
        lines: Iterable[CartLine],
        names: Iterable[WantedCard],
        links: Iterable[WantedLink],
        link_names: dict[str, str] | None = None) -> list[dict]:
    """Compare the cart articles of a fill with the list; one entry per mismatch.

    A product link (``qty;name;link`` row or links file line) is matched only
    by cart articles of exactly that printing; alternative printings of one row
    share the wanted copies, so any mix of them is accepted.  A name row (and a
    ``/Cards/`` link, named through ``link_names``: ``{url: card name}``) is
    matched by the copies of the card left over in any printing.  Copies of a
    card nobody asked for, or more than wanted, are reported too.  Each entry
    is ``{"row", "url", "urls", "wanted", "in_cart"}``; an empty list means the
    cart matches the list.
    """
    lines = [line for line in lines if line.card]
    link_names = link_names or {}
    by_url: dict[str, int] = {}
    by_name: dict[str, int] = {}
    url_name: dict[str, str] = {}
    display: dict[str, str] = {}
    for line in lines:
        card = VERSION_SUFFIX_RE.sub("", line.card)
        name = normalize_card_name(card)
        by_name[name] = by_name.get(name, 0) + line.amount
        display.setdefault(name, card)
        url = canonical_link(line.url) if line.url else None
        if url:
            by_url[url] = by_url.get(url, 0) + line.amount
            url_name[url] = name
    wanted_name: dict[str, int] = {}
    for card in names:
        key = normalize_card_name(card.name)
        wanted_name[key] = wanted_name.get(key, 0) + card.quantity
        display.setdefault(key, card.name)
    problems: list[dict] = []
    pinned: dict[str, int] = {}
    for link in links:
        if not link.is_product:
            name = link_names.get(link.url) or link.slug_name
            key = normalize_card_name(name)
            wanted_name[key] = wanted_name.get(key, 0) + link.quantity
            display.setdefault(key, name)
            continue
        urls = link.urls
        have = sum(by_url.get(url, 0) for url in urls)
        keys = {url_name[url] for url in urls if url in url_name}
        key = next(iter(keys)) if len(keys) == 1 else None
        if key:
            pinned[key] = pinned.get(key, 0) + min(have, link.quantity)
        if have < link.quantity:
            label = display.get(key or "", link.slug_name)
            problems.append({
                "row": f"{link.quantity};{label};{'|'.join(urls)}",
                "url": urls[0] if len(urls) == 1 else None,
                "urls": list(urls), "wanted": link.quantity, "in_cart": have})
    for key in sorted(set(by_name) | set(wanted_name)):
        # copies not taken by a pinned printing count for the card's name rows
        have = by_name.get(key, 0) - pinned.get(key, 0)
        want = wanted_name.get(key, 0)
        if have != want:
            label = display[key] if want else f"{display[key]} (other printing or extra)"
            problems.append({"row": f"{want};{label}", "url": None, "urls": [],
                             "wanted": want, "in_cart": have})
    return problems


def planned_articles(plan: dict) -> list[PlannedArticle]:
    """Flatten a ``plan_to_dict`` JSON plan into one entry per plan line."""
    return [
        PlannedArticle(
            seller=order["seller"], card=item["card"], url=item["url"],
            quantity=int(item["quantity"]), unit_price=float(item["unit_price_eur"]),
            article_id=item.get("article_id"))
        for order in plan["sellers"]
        for item in order["items"]
    ]


def parse_offer_rows(soup: BeautifulSoup) -> list[OfferRow]:
    """Article id, seller, price and copies on offer for every row of a page."""
    rows: list[OfferRow] = []
    for row in soup.select(OFFER_ROW_SELECTOR):
        match = ARTICLE_ROW_ID_RE.fullmatch(row.get("id") or "")
        if not match:
            continue
        seller_tag = row.select_one(".col-seller a[href*='/Users/']")
        price_tag = (row.select_one(".col-offer .price-container .color-primary")
                     or row.select_one(".col-offer .color-primary"))
        amounts = [int(option.get("value")) for option in row.select("select.amount option")
                   if (option.get("value") or "").isdigit()]
        count_tag = row.select_one(".col-offer .item-count")
        count = re.search(r"\d+", count_tag.get_text()) if count_tag else None
        rows.append(OfferRow(
            article_id=int(match.group(1)),
            seller=clean_text(seller_tag.get_text(" ", strip=True)) if seller_tag else None,
            price=parse_price(clean_text(price_tag.get_text(" ", strip=True))) if price_tag else None,
            available=max(amounts) if amounts else int(count.group()) if count else 0,
            buyable=offer_buyable(row)))
    return rows


def match_row(
        rows: Iterable[OfferRow],
        article: PlannedArticle,
        used: set[int],
        max_price_increase: float = DEFAULT_MAX_PRICE_INCREASE) -> tuple[OfferRow | None, str]:
    """Pick the row to buy ``article`` from: ``(row, status)``.

    The planned article id wins when it is still listed; otherwise the seller's
    row whose price is closest to the planned one.  ``status`` is ``ok``,
    ``price_up`` (only rows above the allowed increase), ``unbuyable`` (the
    seller's cart buttons are greyed out) or ``missing``.
    """
    rows = list(rows)
    candidates = [row for row in rows
                  if row.seller == article.seller and row.article_id not in used
                  and row.price is not None and row.available > 0
                  and row.buyable is not False]
    if not candidates and any(
            row.seller == article.seller and row.buyable is False for row in rows):
        return None, "unbuyable"
    if article.article_id is not None:
        for row in candidates:
            if row.article_id == article.article_id:
                return row, "ok"
    if not candidates:
        return None, "missing"
    # closest price first; among equal prices the row with the most copies
    candidates.sort(key=lambda row: (abs(row.price - article.unit_price), -row.available))
    best = candidates[0]
    if best.price > article.unit_price * (1 + max_price_increase) + 1e-9:
        return best, "price_up"
    return best, "ok"


def pick_substitutes(
        rows: Iterable[OfferRow],
        article: PlannedArticle,
        missing: int,
        used: set[int],
        cart_sellers: set[str],
        order_value: dict[str, float],
        *,
        max_extra: float = DEFAULT_MAX_SUBSTITUTE_EXTRA,
        new_seller_cost: float = DEFAULT_NEW_SELLER_COST,
        tracked_from: float = TRACKED_FROM) -> list[tuple[OfferRow, int]]:
    """Live replacements for ``missing`` copies of ``article`` on the same page.

    A row's cost is its price, plus ``new_seller_cost`` once if its seller is
    not in the cart yet; rows costing more than the planned price plus
    ``max_extra`` are not taken, nor rows that would push an untracked order
    over ``tracked_from``.  Cheapest first; returns ``[(row, copies)]``.
    """
    def cost(row: OfferRow) -> float:
        return row.price + (0.0 if row.seller in cart_sellers else new_seller_cost)

    candidates = sorted(
        (row for row in rows
         if row.article_id not in used and row.price is not None and row.available > 0
         and row.buyable is not False and row.seller),
        key=lambda row: (cost(row), -row.available))
    picks: list[tuple[OfferRow, int]] = []
    for row in candidates:
        if missing <= 0:
            break
        if cost(row) > article.unit_price + max_extra + 1e-9:
            break
        value = order_value.get(row.seller, 0.0)
        room = missing
        if value < tracked_from:
            # copies that keep the order under the untracked limit
            room = min(room, int((tracked_from - value - 1e-9) // row.price))
        take = min(room, row.available)
        if take <= 0:
            continue
        picks.append((row, take))
        missing -= take
        # later copies from the same seller ship together
        cart_sellers.add(row.seller)
        order_value[row.seller] = value + take * row.price
    return picks


class CardmarketCart(CardmarketShoppingScraper):
    """Drive the logged-in browser session to fill and read the shopping cart."""

    def __init__(self, *, retry_wait: float = DEFAULT_RETRY_WAIT, **kwargs) -> None:
        super().__init__(**kwargs)
        self.retry_wait = retry_wait
        # seller -> can the buyer put their articles in the cart, from every
        # product page visited (stored as seller_status by the CLI)
        self.seller_status: dict[str, bool] = {}

    def cart_soup(self) -> BeautifulSoup:
        return self.fetch(CART_URL)

    def cart_is_empty(self) -> bool:
        main = self.cart_soup().select_one("main")
        return main is not None and CART_EMPTY_TEXT in main.get_text(" ", strip=True).casefold()

    def read_shipments(self) -> list[CartShipment]:
        """Open the shopping cart and return one shipment per seller."""
        return parse_cart(self.cart_soup())

    def read_lines(self) -> list[CartLine]:
        """Open the shopping cart and return every article in it."""
        return parse_cart_lines(self.cart_soup())

    def read_cart(self) -> tuple[list[CartShipment], list[CartLine]]:
        """Open the shopping cart once: its shipments and its articles."""
        soup = self.cart_soup()
        return parse_cart(soup), parse_cart_lines(soup)

    def empty_cart(self, max_rounds: int = 200) -> int:
        """Remove every seller's articles from the cart; returns sellers removed.

        Clicks **Remove articles from this seller** one shipment at a time,
        waits for each POST and reloads the cart, then confirms it is empty.
        """
        self.cart_soup()
        page = self._browser_page
        if page is None:
            raise RuntimeError("Emptying the cart needs the browser session")
        removed = 0
        for _ in range(max_rounds):
            if page.locator(f"{SHIPMENT_SELECTOR} {REMOVE_SELLER_BUTTON}").count() == 0:
                break
            self._throttle()
            with page.expect_response(
                    lambda response: response.request.method == "POST", timeout=30_000) as info:
                # a DOM click: the button is hidden in narrow (mobile) layouts
                page.evaluate(
                    "(selector) => document.querySelector(selector).click()",
                    f"{SHIPMENT_SELECTOR} {REMOVE_SELLER_BUTTON}")
            self._last_request_at = time.monotonic()
            if not info.value.ok:
                raise RuntimeError(f"Cardmarket refused emptying the cart: HTTP {info.value.status}")
            removed += 1
            # reload so the next round only sees shipments still in the cart
            self.cart_soup()
        if not self.cart_is_empty():
            raise RuntimeError("The shopping cart is still not empty")
        return removed

    def _rows_for(self, url: str, sellers: set[str]) -> list[OfferRow]:
        """Offer rows of a product page, expanding it only if a seller is missing."""
        soup = self.fetch(self.offers_url(url))
        rows = parse_offer_rows(soup)
        if not sellers <= {row.seller for row in rows} and self._browser_page is not None:
            if self._click_show_more():
                rows = parse_offer_rows(BeautifulSoup(self._browser_content(), "lxml"))
        self.seller_status.update(
            {row.seller: row.buyable for row in rows
             if row.seller and row.buyable is not None})
        return rows

    def _put_in_cart(self, article_id: int, amount: int) -> None:
        """Choose the amount and click the row's **Put in shopping cart** button."""
        page = self._browser_page
        if page is None:
            raise RuntimeError("Adding to the cart needs the browser session")
        self._throttle()
        page.evaluate(
            """([id, amount]) => {
                const select = document.getElementById('amount' + id);
                if (select) {
                    select.value = String(amount);
                    select.dispatchEvent(new Event('change', {bubbles: true}));
                }
            }""",
            [article_id, amount])
        button = page.locator(f"#articleRow{article_id} form button[type=submit]").first
        with page.expect_response(
                lambda response: response.request.method == "POST", timeout=30_000) as info:
            button.click(timeout=10_000)
        response = info.value
        self._last_request_at = time.monotonic()
        if not response.ok:
            raise RuntimeError(
                f"Cardmarket refused adding article {article_id}: HTTP {response.status}")

    def add_plan(
            self,
            articles: list[PlannedArticle],
            *,
            dry_run: bool = False,
            max_price_increase: float = DEFAULT_MAX_PRICE_INCREASE,
            substitute: bool = True,
            max_substitute_extra: float = DEFAULT_MAX_SUBSTITUTE_EXTRA,
            new_seller_cost: float = DEFAULT_NEW_SELLER_COST) -> list[CartResult]:
        """Add every planned article; one page visit per product URL.

        With ``substitute``, copies whose planned offer is gone, short or too
        expensive are replaced on the spot from the live rows of the same page
        (see ``pick_substitutes``), preferring sellers already in the plan.
        """
        by_url: dict[str, list[PlannedArticle]] = {}
        order_value: dict[str, float] = {}
        for article in articles:
            by_url.setdefault(article.url, []).append(article)
            order_value[article.seller] = (
                order_value.get(article.seller, 0.0) + article.quantity * article.unit_price)
        cart_sellers = set(order_value)

        results: list[CartResult] = []
        for index, (url, group) in enumerate(by_url.items(), start=1):
            _log.info("Cart %d/%d: %s (%d line(s))", index, len(by_url), url, len(group))
            rows = self._rows_for(url, {article.seller for article in group})
            used: set[int] = set()
            for article in group:
                row, status = match_row(rows, article, used, max_price_increase)
                amount = 0
                if row is None or status != "ok":
                    result = CartResult(article, status, price=row.price if row else None)
                else:
                    used.add(row.article_id)
                    amount = min(article.quantity, row.available)
                    status = "dry_run" if dry_run else (
                        "added" if amount == article.quantity else "partial")
                    if not dry_run and not self._add(row.article_id, amount):
                        status, amount = "failed", 0
                    result = CartResult(
                        article, status, added=amount, article_id=row.article_id,
                        price=row.price)
                _log.info("  %s", result.describe())
                results.append(result)
                missing = article.quantity - amount
                if not missing or not substitute:
                    continue
                order_value[article.seller] -= missing * article.unit_price
                for sub, copies in pick_substitutes(
                        rows, article, missing, used, cart_sellers, order_value,
                        max_extra=max_substitute_extra, new_seller_cost=new_seller_cost):
                    used.add(sub.article_id)
                    if not dry_run and not self._add(sub.article_id, copies):
                        continue
                    result = CartResult(
                        article, "substitute", added=copies, article_id=sub.article_id,
                        price=sub.price, seller=sub.seller)
                    _log.info("  %s", result.describe())
                    results.append(result)
        return results

    def _add(self, article_id: int, amount: int) -> bool:
        """Put ``amount`` copies in the cart; ``False`` (logged) when that fails.

        A refusal with HTTP 403/429 (Cardmarket throttles fast adds) is retried
        once after ``retry_wait`` seconds.
        """
        for attempt in (1, 2):
            try:
                self._put_in_cart(article_id, amount)
                return True
            except Exception as error:  # noqa: BLE001 - report, keep going
                message = str(error).splitlines()[0]
                if attempt == 1 and re.search(r"HTTP (403|429)\b", message):
                    _log.warning("  could not add article %s: %s; retrying in %.0f s",
                                 article_id, message, self.retry_wait)
                    time.sleep(self.retry_wait)
                    continue
                _log.warning("  could not add article %s: %s", article_id, message)
                return False
        return False


__all__ = [
    "CART_URL",
    "CardmarketCart",
    "CartResult",
    "CartLine",
    "CartShipment",
    "OfferRow",
    "PlannedArticle",
    "check_list",
    "lines_added",
    "match_row",
    "parse_cart",
    "parse_cart_lines",
    "pick_substitutes",
    "parse_offer_rows",
    "planned_articles",
]
