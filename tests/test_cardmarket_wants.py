from bs4 import BeautifulSoup

from mtg.deck.scrapers.cardmarket_wants import (
    CardmarketWantsScraper,
    WantedEntry,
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
    assert entries[0] == WantedEntry("New Card", 3, "Some Set")
    assert entries[1] == WantedEntry("Another", 1, None)


def test_falls_back_to_amount_in_name_cell():
    entries = parse_wants_table(BeautifulSoup(NAME_PREFIX_HTML, "lxml"))
    assert entries == [WantedEntry("Some Card", 4, None)]


def test_returns_empty_without_the_table():
    assert parse_wants_table(BeautifulSoup("<div>login</div>", "lxml")) == []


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
