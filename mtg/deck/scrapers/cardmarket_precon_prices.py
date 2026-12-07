"""Price Cardmarket preconstructed-deck product pages like the Shopping Wizard.

The category scrape (``cardmarket_precons.py``) only knows each product's
unfiltered "From" price.  This module opens the product page itself with the
Shopping Wizard's buyer filters (seller country/type/reputation, language; a
sealed deck has no condition) and records the filtered offers plus the page's
Price Trend, 30-days average and unfiltered "From" values.

The output is a resumable checkpoint (one record per canonical product URL)
that ``mtg-db ingest-precon`` matches to its decks by URL.  Shipping is not
included in any figure.
"""

from __future__ import annotations

import json
import logging
import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Sequence

from bs4 import BeautifulSoup

from .cardmarket_base import CardmarketLoginError, clean_text, parse_price
from .cardmarket_shopping import (
    CardmarketShoppingScraper,
    Product,
    SinglesOffer,
    canonical_link,
    is_precon_url,
    sealed_offer_filters,
)

_log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
SOURCE_URL = "https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks"
STATUS_OK = "ok"
STATUS_NO_OFFERS = "no-offers-with-filters"
STATUS_CHALLENGE = "challenge"
STATUS_ERROR = "error"
MAX_BLOCKED_FAILURES = 2
_CHALLENGE_TERMS = (
    "access denied", "checking your browser", "captcha", "unusual traffic",
    "verify you are human", "just a moment",
)


class CardmarketChallengeError(RuntimeError):
    """Cardmarket answered with a bot-protection page instead of the product."""


class CardmarketPreconPriceScraper(CardmarketShoppingScraper):
    """The Shopping Wizard's fetcher, used only for sealed precon product pages.

    It deliberately adds no filters of its own: ``offers_url`` removes the
    condition filter for a precon URL, and every other buyer filter is the
    wizard's ``DEFAULT_OFFER_FILTERS``.
    """


@dataclass(frozen=True)
class PriceTarget:
    """One precon product to price, with optional catalog metadata."""

    url: str
    name: str | None = None
    expansion: str | None = None


def canonical_product_url(url: str) -> str | None:
    """Canonical ``/en/`` precon product URL without a query, or ``None``."""
    canonical = canonical_link(url)
    return canonical if canonical and is_precon_url(canonical) else None


def load_catalog_products(path: str | Path) -> list[PriceTarget]:
    """Every available product URL in the category-scrape checkpoint."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    targets: list[PriceTarget] = []
    seen: set[str] = set()
    for expansion in data.get("expansions", []):
        expansion_name = expansion.get("name")
        for product in expansion.get("products", []):
            url = canonical_product_url(product.get("url") or "")
            if url is None or url in seen:
                continue
            seen.add(url)
            targets.append(PriceTarget(
                url=url,
                name=product.get("display_name") or product.get("name"),
                expansion=expansion_name or product.get("expansion_name"),
            ))
    return targets


def load_product_urls(path: str | Path) -> list[str]:
    """One Cardmarket precon URL per line; blank lines and ``#`` ignored."""
    urls: list[str] = []
    for number, raw_line in enumerate(
            Path(path).read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        url = canonical_product_url(line)
        if url is None:
            raise ValueError(f"line {number}: not a Cardmarket precon link: {line!r}")
        if url not in urls:
            urls.append(url)
    return urls


def match_products(targets: Sequence[PriceTarget], text: str) -> list[PriceTarget]:
    """Products whose URL, name or expansion contains ``text`` (casefolded)."""
    needle = text.strip().casefold()
    if not needle:
        return list(targets)
    return [
        target for target in targets
        if needle in " ".join(filter(None, (
            target.url, target.name, target.expansion))).casefold()
    ]


def is_challenge_page(soup: BeautifulSoup) -> bool:
    """Whether a fetched page is Cardmarket's bot-protection shell."""
    text = soup.get_text(" ", strip=True).casefold()
    return any(term in text for term in _CHALLENGE_TERMS)


def _normalized_label(text: str) -> str:
    return " ".join(clean_text(text).casefold().replace("-", " ").split())


def _overview_value(soup: BeautifulSoup, kinds: Sequence[str]) -> float | None:
    """Read one labelled price from a definition/table list on the page."""
    label_to_kind = {
        "from": "from",
        "price from": "from",
        "price trend": "trend",
        "trend": "trend",
        "30 days average price": "avg30",
        "30 day average price": "avg30",
        "30 days average": "avg30",
        "30 day average": "avg30",
    }
    for tag in soup.select("dt, th"):
        label = _normalized_label(tag.get_text(" ", strip=True))
        kind = label_to_kind.get(label)
        if kind is None or kind not in kinds:
            continue
        value_tag = tag.find_next_sibling("dd") or tag.find_next_sibling("td")
        if value_tag is None:
            parent = tag.parent
            value_tag = parent.find_next_sibling("dd") if parent is not None else None
        if value_tag is None:
            continue
        value = parse_price(clean_text(value_tag.get_text(" ", strip=True)))
        if value is not None:
            return value
    return None


def parse_price_overview(soup: BeautifulSoup) -> dict[str, float | None]:
    """The product page's unfiltered From, Price Trend and 30-days average."""
    return {
        "from_eur": _overview_value(soup, ("from",)),
        "trend_eur": _overview_value(soup, ("trend",)),
        "avg30_eur": _overview_value(soup, ("avg30",)),
    }


def _priced_offers(offers: Iterable[SinglesOffer]) -> list[SinglesOffer]:
    priced = [offer for offer in offers if offer.price_eur is not None]
    return sorted(priced, key=lambda offer: (offer.price_eur, offer.seller or ""))


def offer_summary(offers: Sequence[SinglesOffer]) -> dict:
    """Filtered offer count, cheapest/median3 price and the cheapest seller."""
    priced = _priced_offers(offers)
    summary = {
        "offers": len(offers),
        "cheapest_eur": None,
        "median3_eur": None,
        "seller_country": None,
        "seller_language": None,
        "seller_condition": None,
    }
    if not priced:
        return summary
    cheapest = priced[0]
    prices = [offer.price_eur for offer in priced[:3]]
    summary.update({
        "cheapest_eur": cheapest.price_eur,
        # Only a real median of three offers is meaningful; with two offers the
        # caller falls back to the cheapest price instead.
        "median3_eur": statistics.median(prices) if len(prices) >= 3 else None,
        "seller_country": cheapest.seller_country,
        "seller_language": cheapest.language,
        "seller_condition": cheapest.condition_text or cheapest.condition,
    })
    return summary


def price_record(
        target: PriceTarget,
        *,
        product: Product | None = None,
        offers: Sequence[SinglesOffer] = (),
        overview: dict[str, float | None] | None = None,
        filters: Iterable[tuple[str, str]],
        scraped_at: datetime,
        status: str | None = None,
        message: str | None = None,
) -> dict:
    """One JSON-friendly product record (all figures exclude shipping)."""
    summary = offer_summary(offers)
    if status is None:
        status = STATUS_OK if summary["offers"] else STATUS_NO_OFFERS
    record = {
        "url": target.url,
        "name": (product.card_name if product else None) or target.name,
        "expansion": (product.expansion if product else None) or target.expansion,
        "scraped_at": scraped_at.isoformat(),
        "filters": dict(filters),
        "status": status,
        **summary,
        "trend_eur": (overview or {}).get("trend_eur"),
        "avg30_eur": (overview or {}).get("avg30_eur"),
        "from_eur": (overview or {}).get("from_eur"),
        "shipping_included": False,
    }
    if message:
        record["message"] = message
    return record


def _is_challenge_error(error: BaseException) -> bool:
    message = str(error).casefold()
    return any(term in message for term in _CHALLENGE_TERMS + ("bot-protection", "challenge"))


def _is_recent(record: dict, max_age_days: float, now: datetime) -> bool:
    if max_age_days <= 0:
        return False
    try:
        scraped_at = datetime.fromisoformat(str(record.get("scraped_at") or ""))
    except ValueError:
        return False
    if scraped_at.tzinfo is None:
        scraped_at = scraped_at.replace(tzinfo=timezone.utc)
    return now - scraped_at < timedelta(days=max_age_days)


def load_price_checkpoint(path: str | Path) -> dict:
    """Read an existing price checkpoint; a corrupt file starts a new one."""
    path = Path(path)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _log.warning("Could not load %s; starting a new checkpoint: %s", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def write_price_checkpoint(path: str | Path, data: dict) -> None:
    """Atomically replace the checkpoint so an interruption cannot break JSON."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def _checkpoint(
        products: dict[str, dict],
        filters: Sequence[tuple[str, str]],
        now: datetime,
        *,
        complete: bool,
) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "source": SOURCE_URL,
        "scraped_at": now.isoformat(),
        "updated_at": now.isoformat(),
        "complete": complete,
        "shipping_included": False,
        "filters": dict(filters),
        "products": products,
    }


def scrape_prices(
        scraper: CardmarketShoppingScraper,
        targets: Sequence[PriceTarget],
        output: str | Path,
        *,
        filters: Sequence[tuple[str, str]] | None = None,
        max_age_days: float = 0,
        full_run: bool = True,
        now: datetime | None = None,
) -> dict:
    """Price ``targets``, checkpointing after every product.

    ``full_run`` is false for a subset (``--products``/``--match``): such a run
    keeps every previous product record and is never marked ``complete``.  A
    full run with an error or an interruption is also incomplete, so a partial
    or failed run cannot masquerade as a fresh complete price list.
    """
    output = Path(output)
    previous = load_price_checkpoint(output)
    products: dict[str, dict] = dict(previous.get("products") or {})
    run_filters = list(filters) if filters is not None else \
        sealed_offer_filters(scraper.offer_filters)
    expected_filters = dict(run_filters)
    now = now or datetime.now(timezone.utc)
    failures = 0
    interrupted = False
    blocked = 0

    try:
        for index, target in enumerate(targets, start=1):
            old = products.get(target.url)
            if (old and old.get("status") in (STATUS_OK, STATUS_NO_OFFERS)
                    and old.get("filters") == expected_filters
                    and _is_recent(old, max_age_days, now)):
                _log.info(
                    "Skipping %s: priced %s [%d/%d]",
                    target.name or target.url, old.get("scraped_at"), index, len(targets))
                continue
            stop = False
            try:
                product, offers, soup = scraper.scrape_product_page(target.url)
                if is_challenge_page(soup):
                    raise CardmarketChallengeError(
                        "Cardmarket returned a bot-protection page for "
                        f"{target.url}; solve the challenge and rerun")
                record = price_record(
                    target, product=product, offers=offers,
                    overview=parse_price_overview(soup),
                    filters=run_filters, scraped_at=now)
                if record["status"] == STATUS_NO_OFFERS:
                    _log.info(
                        "No offers with the buyer filters: %s [%d/%d]",
                        target.name or target.url, index, len(targets))
                else:
                    _log.info(
                        "Priced %s: %d offer(s), cheapest %.2f EUR [%d/%d]",
                        target.name or target.url, record["offers"],
                        record["cheapest_eur"] or 0, index, len(targets))
            except KeyboardInterrupt:
                interrupted = True
                raise
            except CardmarketLoginError as exc:
                # Never hammer the next product after a failed login: keep the
                # checkpoint (including this error) and stop the run.
                failures += 1
                stop = True
                record = price_record(
                    target, filters=run_filters, scraped_at=now,
                    status=STATUS_ERROR, message=str(exc))
                _log.error(
                    "Cardmarket login failed at %s; stopping the run and keeping the "
                    "checkpoint: %s", target.name or target.url, exc)
            except Exception as exc:  # noqa: BLE001 - one bad product must not stop the run
                failures += 1
                status = STATUS_CHALLENGE if _is_challenge_error(exc) else STATUS_ERROR
                record = price_record(
                    target, filters=run_filters, scraped_at=now,
                    status=status, message=str(exc))
                _log.warning(
                    "%s for %s: %s", status, target.name or target.url, exc)
                if status == STATUS_CHALLENGE:
                    blocked += 1
                    if blocked >= MAX_BLOCKED_FAILURES:
                        stop = True
                        _log.error(
                            "Stopping after %d unresolved Cardmarket challenge(s); the "
                            "checkpoint keeps every finished product", blocked)
            products[target.url] = record
            write_price_checkpoint(
                output, _checkpoint(products, run_filters, now, complete=False))
            if stop:
                break
    finally:
        complete = bool(
            full_run and not interrupted and failures == 0 and targets
            and all(
                target.url in products
                and products[target.url].get("status") in (STATUS_OK, STATUS_NO_OFFERS)
                for target in targets))
        data = _checkpoint(products, run_filters, now, complete=complete)
        write_price_checkpoint(output, data)
    return data


__all__ = [
    "CardmarketChallengeError",
    "CardmarketPreconPriceScraper",
    "MAX_BLOCKED_FAILURES",
    "PriceTarget",
    "SCHEMA_VERSION",
    "SOURCE_URL",
    "STATUS_CHALLENGE",
    "STATUS_ERROR",
    "STATUS_NO_OFFERS",
    "STATUS_OK",
    "canonical_product_url",
    "is_challenge_page",
    "load_catalog_products",
    "load_price_checkpoint",
    "load_product_urls",
    "match_products",
    "offer_summary",
    "parse_price_overview",
    "price_record",
    "scrape_prices",
    "write_price_checkpoint",
]
