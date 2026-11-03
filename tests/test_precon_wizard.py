"""Shopping Wizard with preconstructed-deck links (export/precon-all.csv)."""
import pytest

from mtg.deck import market_db
from mtg.deck.market_wizard import ShoppingWizard, load_link_wants
from mtg.deck.scrapers.cardmarket_shopping import (
    CardmarketShoppingScraper,
    SinglesOffer,
    canonical_link,
    parse_links,
    parse_product_header,
    split_wants,
)
from mtg.deck.scrapers.cardmarket_user_offers import parse_wants

from bs4 import BeautifulSoup

import importlib.util
from pathlib import Path

ENDURING = ("https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks/"
            "Commander-Masters-Enduring-Enchantments-Commander-Deck")
VIRTUE = ("https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks/"
          "Commander-Wilds-of-Eldraine-Virtue-and-Valor-Commander-Deck")
CSV = f"1;Enduring Enchantments;{ENDURING}?language=1\n1;Virtue and Valor;{VIRTUE}?language=1\n"


def _picker():
    path = Path(__file__).resolve().parent.parent / "scripts" / "pick_precons.py"
    spec = importlib.util.spec_from_file_location("pick_precons", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_precon_link_is_an_exact_product_and_drops_the_query():
    assert canonical_link(ENDURING + "?language=1") == ENDURING
    names, links = split_wants(parse_wants(CSV))
    assert names == []
    assert [link.url for link in links] == [ENDURING, VIRTUE]
    assert all(link.is_product for link in links)
    assert parse_links(ENDURING + "\n" + ENDURING)[0].quantity == 2


def test_precon_header_strips_category_from_expansion():
    soup = BeautifulSoup(
        "<h1>Enduring Enchantments<span> Commander Masters - Preconstructed Decks</span></h1>",
        "lxml")
    assert parse_product_header(soup) == ("Enduring Enchantments", "Commander Masters")


def test_offers_url_has_no_condition_filter_for_decks_only():
    scraper = CardmarketShoppingScraper()
    deck = scraper.offers_url(ENDURING + "?language=1")
    assert "minCondition" not in deck and deck.count("language=") == 1
    assert deck.startswith(ENDURING + "?sellerCountry=")
    single = scraper.offers_url(
        "https://www.cardmarket.com/en/Magic/Products/Singles/Ninth-Edition/Adarkar-Wastes")
    assert "minCondition=4" in single


def test_wizard_prices_decks_across_sellers(tmp_path):
    conn = market_db.connect(tmp_path / "offers.db")

    def save(name, url, offers):
        card_id = market_db.upsert_card(conn, name, name.lower())
        market_db.save_offers(
            conn, card_id=card_id, card_name=name, expansion="Precons", url=url,
            offers=[SinglesOffer(seller, "Germany", "Good", None, None, language, 1,
                                 f"{price}", price, buyable=True)
                    for seller, price, language in offers])

    # A has both decks; B is cheaper for Enduring but only ships that one.
    # The deck page shows no language icon for A's Virtue offer (None).
    save("Enduring Enchantments", ENDURING, [("A", 50.0, "English"), ("B", 48.0, "English")])
    save("Virtue and Valor", VIRTUE, [("A", 40.0, None), ("C", 60.0, "German")])

    links = parse_links(f"{ENDURING}\n{VIRTUE}")
    demand, offers, names = load_link_wants(conn, links)
    plan = ShoppingWizard(demand, offers, names, shipping=3.0).solve()
    assert plan.uncovered == {}
    # one seller (A): 90 + 3 beats B + A (88 + 6) or any other mix
    assert [order.seller for order in plan.sellers] == ["A"]
    assert plan.grand_total == pytest.approx(93.0)


def test_pick_precons_filters_by_name_and_copies(tmp_path):
    picker = _picker()
    source = tmp_path / "all.csv"
    source.write_text(CSV, encoding="utf-8")
    rows = picker.read_rows(source)
    assert [row[1] for row in picker.pick(rows, ["virtue"])] == ["Virtue and Valor"]
    assert picker.pick(rows, ["Enduring Enchantments=2"])[0][0] == 2
    with pytest.raises(SystemExit):
        picker.pick(rows, ["nothing"])
    out = tmp_path / "pick.csv"
    assert picker.main(["--source", str(source), "--output", str(out),
                        "--deck", "enduring"]) == 0
    assert out.read_text(encoding="utf-8") == f"1;Enduring Enchantments;{ENDURING}?language=1\n"
    names, links = split_wants(parse_wants(out.read_text(encoding="utf-8")))
    assert [link.url for link in links] == [ENDURING]


def test_basic_land_name_rows_are_skipped_but_linked_basics_kept():
    from mtg.deck.scrapers.cardmarket_shopping import is_basic_land
    assert is_basic_land("Forest") and is_basic_land("Snow-Covered Island")
    assert not is_basic_land("Forest Bear")
    link = "https://www.cardmarket.com/en/Magic/Products/Singles/Zendikar/Forest-V1"
    names, links = split_wants(parse_wants(f"16 Forest\n2 Plains\n1 Sol Ring\n1;Forest;{link}\n"))
    assert [card.name for card in names] == ["Sol Ring"]
    assert [item.url for item in links] == [link]
    names, _ = split_wants(parse_wants("3 Plains"), skip_basic_lands=False)
    assert [card.name for card in names] == ["Plains"]


def test_estimate_option_keeps_two_weeks_of_scrapes():
    from datetime import timedelta
    path = Path(__file__).resolve().parent.parent / "scripts" / "scrape_cardmarket_offers.py"
    spec = importlib.util.spec_from_file_location("scrape_offers", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    parse = module._build_parser().parse_args
    assert module._max_age(parse([])) == timedelta(hours=12)
    assert module._max_age(parse(["--estimate"])) == timedelta(days=14)
    assert module._max_age(parse(["--estimate", "--max-age-hours", "1"])) == timedelta(hours=1)
    assert parse([]).max_expansions == 5
