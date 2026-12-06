"""Precon price scrape: wizard filters, page overview, checkpoint and statuses."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from bs4 import BeautifulSoup

from mtg.deck.scrapers.cardmarket_precon_prices import (
    PriceTarget,
    canonical_product_url,
    is_challenge_page,
    load_catalog_products,
    load_product_urls,
    match_products,
    offer_summary,
    parse_price_overview,
    scrape_prices,
    STATUS_CHALLENGE,
    STATUS_ERROR,
    STATUS_NO_OFFERS,
    STATUS_OK,
)
from mtg.deck.scrapers.cardmarket_shopping import (
    DEFAULT_OFFER_FILTERS,
    CardmarketShoppingScraper,
    sealed_offer_filters,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "precon_prices"
PRODUCT = ("https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks/"
           "Commander-Masters-Enduring-Enchantments-Commander-Deck")
OTHER = ("https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks/"
         "Commander-Wilds-of-Eldraine-Virtue-and-Valor-Commander-Deck")


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakePriceScraper(CardmarketShoppingScraper):
    """Supply saved pages instead of touching Cardmarket."""

    def __init__(self, pages: dict[str, str], failures: dict[str, BaseException] | None = None):
        super().__init__(delay=0)
        self.pages = pages
        self.failures = failures or {}
        self.requested: list[str] = []

    def fetch(self, url: str, *, html: str | None = None) -> BeautifulSoup:
        self.requested.append(url)
        key = url.split("?", 1)[0]
        if key in self.failures:
            raise self.failures[key]
        return BeautifulSoup(self.pages[key], "lxml")


def write_catalog(path: Path, urls: list[str]) -> None:
    path.write_text(json.dumps({
        "expansions": [
            {"id": "1", "name": "Commander Masters", "products": [
                {"name": "Enduring Enchantments", "display_name":
                 "Commander Masters: Enduring Enchantments Commander Deck",
                 "url": url, "price_eur": 28.5}
                for url in urls
            ]},
        ],
    }), encoding="utf-8")


def test_request_url_is_exactly_the_wizards_and_has_no_condition():
    scraper = FakePriceScraper({PRODUCT: fixture("product_offers.html")})
    scraper.scrape_product_page(PRODUCT)
    wizard = CardmarketShoppingScraper(delay=0).offers_url(PRODUCT)
    assert scraper.requested == [wizard]
    assert "minCondition" not in scraper.requested[0]
    query = parse_qs(urlsplit(scraper.requested[0]).query)
    for key, value in DEFAULT_OFFER_FILTERS:
        if key != "minCondition":
            assert query[key] == [value]
    # The wizard's defaults themselves are untouched.
    assert ("minCondition", "4") in DEFAULT_OFFER_FILTERS
    assert sealed_offer_filters(DEFAULT_OFFER_FILTERS) == [
        item for item in DEFAULT_OFFER_FILTERS if item[0] != "minCondition"]


def test_product_page_overview_reads_from_trend_and_30_day_average():
    soup = BeautifulSoup(fixture("product_offers.html"), "lxml")
    assert parse_price_overview(soup) == {
        "from_eur": 28.5, "trend_eur": 31.2, "avg30_eur": 30.1}


def test_offer_summary_uses_the_three_cheapest_offers_median():
    scraper = FakePriceScraper({PRODUCT: fixture("product_offers.html")})
    _, offers, _ = scraper.scrape_product_page(PRODUCT)
    summary = offer_summary(offers)
    assert summary == {
        "offers": 4,
        "cheapest_eur": 10.0,
        "median3_eur": 12.0,
        "seller_country": "France",
        "seller_language": "English",
        "seller_condition": "Near Mint",
    }
    # With only two offers there is no median of three; the caller uses cheapest.
    assert offer_summary(offers[:2])["median3_eur"] is None
    assert offer_summary([])["offers"] == 0


def test_full_run_writes_a_complete_record_with_the_effective_filters(tmp_path):
    catalog = tmp_path / "catalog.json"
    write_catalog(catalog, [PRODUCT])
    output = tmp_path / "prices.json"
    scraper = FakePriceScraper({PRODUCT: fixture("product_offers.html")})

    data = scrape_prices(scraper, load_catalog_products(catalog), output)

    assert data["complete"] is True
    assert data["shipping_included"] is False
    record = data["products"][PRODUCT]
    assert record["name"] == "Enduring Enchantments"
    assert record["expansion"] == "Commander Masters"
    assert record["status"] == STATUS_OK
    assert record["offers"] == 4
    assert record["cheapest_eur"] == 10.0
    assert record["median3_eur"] == 12.0
    assert record["trend_eur"] == 31.2
    assert record["avg30_eur"] == 30.1
    assert record["from_eur"] == 28.5
    assert record["shipping_included"] is False
    assert "minCondition" not in record["filters"]
    assert record["filters"]["language"] == "1"
    assert json.loads(output.read_text(encoding="utf-8")) == data
    assert not (tmp_path / f".{output.name}.tmp").exists()


def test_no_offers_with_filters_is_a_valid_complete_result(tmp_path):
    catalog = tmp_path / "catalog.json"
    write_catalog(catalog, [PRODUCT])
    output = tmp_path / "prices.json"
    scraper = FakePriceScraper({PRODUCT: fixture("product_no_offers.html")})

    data = scrape_prices(scraper, load_catalog_products(catalog), output)

    assert data["complete"] is True
    record = data["products"][PRODUCT]
    assert record["status"] == STATUS_NO_OFFERS
    assert record["offers"] == 0
    assert record["cheapest_eur"] is None
    assert record["from_eur"] == 28.5


def test_partial_run_keeps_previous_complete_prices_and_is_not_complete(tmp_path):
    catalog = tmp_path / "catalog.json"
    write_catalog(catalog, [PRODUCT, OTHER])
    output = tmp_path / "prices.json"
    old = datetime(2026, 1, 1, tzinfo=timezone.utc).isoformat()
    output.write_text(json.dumps({
        "complete": True,
        "products": {
            PRODUCT: {"url": PRODUCT, "status": STATUS_OK, "scraped_at": old,
                      "cheapest_eur": 11.0, "offers": 3},
            OTHER: {"url": OTHER, "status": STATUS_OK, "scraped_at": old,
                    "cheapest_eur": 22.0, "offers": 3},
        },
    }), encoding="utf-8")
    scraper = FakePriceScraper({OTHER: fixture("product_offers.html")})

    data = scrape_prices(
        scraper, [PriceTarget(OTHER)], output, full_run=False)

    assert scraper.requested and OTHER in scraper.requested[0]
    assert data["complete"] is False
    assert data["products"][PRODUCT]["cheapest_eur"] == 11.0
    assert data["products"][PRODUCT]["scraped_at"] == old
    assert data["products"][OTHER]["cheapest_eur"] == 10.0


def test_challenge_page_and_error_are_recorded_without_marking_complete(tmp_path):
    catalog = tmp_path / "catalog.json"
    write_catalog(catalog, [PRODUCT, OTHER])
    output = tmp_path / "prices.json"
    scraper = FakePriceScraper({
        PRODUCT: fixture("challenge.html"),
        OTHER: fixture("product_offers.html"),
    }, failures={})

    data = scrape_prices(scraper, load_catalog_products(catalog), output)
    assert data["products"][PRODUCT]["status"] == STATUS_CHALLENGE
    assert data["products"][OTHER]["status"] == STATUS_OK
    assert data["complete"] is False

    failing = FakePriceScraper({OTHER: fixture("product_offers.html")},
                               failures={PRODUCT: RuntimeError("network down")})
    data = scrape_prices(failing, load_catalog_products(catalog), output)
    assert data["products"][PRODUCT]["status"] == STATUS_ERROR
    assert "network down" in data["products"][PRODUCT]["message"]
    assert data["complete"] is False


def test_interrupted_run_resumes_and_skips_recent_products(tmp_path):
    catalog = tmp_path / "catalog.json"
    write_catalog(catalog, [PRODUCT, OTHER])
    output = tmp_path / "prices.json"
    targets = load_catalog_products(catalog)

    class Interrupting(FakePriceScraper):
        def fetch(self, url: str, *, html: str | None = None) -> BeautifulSoup:
            if url.split("?", 1)[0] == OTHER:
                raise KeyboardInterrupt
            return super().fetch(url, html=html)

    with pytest.raises(KeyboardInterrupt):
        scrape_prices(
            Interrupting({PRODUCT: fixture("product_offers.html")}), targets, output)

    partial = json.loads(output.read_text(encoding="utf-8"))
    assert partial["complete"] is False
    assert PRODUCT in partial["products"]
    assert OTHER not in partial["products"]

    resumed = FakePriceScraper({
        PRODUCT: fixture("product_offers.html"),
        OTHER: fixture("product_offers.html"),
    })
    data = scrape_prices(resumed, targets, output, max_age_days=1)

    # The first product is recent, so the resume reads only the missing one.
    assert all(url.split("?", 1)[0] == OTHER for url in resumed.requested)
    assert data["complete"] is True
    assert set(data["products"]) == {PRODUCT, OTHER}


def test_catalog_urls_are_canonical_and_matchable(tmp_path):
    catalog = tmp_path / "catalog.json"
    write_catalog(catalog, [f"{PRODUCT}?language=1"])
    targets = load_catalog_products(catalog)
    assert targets[0].url == PRODUCT
    assert match_products(targets, "enduring") == targets
    assert match_products(targets, "virtue") == []
    products = tmp_path / "products.txt"
    products.write_text(
        f"# a comment\nhttps://www.cardmarket.com/de/Magic/Products/Preconstructed-Decks/"
        f"Commander-Masters-Enduring-Enchantments-Commander-Deck?language=1\n",
        encoding="utf-8")
    assert load_product_urls(products) == [PRODUCT]
    assert canonical_product_url(
        "https://www.cardmarket.com/en/Magic/Products/Singles/Ninth-Edition/Adarkar-Wastes"
    ) is None


def test_challenge_fixture_is_detected():
    assert is_challenge_page(BeautifulSoup(fixture("challenge.html"), "lxml"))
    assert not is_challenge_page(
        BeautifulSoup(fixture("product_offers.html"), "lxml"))
