import json
import sqlite3

from mtg.deck.scrapers.cardmarket_shopping import Product, parse_links
from mtg.deck.scrapers.cardmarket_user_offers import parse_wants_json
from mtg.deck.scrapers.cardmarket_wants import WantedEntry
from mtg.deck.scrapers.cardmarket_wants_export import (
    build_wants_json,
    database_lookup,
    match_expansion,
    resolve_entry,
)

BASE = "https://www.cardmarket.com/en/Magic/Products/Singles"
THREE_STEPS = [
    Product("Three Steps Ahead", "Outlaws of Thunder Junction", f"{BASE}/Outlaws-of-Thunder-Junction/Three-Steps-Ahead"),
    Product("Three Steps Ahead", "Outlaws of Thunder Junction: Extras", f"{BASE}/Outlaws-of-Thunder-Junction-Extras/Three-Steps-Ahead"),
    Product("Three Steps Ahead", "Outlaws of Thunder Junction: Promos", f"{BASE}/Outlaws-of-Thunder-Junction-Promos/Three-Steps-Ahead-V1"),
    Product("Three Steps Ahead", "Outlaws of Thunder Junction: Promos", f"{BASE}/Outlaws-of-Thunder-Junction-Promos/Three-Steps-Ahead-V2"),
    Product("Three Steps Ahead", "Marvel Source Material Cards", f"{BASE}/Marvel-Source-Material-Cards/Three-Steps-Ahead"),
]


def test_plain_expansion_matches_only_that_expansion():
    urls = [p.url for p in match_expansion("Outlaws of Thunder Junction", THREE_STEPS)]
    assert urls == [f"{BASE}/Outlaws-of-Thunder-Junction/Three-Steps-Ahead"]


def test_version_maps_to_the_v_suffix_of_the_expansion():
    urls = [p.url for p in match_expansion("Outlaws of Thunder Junction: Promos Version 2", THREE_STEPS)]
    assert urls == [f"{BASE}/Outlaws-of-Thunder-Junction-Promos/Three-Steps-Ahead-V2"]


def test_expansion_without_version_takes_every_version():
    assert len(match_expansion("Outlaws of Thunder Junction: Promos", THREE_STEPS)) == 2


def test_unknown_expansion_matches_nothing():
    assert match_expansion("Masters 25", THREE_STEPS) == []
    assert match_expansion("Outlaws of Thunder Junction: Promos Version 9", THREE_STEPS) == []


def test_resolve_entry_collects_links_and_reports_missing():
    entry = WantedEntry("Three Steps Ahead", 4, (
        "Outlaws of Thunder Junction", "Outlaws of Thunder Junction: Promos Version 1", "Masters 25"))
    urls, missing = resolve_entry(entry, [lambda _name: THREE_STEPS])
    assert urls == [
        f"{BASE}/Outlaws-of-Thunder-Junction/Three-Steps-Ahead",
        f"{BASE}/Outlaws-of-Thunder-Junction-Promos/Three-Steps-Ahead-V1"]
    assert missing == ["Masters 25"]


def test_later_lookup_is_only_used_for_what_the_first_one_misses():
    calls = []

    def live(name):
        calls.append(name)
        return [Product("Pendelhaven", "Masters 25", f"{BASE}/Masters-25/Pendelhaven")]

    entry = WantedEntry("Three Steps Ahead", 4, ("Outlaws of Thunder Junction", "Masters 25"))
    urls, missing = resolve_entry(entry, [lambda _name: THREE_STEPS, live])
    assert missing == [] and len(urls) == 2 and calls == ["Three Steps Ahead"]
    resolve_entry(WantedEntry("Three Steps Ahead", 4, ("Outlaws of Thunder Junction",)), [lambda _n: THREE_STEPS, live])
    assert calls == ["Three Steps Ahead"]  # fully answered by the first lookup


def _list(cards):
    return {"name": "new", "id": "1", "url": "u", "cards": cards}


def test_build_wants_json_is_readable_by_the_buying_workflow():
    wants = _list([
        {"name": "Nix", "quantity": 4, "expansions": []},
        {"name": "Three Steps Ahead", "quantity": 4, "expansions": [
            "Outlaws of Thunder Junction", "Outlaws of Thunder Junction: Promos Version 2"]},
    ])
    out = build_wants_json(wants, [lambda _name: THREE_STEPS])
    assert out["unresolved"] == []
    assert out["cards"][0] == {"name": "Nix", "quantity": 4}  # Any: no printings
    cards = parse_wants_json(json.dumps(out))
    steps = next(card for card in cards if card.name == "Three Steps Ahead")
    assert steps.quantity == 4
    assert len(steps.links) == 2  # four copies in any mix of the two printings
    assert parse_links("\n".join(f"4 {'|'.join(steps.links)}" for _ in [0]))[0].alternatives


def test_unresolvable_restricted_want_is_never_exported_as_any_printing():
    wants = _list([{"name": "Pendelhaven", "quantity": 4, "expansions": ["Masters 25"]}])
    out = build_wants_json(wants, [lambda _name: []])
    assert out["cards"] == []
    assert out["unresolved"] == [
        {"name": "Pendelhaven", "quantity": 4, "expansions": ["Masters 25"], "missing": ["Masters 25"]}]


def test_partly_resolved_want_keeps_what_it_found_and_lists_the_rest():
    wants = _list([{"name": "Three Steps Ahead", "quantity": 4,
                    "expansions": ["Outlaws of Thunder Junction", "Masters 25"]}])
    card = build_wants_json(wants, [lambda _name: THREE_STEPS])["cards"][0]
    assert len(card["printings"]) == 1 and card["missing"] == ["Masters 25"]


def test_database_lookup_reads_products_of_the_card(tmp_path):
    db = tmp_path / "offers.db"
    connection = sqlite3.connect(db)
    connection.execute("CREATE TABLE products (card_name TEXT, expansion TEXT, url TEXT)")
    connection.executemany("INSERT INTO products VALUES (?, ?, ?)", [
        (p.card_name, p.expansion, p.url) for p in THREE_STEPS]
        + [("Three Steps Ahead Deluxe", "Other", f"{BASE}/Other/X")])
    connection.commit()
    connection.close()
    assert database_lookup(db)("Three Steps Ahead") == THREE_STEPS
    assert database_lookup(tmp_path / "missing.db")("Anything") == []
