from bs4 import BeautifulSoup

from mtg.deck.scrapers.cardmarket_precons import (
    CardmarketPreconstructedScraper,
    Expansion,
)


EXPANSION_HTML = """
<select id="idExpansion6abb8a4cabff2" name="idExpansion">
  <option value="0">All</option>
  <option value="1718" selected>Aether Revolt</option>
  <option value="108">Alara Reborn</option>
  <option value="1718">Aether Revolt duplicate</option>
</select>
"""


PRODUCT_HTML = """
<div class="row">
  <a class="card galleryBox" href="/en/Magic/Products/Preconstructed-Decks/Aether-Revolt-Ajani-Valiant-Protector-Planeswalker-Deck">
    <h2 class="card-title h3">
      <span class="expansion-symbol" aria-label="Aether Revolt"></span>
      Aether Revolt: "Ajani, Valiant Protector" Planeswalker Deck
    </h2>
    <p class="card-text text-muted">From <b>13,00 €</b></p>
  </a>
</div>
<div>Page 1 of 1</div>
"""


PAGINATION_HTML = """
<div>Page 7 of 10</div>
<a class="pagination-control" href="?site=6">Previous</a>
<a class="pagination-control" href="?site=8">Next</a>
"""


def test_discovers_all_non_all_expansions_without_duplicate_ids():
    soup = BeautifulSoup(EXPANSION_HTML, "lxml")
    result = CardmarketPreconstructedScraper.discover_expansions(soup)
    assert result == [Expansion("1718", "Aether Revolt"), Expansion("108", "Alara Reborn")]


def test_builds_cardmarket_filter_url():
    scraper = CardmarketPreconstructedScraper(delay=0)
    url = scraper.expansion_url(Expansion("1718", "Aether Revolt"), page=2)
    assert "idCategory=18" in url
    assert "idExpansion=1718" in url
    assert "onlyAvailable=on" in url
    assert "sortBy=date_asc" in url
    assert "perSite=30" in url
    assert "site=2" in url


def test_parses_available_product_name_price_and_url():
    scraper = CardmarketPreconstructedScraper(delay=0)
    expansion = Expansion("1718", "Aether Revolt")
    products = scraper.parse_products(
        BeautifulSoup(PRODUCT_HTML, "lxml"), expansion,
        source_url=scraper.expansion_url(expansion))
    assert len(products) == 1
    product = products[0]
    assert product.name == '"Ajani, Valiant Protector" Planeswalker Deck'
    assert product.display_name == 'Aether Revolt: "Ajani, Valiant Protector" Planeswalker Deck'
    assert product.price_from == "13,00 €"
    assert product.price_eur == 13.0
    assert product.url.endswith("Aether-Revolt-Ajani-Valiant-Protector-Planeswalker-Deck")


def test_reads_total_pages_and_next_page_link():
    soup = BeautifulSoup(PAGINATION_HTML, "lxml")
    assert CardmarketPreconstructedScraper._page_count(soup) == 10
    assert CardmarketPreconstructedScraper._next_page(soup, 7) == 8
