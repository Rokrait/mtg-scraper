from bs4 import BeautifulSoup

from mtg.deck.scrapers.cardmarket_user_offers import (
    CardmarketUserOffersScraper,
    WantedCard,
    normalize_card_name,
    parse_wants,
    parse_wants_json,
)

USER_URL = (
    "https://www.cardmarket.com/en/Magic/Users/cernyrytir/Offers/Singles"
    "?idLanguages=1&sortBy=price_asc&condition=5"
)

SELLER1_HTML = """
<div class="table-body">
  <div class="row no-gutters article-row" id="article1">
    <div class="col-sellerProductInfo">
      <a href="/en/Magic/Products/Singles/Vines-of-Vastwood">Vines of Vastwood</a>
    </div>
    <div class="col-seller">
      <span aria-label="Near Mint"></span>
      <span aria-label="English"></span>
    </div>
    <div class="col-offer">
      <div class="price-container"><span class="color-primary">1,99 €</span></div>
      <span class="badge">4</span>
    </div>
  </div>
  <div class="row no-gutters article-row" id="article2">
    <div class="col-sellerProductInfo">
      <a href="/en/Magic/Products/Singles/Vines-of-Vastwood-V2">Vines of Vastwood</a>
    </div>
    <div class="col-seller">
      <span data-bs-title="Good"></span>
      <span data-bs-title="English"></span>
    </div>
    <div class="col-offer">
      <div class="price-container"><span class="color-primary">7,49 €</span></div>
      <span class="badge">4</span>
    </div>
  </div>
</div>
<div>Page 1 of 1</div>
"""

SELLER2_HTML = """
<div class="table-body">
  <div class="row no-gutters article-row" id="article1">
    <div class="col-sellerProductInfo">
      <a href="/en/Magic/Products/Singles/Vines-of-Vastwood">Vines of Vastwood</a>
    </div>
    <div class="col-seller">
      <span aria-label="Near Mint"></span>
      <span aria-label="English"></span>
    </div>
    <div class="col-offer">
      <div class="price-container"><span class="color-primary">1,50 €</span></div>
      <span class="badge">2</span>
    </div>
  </div>
  <div class="row no-gutters article-row" id="article2">
    <div class="col-sellerProductInfo">
      <a href="/en/Magic/Products/Singles/Naturalize">Naturalize</a>
    </div>
    <div class="col-seller">
      <span aria-label="Near Mint"></span>
      <span aria-label="English"></span>
    </div>
    <div class="col-offer">
      <div class="price-container"><span class="color-primary">0,10 €</span></div>
      <span class="badge">4</span>
    </div>
  </div>
</div>
"""


def test_parse_wants_reads_quantities_and_ignores_noise():
    text = "3\tVines of Vastwood\n1\tNaturalize\n\t1\tArchon of Falling Stars\n\n# comment\n"
    assert parse_wants(text) == [
        WantedCard("Vines of Vastwood", 3),
        WantedCard("Naturalize", 1),
        WantedCard("Archon of Falling Stars", 1),
    ]


def test_parse_wants_defaults_to_one_without_quantity():
    assert parse_wants("Lightning Bolt") == [WantedCard("Lightning Bolt", 1)]


def test_parse_wants_reads_semicolon_rows_with_commas_and_optional_links():
    link = ("https://www.cardmarket.com/en/Magic/Products/Singles/"
            "The-Lord-of-the-Rings-Tales-of-Middle-earth/Boromir-Warden-of-the-Tower")
    text = (
        f"2;Boromir, Warden of the Tower;{link}\n"
        "1;Containment Priest\n"
        "4;Lavinia, Azorius Renegade\n"
        "4;Nix;\n"
    )
    assert parse_wants(text) == [
        WantedCard("Boromir, Warden of the Tower", 2, link),
        WantedCard("Containment Priest", 1),
        WantedCard("Lavinia, Azorius Renegade", 4),
        WantedCard("Nix", 4),
    ]


def test_parse_wants_rejects_extra_semicolon_fields():
    import pytest
    with pytest.raises(ValueError, match="line 1"):
        parse_wants("1;Nix;https://e.test/nix;extra")


def test_parse_wants_json_reads_alternative_printings():
    v1 = "https://www.cardmarket.com/en/Magic/Products/Singles/Mystical-Archive/Snakeskin-Veil-V1"
    v3 = "https://www.cardmarket.com/en/Magic/Products/Singles/Mystical-Archive/Snakeskin-Veil-V3"
    cards = parse_wants_json(f"""
    {{"cards": [
      {{"name": "Snakeskin Veil", "quantity": 4, "printings": ["{v1}", "{v3}"]}},
      {{"name": "Nix", "quantity": 4}},
      {{"name": "Roiling Vortex"}}
    ]}}
    """)
    assert cards == [
        WantedCard("Snakeskin Veil", 4, v1, (v3,)),
        WantedCard("Nix", 4),
        WantedCard("Roiling Vortex", 1),
    ]


def test_parse_wants_json_validates_quantity_and_printings():
    import pytest
    with pytest.raises(ValueError, match="quantity"):
        parse_wants_json('[{"name": "Nix", "quantity": 0}]')
    with pytest.raises(ValueError, match="printings"):
        parse_wants_json('[{"name": "Nix", "printings": [1]}]')
    with pytest.raises(ValueError, match="invalid JSON"):
        parse_wants_json("[")


def test_builds_search_url_from_pasted_filters():
    scraper = CardmarketUserOffersScraper(USER_URL, delay=0)
    url = scraper.offers_url(scraper.sellers[0], "Vines of Vastwood")
    assert "idLanguages=1" in url
    assert "condition=5" in url
    assert "sortBy=price_asc" in url
    assert "name=Vines+of+Vastwood" in url
    assert "site=" not in url
    page2 = scraper.offers_url(scraper.sellers[0], "Vines of Vastwood", page=2)
    assert page2.endswith("site=2")


def test_accepts_bare_username():
    scraper = CardmarketUserOffersScraper("cernyrytir", delay=0)
    assert scraper.sellers[0].user == "cernyrytir"
    assert scraper.sellers[0].base_url.endswith("/Users/cernyrytir/Offers/Singles")


def test_accepts_multiple_sellers():
    scraper = CardmarketUserOffersScraper([USER_URL, "someothershop"], delay=0)
    assert [seller.user for seller in scraper.sellers] == ["cernyrytir", "someothershop"]
    assert scraper.filters["idLanguages"] == ["1"]


def test_parses_offer_rows_with_condition_language_and_quantity():
    offers = CardmarketUserOffersScraper.parse_offers(
        BeautifulSoup(SELLER1_HTML, "lxml"),
        source_url="https://www.cardmarket.com",
        query_key="Vines of Vastwood",
        seller="cernyrytir")
    assert len(offers) == 2
    first = offers[0]
    assert first.name == "Vines of Vastwood"
    assert first.condition == "NM"
    assert first.language == "English"
    assert first.price_eur == 1.99
    assert first.quantity == 4
    assert first.name_match is True
    assert first.seller == "cernyrytir"
    assert offers[1].condition == "GD"
    assert offers[1].price_eur == 7.49


def test_seller_summary_reports_copies_and_cheapest_total():
    scraper = CardmarketUserOffersScraper(USER_URL, delay=0)
    seller = scraper.sellers[0]
    wanted = WantedCard("Vines of Vastwood", 3)
    offers = scraper.parse_offers(
        BeautifulSoup(SELLER1_HTML, "lxml"), query_key="Vines of Vastwood", seller=seller.user)
    summary = scraper.seller_summary(wanted, seller, offers)
    assert summary["available_copies"] == 8
    assert summary["enough"] is True
    assert summary["cheapest_unit_eur"] == 1.99
    assert summary["cheapest_total_eur"] == 5.97
    assert summary["covered_copies"] == 3


def test_card_result_prefers_a_seller_that_covers_the_quantity():
    scraper = CardmarketUserOffersScraper([USER_URL, "seller2"], delay=0)
    seller1, seller2 = scraper.sellers
    wanted = WantedCard("Vines of Vastwood", 3)
    sum1 = scraper.seller_summary(
        wanted, seller1,
        scraper.parse_offers(BeautifulSoup(SELLER1_HTML, "lxml"),
                             query_key=wanted.name, seller=seller1.user))
    sum2 = scraper.seller_summary(
        wanted, seller2,
        scraper.parse_offers(BeautifulSoup(SELLER2_HTML, "lxml"),
                             query_key=wanted.name, seller=seller2.user))
    card = scraper._card_result(wanted, [sum1, sum2])
    # seller2 is cheaper per copy but only has 2, so seller1 (enough for 3) wins.
    assert card["best_seller"] == seller1.user
    assert card["best_total_eur"] == 5.97
    assert card["available"] is True
    assert card["missing_copies"] == 0


def test_build_plan_groups_cards_by_seller():
    scraper = CardmarketUserOffersScraper([USER_URL, "seller2"], delay=0)
    seller1, seller2 = scraper.sellers

    vines = WantedCard("Vines of Vastwood", 3)
    vines1 = scraper.seller_summary(
        vines, seller1,
        scraper.parse_offers(BeautifulSoup(SELLER1_HTML, "lxml"),
                             query_key=vines.name, seller=seller1.user))
    vines2 = scraper.seller_summary(
        vines, seller2,
        scraper.parse_offers(BeautifulSoup(SELLER2_HTML, "lxml"),
                             query_key=vines.name, seller=seller2.user))

    naturalize = WantedCard("Naturalize", 1)
    nat1 = scraper.seller_summary(naturalize, seller1, [])
    nat2 = scraper.seller_summary(
        naturalize, seller2,
        scraper.parse_offers(BeautifulSoup(SELLER2_HTML, "lxml"),
                             query_key=naturalize.name, seller=seller2.user))

    cards = [
        scraper._card_result(vines, [vines1, vines2]),
        scraper._card_result(naturalize, [nat1, nat2]),
    ]
    plan = scraper.build_plan(cards)
    by_seller = {entry["seller"]: entry for entry in plan["sellers"]}
    assert by_seller[seller1.user]["total_eur"] == 5.97
    assert by_seller[seller2.user]["total_eur"] == 0.10
    assert plan["total_eur"] == 6.07
    assert plan["cards_covered"] == 2
    assert plan["cards_missing"] == 0


def test_normalize_card_name_ignores_case_and_punctuation():
    assert normalize_card_name("Vines of Vastwood") == normalize_card_name("vines  of vastwood!")


NAME_WORD_HTML = """
<div class="article-row">
  <div class="col-sellerProductInfo">
    <a href="/en/Magic/Products/Singles/Good-Fortune" title="Good Fortune">Good Fortune</a>
  </div>
  <div class="col-offer">
    <div class="price-container"><span class="color-primary">0,10 €</span></div>
    <span class="badge">2</span>
  </div>
</div>
"""


def test_card_name_word_is_not_mistaken_for_a_condition():
    offers = CardmarketUserOffersScraper.parse_offers(
        BeautifulSoup(NAME_WORD_HTML, "lxml"), query_key="Good Fortune")
    assert len(offers) == 1
    assert offers[0].condition is None
    assert offers[0].quantity == 2
