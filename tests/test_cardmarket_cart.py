from bs4 import BeautifulSoup

from mtg.deck.scrapers.cardmarket_cart import (
    CartShipment,
    OfferRow,
    PlannedArticle,
    match_row,
    parse_cart,
    parse_offer_rows,
    planned_articles,
)

ROW_HTML = """
<div id="articleRow2181242679" class="row g-0 article-row">
  <div class="col-seller"><a href="/en/Magic/Users/stepalive">stepalive</a></div>
  <div class="col-offer">
    <div class="price-container"><span class="color-primary">0,99 €</span></div>
    <div class="amount-container"><span class="item-count">3</span></div>
    <select class="form-select amount" id="amount2181242679" name="amount[2181242679]">
      <option value="1">1</option><option value="2">2</option><option value="3">3</option>
    </select>
  </div>
</div>
"""


def _article(seller="A", price=1.0, quantity=1, article_id=None):
    return PlannedArticle(seller, "Card", "https://example.test/p", quantity, price, article_id)


def test_parse_offer_rows():
    rows = parse_offer_rows(BeautifulSoup(ROW_HTML, "lxml"))
    assert rows == [OfferRow(2181242679, "stepalive", 0.99, 3)]


def test_match_prefers_the_planned_article_id():
    rows = [OfferRow(1, "A", 1.0, 1), OfferRow(2, "A", 1.2, 1)]
    row, status = match_row(rows, _article(price=1.0, article_id=2), set())
    assert (row.article_id, status) == (2, "ok")


def test_match_falls_back_to_closest_price_of_the_seller():
    rows = [OfferRow(1, "B", 0.5, 4), OfferRow(2, "A", 1.3, 1), OfferRow(3, "A", 1.05, 1)]
    row, status = match_row(rows, _article(price=1.0), set())
    assert (row.article_id, status) == (3, "ok")


def test_match_rejects_a_price_increase_beyond_the_limit():
    rows = [OfferRow(1, "A", 1.5, 1)]
    row, status = match_row(rows, _article(price=1.0), set(), max_price_increase=0.10)
    assert (row.article_id, status) == (1, "price_up")


def test_match_reports_missing_and_skips_used_rows():
    rows = [OfferRow(1, "A", 1.0, 1)]
    assert match_row(rows, _article(seller="Z"), set())[1] == "missing"
    assert match_row(rows, _article(), {1})[1] == "missing"


def test_planned_articles_flattens_the_plan():
    plan = {"sellers": [{"seller": "A", "items": [{
        "card": "Card", "url": "u", "quantity": 2, "unit_price_eur": 0.5, "article_id": 7}]}]}
    assert planned_articles(plan) == [PlannedArticle("A", "Card", "u", 2, 0.5, 7)]


GREY_ROWS_HTML = """
<div id="articleRow1" class="row g-0 article-row">
  <div class="col-seller"><a href="/en/Magic/Users/hefaistos">hefaistos</a></div>
  <div class="col-offer">
    <div class="price-container"><span class="color-primary">0,02 €</span></div>
    <div class="amount-container"><span class="item-count">1</span></div>
    <div class="actions-container"><a class="btn btn-sm btn-grey" role="button"
      aria-label="You cannot buy the offered item, because the seller does not ship to your country."></a></div>
  </div>
</div>
<div id="articleRow2" class="row g-0 article-row">
  <div class="col-seller"><a href="/en/Magic/Users/HELIX">HELIX</a></div>
  <div class="col-offer">
    <div class="price-container"><span class="color-primary">0,18 €</span></div>
    <div class="amount-container"><span class="item-count">1</span></div>
    <div class="actions-container"><form><button type="submit"></button></form></div>
  </div>
</div>
"""


def test_greyed_out_rows_are_unbuyable():
    rows = parse_offer_rows(BeautifulSoup(GREY_ROWS_HTML, "lxml"))
    assert [(row.seller, row.buyable) for row in rows] == [("hefaistos", False), ("HELIX", True)]
    assert match_row(rows, _article(seller="hefaistos", price=0.02), set()) == (None, "unbuyable")
    assert match_row(rows, _article(seller="HELIX", price=0.18), set())[1] == "ok"


CART_HTML = """
<main><div id="shipments-col">
<section id="seller620809" class="shipment-block card">
  <h2><span class="seller-info"><span class="seller-name d-flex">
    <span aria-label="Item location: Germany" class="icon"></span>
    <span><a href="/en/Magic/Users/HELIXCARDSTORE">HELIXCARDSTORE</a></span>
  </span></span></h2>
  <form data-ajax-action="ShoppingCart_RemoveSeller"><button type="submit">Remove</button></form>
  <div class="summary" data-article-count="2" data-item-value="0.36"
       data-shipping-price="1.25" data-total-price="1.61">
    <span class="shipping-price">1,25 €</span></div>
  <form name="shippingMethodForm1"><select name="idShippingMethod">
    <option selected="selected" value="1">Letter (1,25 €)</option>
    <option value="2">Tracked Letter (3,95 €)</option></select></form>
  <div class="d-lg-none"><div class="summary" data-article-count="2" data-item-value="0.36"
       data-shipping-price="1.25" data-total-price="1.61"></div></div>
</section>
</div></main>
"""


def test_parse_cart_reads_one_shipment_per_seller():
    assert parse_cart(BeautifulSoup(CART_HTML, "lxml")) == [CartShipment(
        seller="HELIXCARDSTORE", seller_country="Germany", article_count=2,
        articles_value_eur=0.36, shipping_eur=1.25, shipping_method="Letter",
        total_eur=1.61, shipping_options=(("Letter", 1.25), ("Tracked Letter", 3.95)))]


def test_substitutes_prefer_cart_sellers_and_respect_limits():
    from mtg.deck.scrapers.cardmarket_cart import pick_substitutes
    rows = [OfferRow(1, "planned", 1.0, 0), OfferRow(2, "new", 1.0, 5),
            OfferRow(3, "incart", 1.4, 5), OfferRow(4, "dear", 9.0, 5),
            OfferRow(5, "blocked", 0.5, 5, buyable=False)]
    article = _article(seller="planned", price=1.0, quantity=2)
    picks = pick_substitutes(rows, article, 2, set(), {"planned", "incart"}, {"incart": 3.0},
                             new_seller_cost=1.5)
    # incart costs 1.40 vs new 1.00 + 1.50 shipping
    assert [(row.seller, copies) for row, copies in picks] == [("incart", 2)]
    # an order of 24.00 has room for no copy at 1.40 without going tracked
    picks = pick_substitutes(rows, article, 2, set(), {"planned", "incart"}, {"incart": 24.0},
                             new_seller_cost=1.5)
    assert [(row.seller, copies) for row, copies in picks] == [("new", 2)]


def test_parse_cart_lines_dedupes_desktop_and_mobile_rows():
    from mtg.deck.scrapers.cardmarket_cart import CartLine, parse_cart_lines
    row = ('<tr data-article-id="376108610" data-amount="2" data-price="0.03" '
           'data-name="Naturalize" data-expansion-name="Core 2019"><td class="name">'
           '<a href="/en/Magic/Products/Singles/Core-2019/Naturalize">Naturalize</a></td></tr>')
    html = CART_HTML.replace('<div class="d-lg-none">', f"<table>{row}</table><div class=\"d-lg-none\"><table>{row}</table>")
    assert parse_cart_lines(BeautifulSoup(html, "lxml")) == [CartLine(
        seller="HELIXCARDSTORE", article_id=376108610, card="Naturalize",
        expansion="Core 2019",
        url="https://www.cardmarket.com/en/Magic/Products/Singles/Core-2019/Naturalize",
        amount=2, price=0.03)]
