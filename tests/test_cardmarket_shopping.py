from bs4 import BeautifulSoup

from mtg.deck import market_db
from mtg.deck.scrapers.cardmarket_shopping import (
    Product,
    SinglesOffer,
    parse_expansions,
    parse_singles_offers,
    search_name,
)

SEARCH_HTML = """
<div class="row">
  <div class="d-flex mb-4 col-12 col-sm-6">
    <a class="card galleryBox" href="/en/Magic/Products/Singles/Ninth-Edition/Adarkar-Wastes">
      <div class="card-body">
        <h2 class="card-title h3">
          <span class="expansion-symbol" aria-label="Ninth Edition"></span>
          Adarkar Wastes
        </h2>
        <p class="card-text text-muted">From <b>0,20 &euro;</b></p>
      </div>
    </a>
  </div>
  <div class="d-flex mb-4 col-12 col-sm-6">
    <a class="card galleryBox"
       href="/en/Magic/Products/Singles/Dominaria-United-Extras/Art-Series-Adarkar-Wastes-V1">
      <div class="card-body">
        <h2 class="card-title h3">
          <span class="expansion-symbol" aria-label="Dominaria United: Extras"></span>
          Art Series: Adarkar Wastes (V.1)
        </h2>
      </div>
    </a>
  </div>
</div>
"""

OFFERS_HTML = """
<div class="row g-0 article-row" id="articleRow2151754714">
  <div class="col-sellerProductInfo col">
    <div class="col-seller">
      <span class="seller-info">
        <span class="fonticon-seller-rating-outstanding"></span>
        <span aria-label="Item location: France" class="icon"></span>
        <a href="/en/Magic/Users/duduremus">duduremus</a>
      </span>
    </div>
    <div class="col-product">
      <div class="product-attributes col">
        <a class="article-condition condition-ex"
           data-bs-original-title="Excellent"><span class="badge">EX</span></a>
        <span aria-label="English" class="icon"></span>
      </div>
    </div>
  </div>
  <div class="col-offer col-auto">
    <div class="price-container"><span class="color-primary">1,40 &euro;</span></div>
    <div class="amount-container"><span class="item-count">2</span></div>
  </div>
</div>
"""


FUZZY_HTML = """
<div class="row">
  <a class="card galleryBox" href="/en/Magic/Products/Singles/Eldritch-Moon/Lone-Rider">
    <h2 class="card-title h3">
      <span class="expansion-symbol" aria-label="Eldritch Moon"></span>
      Lone Rider // It That Rides as One
    </h2>
  </a>
  <a class="card galleryBox" href="/en/Magic/Products/Singles/Throne-of-Eldraine/Lonesome-Unicorn">
    <h2 class="card-title h3">
      <span class="expansion-symbol" aria-label="Throne of Eldraine"></span>
      Lonesome Unicorn // Rider in Need
    </h2>
  </a>
</div>
"""


def test_search_name_uses_the_front_face():
    assert search_name("Lone Rider / It That Rides as One") == "Lone Rider"
    assert search_name("Surgical Suite // Hospital Room") == "Surgical Suite"
    assert search_name("Adarkar Wastes") == "Adarkar Wastes"


def test_parse_expansions_drops_fuzzy_matches():
    products = parse_expansions(
        BeautifulSoup(FUZZY_HTML, "lxml"), "Lone Rider / It That Rides as One")
    assert [product.expansion for product in products] == ["Eldritch Moon"]


def test_parse_expansions_skips_art_series():
    products = parse_expansions(BeautifulSoup(SEARCH_HTML, "lxml"), "Adarkar Wastes")
    assert products == [Product(
        card_name="Adarkar Wastes",
        expansion="Ninth Edition",
        url="https://www.cardmarket.com/en/Magic/Products/Singles/Ninth-Edition/Adarkar-Wastes",
    )]


def test_parse_singles_offers_extracts_fields():
    offers = parse_singles_offers(BeautifulSoup(OFFERS_HTML, "lxml"))
    assert offers == [SinglesOffer(
        seller="duduremus",
        seller_country="France",
        seller_reputation="Outstanding",
        condition="EX",
        condition_text="Excellent",
        language="English",
        quantity=2,
        price_text="1,40 €",
        price_eur=1.4,
    )]


def test_market_db_roundtrip(tmp_path):
    conn = market_db.connect(tmp_path / "offers.db")
    card_id = market_db.upsert_card(conn, "Adarkar Wastes", "adarkar wastes")
    offers = parse_singles_offers(BeautifulSoup(OFFERS_HTML, "lxml"))

    assert market_db.product_scraped(conn, "https://example.test/p") is False
    _, count = market_db.save_offers(
        conn, card_id=card_id, card_name="Adarkar Wastes", expansion="Ninth Edition",
        url="https://example.test/p", offers=offers)
    assert count == 1
    assert market_db.product_scraped(conn, "https://example.test/p") is True

    # re-scraping the same URL replaces, not duplicates, its offers
    market_db.save_offers(
        conn, card_id=card_id, card_name="Adarkar Wastes", expansion="Ninth Edition",
        url="https://example.test/p", offers=offers)
    assert market_db.stats(conn) == {
        "cards": 1, "products": 1, "offers": 1, "sellers": 1}
    conn.close()
