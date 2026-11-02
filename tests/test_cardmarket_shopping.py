from bs4 import BeautifulSoup

from mtg.deck import market_db
import pytest

from mtg.deck.scrapers.cardmarket_shopping import (
    Product,
    SinglesOffer,
    WantedLink,
    parse_expansions,
    parse_links,
    parse_product_header,
    parse_singles_offers,
    search_name,
    split_wants,
)
from mtg.deck.scrapers.cardmarket_user_offers import WantedCard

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
        article_id=2151754714,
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

    # re-scraping the same URL adds a snapshot: one current offer, two in history
    market_db.save_offers(
        conn, card_id=card_id, card_name="Adarkar Wastes", expansion="Ninth Edition",
        url="https://example.test/p", offers=offers)
    assert market_db.stats(conn) == {
        "cards": 1, "products": 1, "offers": 1, "sellers": 1, "offer_history": 2}
    history = market_db.price_history(conn, "adarkar wastes")
    assert [row["min_price"] for row in history] == [1.4, 1.4]
    assert history[0]["scraped_at"] < history[1]["scraped_at"]
    conn.close()


def test_scraped_checks_respect_max_age(tmp_path):
    from datetime import timedelta
    conn = market_db.connect(tmp_path / "offers.db")
    card_id = market_db.upsert_card(conn, "Adarkar Wastes", "adarkar wastes")
    assert market_db.card_scraped(conn, "adarkar wastes") is False
    market_db.save_offers(
        conn, card_id=card_id, card_name="Adarkar Wastes", expansion="Ninth Edition",
        url="https://example.test/p", offers=[])
    assert market_db.product_scraped(conn, "https://example.test/p", max_age=timedelta(hours=1))
    assert market_db.card_scraped(conn, "adarkar wastes", max_age=timedelta(hours=1))
    conn.execute("UPDATE products SET scraped_at = '2020-01-01T00:00:00+00:00'")
    assert not market_db.product_scraped(
        conn, "https://example.test/p", max_age=timedelta(hours=12))
    assert not market_db.card_scraped(conn, "adarkar wastes", max_age=timedelta(hours=12))
    assert market_db.product_scraped(conn, "https://example.test/p")
    conn.close()


def test_parse_links_counts_duplicates_and_canonicalises():
    links = parse_links("""
https://www.cardmarket.com/en/Magic/Products/Singles/The-Hobbit/Wood-Elves
https://www.cardmarket.com/de/Magic/Products/Singles/Modern-Horizons-3/Nulldrifter
# a comment
https://www.cardmarket.com/en/Magic/Products/Singles/The-Hobbit/Wood-Elves?language=1
2x https://www.cardmarket.com/en/Magic/Cards/Gauntlets-of-Light/
""")
    base = "https://www.cardmarket.com/en/Magic"
    assert links == [
        WantedLink(f"{base}/Products/Singles/The-Hobbit/Wood-Elves", 2),
        WantedLink(f"{base}/Products/Singles/Modern-Horizons-3/Nulldrifter", 1),
        WantedLink(f"{base}/Cards/Gauntlets-of-Light", 2),
    ]
    assert [link.is_product for link in links] == [True, True, False]
    assert links[2].slug_name == "Gauntlets of Light"
    with pytest.raises(ValueError, match="line 1"):
        parse_links("Adarkar Wastes")


def test_parse_links_groups_alternative_printings():
    v1 = "https://www.cardmarket.com/en/Magic/Products/Singles/Mystical-Archive/Snakeskin-Veil-V1"
    v3 = "https://www.cardmarket.com/en/Magic/Products/Singles/Mystical-Archive/Snakeskin-Veil-V3"
    links = parse_links(f"4 {v1}|{v3}\n2 {v3}|{v1}\n")
    assert links == [WantedLink(v1, 6, (v3,))]
    assert links[0].key == "|".join(sorted((v1, v3)))


def test_split_wants_keeps_names_and_accumulates_exact_printing_links():
    nix = "https://www.cardmarket.com/en/Magic/Products/Singles/Future-Sight/Nix"
    names, links = split_wants([
        WantedCard("Lavinia, Azorius Renegade", 4),
        WantedCard("Nix", 2, f"{nix}?language=1"),
        WantedCard("Nix", 1, nix),
    ])
    assert names == [WantedCard("Lavinia, Azorius Renegade", 4)]
    assert links == [WantedLink(nix, 3)]


def test_split_wants_groups_printings_of_one_row():
    v1 = "https://www.cardmarket.com/en/Magic/Products/Singles/Mystical-Archive/Snakeskin-Veil-V1"
    v3 = "https://www.cardmarket.com/en/Magic/Products/Singles/Mystical-Archive/Snakeskin-Veil-V3"
    names, links = split_wants([
        WantedCard("Snakeskin Veil", 4, v1, (v3,)),
        WantedCard("Nix", 4),
        WantedCard("Snakeskin Veil", 2, f"{v3}|{v1}"),
    ])
    assert names == [WantedCard("Nix", 4)]
    assert links == [WantedLink(v1, 6, (v3,))]


def test_parse_product_header_splits_name_and_expansion():
    soup = BeautifulSoup(
        '<h1>Mutagenic Growth<span class="h4 text-muted"> New Phyrexia - Singles</span></h1>',
        "lxml")
    assert parse_product_header(soup) == ("Mutagenic Growth", "New Phyrexia")
    assert parse_product_header(BeautifulSoup("<h1>Gauntlets of Light</h1>", "lxml")) == (
        "Gauntlets of Light", None)


SOLITUDE_HTML = """
<div class="row">
  <a class="card galleryBox" href="/en/Magic/Products/Singles/Modern-Horizons-2/Solitude">
    <h2 class="card-title h3"><span class="expansion-symbol" aria-label="Modern Horizons 2"></span>
      Solitude</h2></a>
  <a class="card galleryBox" href="/en/Magic/Products/Singles/Modern-Horizons-2/Solitude-V2">
    <h2 class="card-title h3"><span class="expansion-symbol" aria-label="Modern Horizons 2"></span>
      Solitude (V.2)</h2></a>
  <a class="card galleryBox" href="/en/Magic/Products/Singles/Kamigawa-Neon-Dynasty/Tempered-in-Solitude">
    <h2 class="card-title h3"><span class="expansion-symbol" aria-label="Kamigawa: Neon Dynasty"></span>
      Tempered in Solitude</h2></a>
</div>
"""


def test_parse_expansions_needs_the_exact_card_name():
    products = parse_expansions(BeautifulSoup(SOLITUDE_HTML, "lxml"), "Solitude")
    assert [product.url.rsplit("/", 1)[-1] for product in products] == ["Solitude", "Solitude-V2"]
