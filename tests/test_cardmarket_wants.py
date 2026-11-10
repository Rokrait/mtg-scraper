from bs4 import BeautifulSoup

from mtg.deck.scrapers.cardmarket_wants import (
    CardmarketWantsScraper,
    WantedEntry,
    WantsList,
    decklist_text,
    parse_wants_lists,
    parse_wants_table,
)

WANTS_HTML = """
<table id="WantsListTable">
  <tbody>
    <tr role="row">
      <td class="name"><a href="/en/Magic/Products/Singles/New-Card">New Card</a></td>
      <td class="expansion">Some Set</td>
      <td data-amount="3">3</td>
    </tr>
    <tr role="row">
      <td class="name"><a href="/en/Magic/Products/Singles/Another">Another</a></td>
      <td data-amount="1">1</td>
    </tr>
  </tbody>
</table>
"""

NAME_PREFIX_HTML = """
<table id="WantsListTable">
  <tbody>
    <tr role="row"><td class="name">4 Some Card</td></tr>
  </tbody>
</table>
"""


def test_parses_wants_table_name_and_amount():
    entries = parse_wants_table(BeautifulSoup(WANTS_HTML, "lxml"))
    assert entries[0] == WantedEntry("New Card", 3, ("Some Set",))
    assert entries[1] == WantedEntry("Another", 1, ())


MULTI_EXPANSION_HTML = """
<table id="WantsListTable"><tbody>
  <tr><td class="name"><a href="/en/Magic/Products/Singles/X/Three-Steps-Ahead">Three Steps Ahead</a></td>
    <td class="expansion">Outlaws of Thunder Junction<br>Outlaws of Thunder Junction: Extras<br>
      Outlaws of Thunder Junction: Promos Version 1</td>
    <td data-amount="4">4</td></tr>
  <tr><td class="name"><a href="/en/Magic/Products/Singles/Y/Nix">Nix</a></td>
    <td class="expansion">Any</td><td data-amount="4">4</td></tr>
  <tr><td class="name"><a href="/en/Magic/Products/Singles/Z/Boltfire">Boltfire</a></td>
    <td><span class="expansion"><span>Masters 25</span><span>Time Spiral</span></span></td>
    <td data-amount="1">1</td></tr>
</tbody></table>
"""


def test_keeps_several_expansions_of_one_want_apart():
    entries = parse_wants_table(BeautifulSoup(MULTI_EXPANSION_HTML, "lxml"))
    assert entries[0] == WantedEntry("Three Steps Ahead", 4, (
        "Outlaws of Thunder Junction",
        "Outlaws of Thunder Junction: Extras",
        "Outlaws of Thunder Junction: Promos Version 1"))
    assert entries[1] == WantedEntry("Nix", 4, ())  # "Any" means no restriction
    assert entries[2].expansions == ("Masters 25", "Time Spiral")


def test_falls_back_to_amount_in_name_cell():
    entries = parse_wants_table(BeautifulSoup(NAME_PREFIX_HTML, "lxml"))
    assert entries == [WantedEntry("Some Card", 4, ())]


def test_returns_empty_without_the_table():
    assert parse_wants_table(BeautifulSoup("<div>login</div>", "lxml")) == []


OVERVIEW_HTML = """
<div class="row">
  <div class="article-teaser-portrait">
    <div class="card-body">
      <h3 class="card-title">new</h3>
      <a href="/en/Magic/Wants/25798845" class="card-link-img-top"><img src="x.jpg"></a>
      <h4 class="card-subtitle py-3">75&nbsp;Wants (170&nbsp;Cards)</h4>
      <a href="/en/Magic/Wants/25798845" role="button">View / Edit List</a>
      <a href="/en/Magic/Wants/ShoppingWizard?idWantsList=25798845" role="button">Shopping Wizard</a>
    </div>
  </div>
  <div class="article-teaser-portrait">
    <div class="card-body">
      <h3 class="card-title">ebay</h3>
      <a href="/en/Magic/Wants/25596442" class="card-link-img-top"><img src="y.jpg"></a>
      <h4 class="card-subtitle py-3">27&nbsp;Wants (75&nbsp;Cards)</h4>
    </div>
  </div>
</div>
"""


def test_parses_wants_lists_from_overview():
    lists = parse_wants_lists(
        BeautifulSoup(OVERVIEW_HTML, "lxml"), "https://www.cardmarket.com/en/Magic/Wants")
    assert lists == [
        WantsList("new", "25798845",
                  "https://www.cardmarket.com/en/Magic/Wants/25798845", 75, 170),
        WantsList("ebay", "25596442",
                  "https://www.cardmarket.com/en/Magic/Wants/25596442", 27, 75),
    ]


def test_parses_wants_table_from_section():
    html = "<section id='WantsListTable'><table><tbody>" \
           "<tr><td class='amount' data-amount='2'>2</td>" \
           "<td class='name'><a href='/en/Magic/Cards/Adarkar-Wastes'>Adarkar Wastes</a></td>" \
           "</tr></tbody></table></section>"
    entries = parse_wants_table(BeautifulSoup(html, "lxml"))
    assert entries == [WantedEntry("Adarkar Wastes", 2, ())]


def test_decklist_text_is_sorted_and_space_separated():
    entries = [
        WantedEntry("Veil of Summer", 4),
        WantedEntry("Blossoming Defense", 4),
        WantedEntry("Dryad Arbor", 1),
    ]
    assert decklist_text(entries) == (
        "4 Blossoming Defense\n1 Dryad Arbor\n4 Veil of Summer\n")


def test_wants_url_adds_filters_and_page():
    scraper = CardmarketWantsScraper("https://www.cardmarket.com/en/Magic/Wants?foo=bar", delay=0)
    url = scraper.wants_url()
    assert url == "https://www.cardmarket.com/en/Magic/Wants?foo=bar"
    page2 = scraper.wants_url(page=2)
    assert "site=2" in page2


def test_wants_url_includes_name_filter():
    scraper = CardmarketWantsScraper(
        "https://www.cardmarket.com/en/Magic/Wants", filters={"name": "new"}, delay=0)
    assert scraper.wants_url().endswith("?name=new")
