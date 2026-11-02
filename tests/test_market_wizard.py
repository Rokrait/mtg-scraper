from dataclasses import replace

from mtg.deck import market_db
from mtg.deck.market_wizard import (
    OfferView, ShippingRate, ShoppingWizard, load_demand, load_link_wants, load_offers)
from mtg.deck.scrapers.cardmarket_shopping import SinglesOffer, parse_links


def _best(offers, demand, shipping=3.0):
    return ShoppingWizard(demand, offers, {}, shipping=shipping).solve()


def test_consolidates_when_shipping_dominates():
    # Buying both cards from A costs 5 EUR; splitting for cheaper prices costs
    # (0.1 + 3) + (0.1 + 3) = 6.2, so the wizard keeps the single seller.
    offers = {
        "c1": [OfferView("A", 1.0, 10), OfferView("B", 0.1, 10)],
        "c2": [OfferView("A", 1.0, 10), OfferView("C", 0.1, 10)],
    }
    plan = _best(offers, {"c1": 1, "c2": 1}, shipping=3.0)
    assert [order.seller for order in plan.sellers] == ["A"]
    assert plan.grand_total == 5.0


def test_splits_when_prices_dominate():
    # Here A is far too expensive, so two cheap sellers beat it despite shipping.
    offers = {
        "c1": [OfferView("A", 10.0, 10), OfferView("B", 0.5, 10)],
        "c2": [OfferView("A", 10.0, 10), OfferView("C", 0.5, 10)],
    }
    plan = _best(offers, {"c1": 1, "c2": 1}, shipping=3.0)
    assert sorted(order.seller for order in plan.sellers) == ["B", "C"]
    assert plan.grand_total == 7.0


def test_splits_a_card_across_sellers_when_stock_is_short():
    offers = {"c": [OfferView("A", 1.0, 2), OfferView("B", 1.1, 2)]}
    plan = _best(offers, {"c": 4}, shipping=3.0)
    assert sorted(order.seller for order in plan.sellers) == ["A", "B"]
    assert plan.grand_total == 2 + 2.2 + 6
    assert plan.uncovered == {}


def test_reports_uncovered_when_stock_is_missing():
    plan = _best({"c": [OfferView("A", 1.0, 2)]}, {"c": 5}, shipping=3.0)
    assert plan.uncovered == {"c": 3}


def test_free_shipping_picks_the_cheapest_per_card():
    offers = {
        "c1": [OfferView("A", 1.0, 10), OfferView("B", 0.1, 10)],
        "c2": [OfferView("A", 1.0, 10), OfferView("C", 0.1, 10)],
    }
    plan = _best(offers, {"c1": 1, "c2": 1}, shipping=0.0)
    assert sorted(order.seller for order in plan.sellers) == ["B", "C"]
    assert plan.grand_total == 0.2


def test_load_demand_normalizes_and_sums():
    demand, names = load_demand("2 Adarkar Wastes\n1 adarkar  wastes\n# comment\n")
    assert demand == {"adarkar wastes": 3}
    assert names["adarkar wastes"] == "Adarkar Wastes"


def test_perturbation_escapes_the_big_shop_trap():
    # Greedy opens A first (it covers everything) and no single add, remove or
    # swap improves on A alone (7.0); dropping A and rebuilding finds B + C.
    offers = {
        "c1": [OfferView("A", 1.0, 1), OfferView("B", 0.1, 1)],
        "c2": [OfferView("A", 1.0, 1), OfferView("B", 0.1, 1)],
        "c3": [OfferView("A", 1.0, 1), OfferView("C", 0.1, 1)],
        "c4": [OfferView("A", 1.0, 1), OfferView("C", 0.1, 1)],
    }
    plan = _best(offers, {"c1": 1, "c2": 1, "c3": 1, "c4": 1}, shipping=3.0)
    assert sorted(order.seller for order in plan.sellers) == ["B", "C"]
    assert plan.grand_total == 6.4


def test_swap_replaces_a_seller_in_one_move():
    # From {A, B}: dropping B leaves c3 uncovered and adding C costs another
    # shipping fee, but swapping B for C covers the same cards more cheaply.
    offers = {
        "c1": [OfferView("A", 0.5, 1)],
        "c2": [OfferView("A", 2.0, 1), OfferView("C", 0.1, 1), OfferView("B", 0.2, 1)],
        "c3": [OfferView("B", 0.2, 1), OfferView("C", 0.15, 1)],
    }
    wizard = ShoppingWizard({"c1": 1, "c2": 1, "c3": 1}, offers, {}, shipping=3.0, iterations=0)
    sellers, total = wizard._local_search({"A", "B"})
    assert sellers == {"A", "C"}
    assert round(total, 2) == round(0.5 + 0.1 + 0.15 + 6.0, 2)


def _offer(seller, price, language):
    return SinglesOffer(
        seller=seller, seller_country="Germany", seller_reputation="Outstanding",
        condition="NM", condition_text="Near Mint", language=language, quantity=1,
        price_eur=price, price_text=f"{price} EUR")


def test_load_offers_reads_the_latest_snapshot_in_wanted_languages(tmp_path):
    conn = market_db.connect(tmp_path / "offers.db")
    card_id = market_db.upsert_card(conn, "Snakeskin Veil", "snakeskin veil")
    market_db.save_offers(
        conn, card_id=card_id, card_name="Snakeskin Veil", expansion="Mystical Archive",
        url="https://example.test/jp", offers=[_offer("JP", 0.02, "Japanese")])
    market_db.save_offers(
        conn, card_id=card_id, card_name="Snakeskin Veil", expansion="Kaldheim",
        url="https://example.test/en", offers=[_offer("EN", 0.10, "English")])

    # a newer snapshot of the Kaldheim page replaces EN with EN2 as current
    market_db.save_offers(
        conn, card_id=card_id, card_name="Snakeskin Veil", expansion="Kaldheim",
        url="https://example.test/en", offers=[_offer("EN2", 0.12, "English")])

    english = load_offers(conn, ["snakeskin veil"])
    assert [offer.seller for offer in english["snakeskin veil"]] == ["EN2"]
    every = load_offers(conn, ["snakeskin veil"], languages=None)
    assert [offer.seller for offer in every["snakeskin veil"]] == ["JP", "EN2"]


def test_buyable_offer_helpers_detect_a_logged_out_snapshot(tmp_path):
    conn = market_db.connect(tmp_path / "offers.db")
    url = "https://e.test/nix"
    card_id = market_db.upsert_card(conn, "Nix", "nix")
    market_db.save_offers(
        conn, card_id=card_id, card_name="Nix", expansion="Future Sight", url=url,
        offers=[replace(_offer("s", 1.0, "English"), buyable=False)])
    assert not market_db.product_has_buyable_offers(conn, url)
    assert not market_db.card_has_buyable_offers(conn, "nix")

    # the next snapshot has a buyable offer, so the product/card count as usable
    market_db.save_offers(
        conn, card_id=card_id, card_name="Nix", expansion="Future Sight", url=url,
        offers=[_offer("s", 1.0, "English")])
    assert market_db.product_has_buyable_offers(conn, url)
    assert market_db.card_has_buyable_offers(conn, "nix")
    conn.close()


def test_seller_shipping_rates_replace_the_flat_fee():
    # B is cheaper per card but far away (8 EUR); A ships for 1 EUR plus 0.5 per copy.
    offers = {
        "c1": [OfferView("A", 1.0, 4), OfferView("B", 0.5, 4)],
        "c2": [OfferView("A", 1.0, 4), OfferView("B", 0.5, 4)],
    }
    rates = {"A": ShippingRate(1.0, 0.5), "B": ShippingRate(8.0)}
    plan = ShoppingWizard(
        {"c1": 2, "c2": 2}, offers, {}, shipping=3.0, seller_shipping=rates).solve()
    assert [order.seller for order in plan.sellers] == ["A"]
    assert plan.sellers[0].shipping == 1.0 + 0.5 * 4
    assert plan.grand_total == 4.0 + 3.0


class _Quote:
    def __init__(self, seller, country, articles, shipping):
        self.seller, self.seller_country = seller, country
        self.article_count, self.articles_value_eur = articles, articles * 0.5
        self.shipping_eur, self.shipping_method = shipping, "Standard letter"


def test_shipping_estimates_take_the_median_letter_price(tmp_path):
    conn = market_db.connect(tmp_path / "offers.db")
    market_db.save_shipping_quotes(conn, [
        _Quote("a", "Germany", 1, 1.20), _Quote("b", "Germany", 5, 1.60),
        _Quote("c", "Germany", 9, 2.00), _Quote("d", "Spain", 2, 2.50)])
    estimates = market_db.shipping_estimates(conn, min_quotes=3)
    assert set(estimates) == {"Germany"}
    assert estimates["Germany"]["base"] == 1.6  # median letter price
    assert estimates["Germany"]["per_article"] == 0.0
    assert estimates["Germany"]["quotes"] == 3


def test_connect_adds_article_id_to_an_old_db(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE offers (id INTEGER PRIMARY KEY, product_id INTEGER, seller TEXT)")
    old.commit()
    old.close()
    conn = market_db.connect(path)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(offers)")}
    assert "article_id" in columns



def test_unlisted_products_are_ignored_by_name(tmp_path):
    conn = market_db.connect(tmp_path / "offers.db")
    card_id = market_db.upsert_card(conn, "Seam Rip", "seam rip")
    for url, seller in (("https://example.test/seam", "A"), ("https://example.test/wrong", "B")):
        market_db.save_offers(
            conn, card_id=card_id, card_name="Seam Rip", expansion="X", url=url,
            offers=[_offer(seller, 0.1, "English")])
    # the latest search only lists the first page
    assert market_db.mark_listed(conn, card_id, ["https://example.test/seam"]) == 1
    offers = load_offers(conn, ["seam rip"])
    assert [offer.seller for offer in offers["seam rip"]] == ["A"]
    assert market_db.card_scraped(conn, "seam rip")


def test_load_link_wants_keeps_exact_printings_apart(tmp_path):
    conn = market_db.connect(tmp_path / "offers.db")
    base = "https://www.cardmarket.com/en/Magic"
    lci, ltr = (f"{base}/Products/Singles/Commander-The-Lost-Caverns-of-Ixalan/Path-to-Exile",
                f"{base}/Products/Singles/Commander-The-Lord-of-the-Rings/Path-to-Exile")
    path_id = market_db.upsert_card(conn, "Path to Exile", "path to exile")
    market_db.save_offers(conn, card_id=path_id, card_name="Path to Exile",
                          expansion="LCI", url=lci,
                          offers=[replace(_offer("A", 1.0, "English"), quantity=2)])
    market_db.save_offers(conn, card_id=path_id, card_name="Path to Exile",
                          expansion="LTR", url=ltr, offers=[_offer("B", 2.0, "English")])
    gauntlets = market_db.upsert_card(conn, "Gauntlets of Light", "gauntlets of light")
    market_db.save_offers(conn, card_id=gauntlets, card_name="Gauntlets of Light",
                          expansion="Any", url="https://example.test/g",
                          offers=[_offer("C", 0.3, "English")])
    market_db.save_card_link(conn, f"{base}/Cards/Gauntlets-of-Light", gauntlets)

    links = parse_links(f"{lci}\n{lci}\n{ltr}\n{base}/Cards/Gauntlets-of-Light\n"
                        f"{base}/Products/Singles/Nowhere/Unscraped\n")
    demand, offers, names = load_link_wants(conn, links)
    assert demand == {lci: 2, ltr: 1, "gauntlets of light": 1,
                      f"{base}/Products/Singles/Nowhere/Unscraped": 1}
    assert [offer.seller for offer in offers[lci]] == ["A"]
    assert [offer.seller for offer in offers[ltr]] == ["B"]
    assert [offer.seller for offer in offers["gauntlets of light"]] == ["C"]
    assert names[lci] == "Path to Exile"
    plan = ShoppingWizard(demand, offers, names).solve()
    assert plan.uncovered == {"Unscraped": 1}
    assert plan.goods_total == 2 * 1.0 + 2.0 + 0.3


def test_load_link_wants_pools_alternative_printings(tmp_path):
    conn = market_db.connect(tmp_path / "offers.db")
    base = "https://www.cardmarket.com/en/Magic/Products/Singles/Mystical-Archive"
    v1, v2, v3 = (f"{base}/Snakeskin-Veil-V1", f"{base}/Snakeskin-Veil-V2",
                  f"{base}/Snakeskin-Veil-V3")
    card_id = market_db.upsert_card(conn, "Snakeskin Veil", "snakeskin veil")
    market_db.save_offers(conn, card_id=card_id, card_name="Snakeskin Veil",
                          expansion="Mystical Archive", url=v1,
                          offers=[_offer("A", 1.0, "English")])
    market_db.save_offers(conn, card_id=card_id, card_name="Snakeskin Veil",
                          expansion="Mystical Archive", url=v2,
                          offers=[_offer("A", 0.01, "English")])
    market_db.save_offers(conn, card_id=card_id, card_name="Snakeskin Veil",
                          expansion="Mystical Archive", url=v3,
                          offers=[replace(_offer("A", 0.5, "English"), quantity=3)])

    links = parse_links(f"4 {v1}|{v3}\n")
    demand, offers, names = load_link_wants(conn, links)
    key = links[0].key
    assert demand == {key: 4}
    assert sorted(offer.url for offer in offers[key]) == [v1, v3]
    assert names[key] == "Snakeskin Veil"
    plan = ShoppingWizard(demand, offers, names).solve()
    assert plan.goods_total == 3 * 0.5 + 1.0
    assert plan.uncovered == {}
    conn.close()


def test_unbuyable_sellers_are_skipped(tmp_path):
    conn = market_db.connect(tmp_path / "offers.db")
    card_id = market_db.upsert_card(conn, "Vengeant Earth", "vengeant earth")
    market_db.save_offers(
        conn, card_id=card_id, card_name="Vengeant Earth", expansion="MOM",
        url="https://example.test/a",
        offers=[replace(_offer("hefaistos", 0.02, "English"), buyable=False),
                replace(_offer("HELIX", 0.10, "English"), buyable=True),
                _offer("old", 0.05, "English")])
    assert market_db.unbuyable_sellers(conn) == {"hefaistos"}
    assert [o.seller for o in load_offers(conn, ["vengeant earth"])["vengeant earth"]] == [
        "old", "HELIX"]
    # a seller learned elsewhere to be unbuyable is dropped from older snapshots too
    market_db.save_seller_status(conn, {"old": False})
    assert [o.seller for o in load_offers(conn, ["vengeant earth"])["vengeant earth"]] == [
        "HELIX"]


def test_expensive_card_goes_where_tracked_shipping_is_cheap():
    # 26 EUR alone forces tracked shipping: 17.73 from Denmark, 3.95 from Germany
    offers = {"wings": [OfferView("DK", 26.0, 1), OfferView("DE", 26.5, 1)]}
    rates = {"DK": ShippingRate(6.66, tracked=17.73), "DE": ShippingRate(1.4, tracked=3.95)}
    plan = ShoppingWizard({"wings": 1}, offers, {}, seller_shipping=rates).solve()
    assert [order.seller for order in plan.sellers] == ["DE"]
    assert plan.sellers[0].tracked and plan.sellers[0].shipping == 3.95
    assert plan.grand_total == 26.5 + 3.95


def test_order_just_over_the_limit_moves_a_copy_to_stay_a_letter():
    # A sells everything cheapest (24 + 2 = 26 EUR -> tracked 12.35); B, needed
    # anyway for "c", has "b" for 0.20 more, which keeps A a 4.88 letter
    offers = {
        "a": [OfferView("A", 24.0, 1)],
        "b": [OfferView("A", 2.0, 1), OfferView("B", 2.2, 1)],
        "c": [OfferView("B", 1.0, 1)],
    }
    rates = {"A": ShippingRate(4.88, tracked=12.35), "B": ShippingRate(1.4, tracked=3.95)}
    plan = ShoppingWizard({"a": 1, "b": 1, "c": 1}, offers, {}, seller_shipping=rates).solve()
    by_seller = {order.seller: order for order in plan.sellers}
    assert not by_seller["A"].tracked and by_seller["A"].goods_total == 24.0
    assert round(plan.grand_total, 2) == round(24.0 + 2.2 + 1.0 + 4.88 + 1.4, 2)


def test_shipping_estimates_use_letters_and_tracked_options(tmp_path):
    conn = market_db.connect(tmp_path / "offers.db")
    letter = _Quote("a", "Italy", 3, 4.88)
    letter.shipping_options = (("Letter", 4.88), ("Tracked Parcel", 12.35))
    parcel = _Quote("b", "Italy", 14, 12.35)
    parcel.shipping_method, parcel.shipping_options = "Tracked Parcel", (("Tracked Parcel", 12.35),)
    market_db.save_shipping_quotes(conn, [letter, parcel])
    italy = market_db.shipping_estimates(conn)["Italy"]
    assert (italy["base"], italy["per_article"], italy["tracked"], italy["quotes"]) == (
        4.88, 0.0, 12.35, 1)


def test_seller_shipping_quotes_find_tracked_only_sellers(tmp_path):
    conn = market_db.connect(tmp_path / "offers.db")
    tracked = _Quote("tape", "Austria", 13, 6.85)
    tracked.shipping_method = "Tracked Letter"
    big = _Quote("big", "Denmark", 3, 17.73)
    big.shipping_method, big.articles_value_eur = "Tracked Parcel", 44.51
    market_db.save_shipping_quotes(conn, [tracked, big, _Quote("helix", "Germany", 1, 1.25)])
    assert market_db.seller_shipping_quotes(conn) == {"tape": 6.85}


def test_cheapest_products_rank_printings_by_english_price(tmp_path):
    conn = market_db.connect(tmp_path / "offers.db")
    card_id = market_db.upsert_card(conn, "Sol Ring", "sol ring")
    for url, price, language in (("https://e.test/a", 2.0, "English"),
                                 ("https://e.test/b", 0.5, "English"),
                                 ("https://e.test/c", 0.1, "Japanese"),
                                 ("https://e.test/d", 1.0, "English")):
        market_db.save_offers(conn, card_id=card_id, card_name="Sol Ring", expansion="X",
                              url=url, offers=[_offer("S", price, language)])
    assert market_db.cheapest_products(conn, "sol ring", 2) == [
        "https://e.test/b", "https://e.test/d"]
    assert market_db.cheapest_products(conn, "sol ring", 9)[-1] == "https://e.test/c"


def test_tracked_surcharge_is_paid_once_per_seller():
    # two 34 EUR copies from one Spanish seller share one tracked parcel (16 EUR)
    # instead of two German sellers at 40 EUR + 3.95 each
    offers = {"solitude": [OfferView("ES", 34.0, 2), OfferView("DE1", 40.0, 1),
                           OfferView("DE2", 40.0, 1)]}
    rates = {"ES": ShippingRate(3.6, tracked=16.0), "DE1": ShippingRate(1.4, tracked=3.95),
             "DE2": ShippingRate(1.4, tracked=3.95)}
    plan = ShoppingWizard({"solitude": 2}, offers, {}, seller_shipping=rates).solve()
    assert [order.seller for order in plan.sellers] == ["ES"]
    assert plan.grand_total == 68.0 + 16.0


def test_unchanged_shipments_are_not_stored_twice(tmp_path):
    conn = market_db.connect(tmp_path / "offers.db")
    first = [_Quote("a", "Germany", 2, 1.4), _Quote("b", "Spain", 3, 3.6)]
    assert market_db.save_shipping_quotes(conn, first, skip_unchanged=True) == 2
    again = [_Quote("a", "Germany", 2, 1.4), _Quote("b", "Spain", 4, 3.6)]
    assert market_db.save_shipping_quotes(conn, again, skip_unchanged=True) == 1


def test_wants_file_mixes_names_and_exact_printing_links(tmp_path):
    import json
    from scripts.shopping_wizard import main

    conn = market_db.connect(tmp_path / "offers.db")
    nix_url = "https://www.cardmarket.com/en/Magic/Products/Singles/Future-Sight/Nix"
    nix_id = market_db.upsert_card(conn, "Nix", "nix")
    market_db.save_offers(conn, card_id=nix_id, card_name="Nix", expansion="Future Sight",
                          url=nix_url, offers=[_offer("exact", 1.0, "English")])
    erode_id = market_db.upsert_card(conn, "Erode", "erode")
    market_db.save_offers(conn, card_id=erode_id, card_name="Erode", expansion="Strixhaven",
                          url="https://e.test/erode", offers=[_offer("any", 2.0, "English")])
    conn.close()

    wants = tmp_path / "wants.csv"
    wants.write_text(f"1;Nix;{nix_url}\n1;Erode\n")
    out = tmp_path / "plan.json"
    main(["--wants-file", str(wants), "--db", str(tmp_path / "offers.db"),
          "--output", str(out)])
    plan = json.loads(out.read_text())
    items = [item for order in plan["sellers"] for item in order["items"]]
    assert {(item["card"], item["quantity"]) for item in items} == {("Nix", 1), ("Erode", 1)}
    assert {item["url"] for item in items} == {nix_url, "https://e.test/erode"}


def test_on_top_of_cart_sellers_ship_free_until_the_limit(tmp_path):
    import json
    from scripts.shopping_wizard import main
    conn = market_db.connect(tmp_path / "offers.db")
    card_id = market_db.upsert_card(conn, "Erode", "erode")
    market_db.save_offers(conn, card_id=card_id, card_name="Erode", expansion="STX",
                          url="https://e.test/erode",
                          offers=[_offer("incart", 7.5, "English"), _offer("new", 7.0, "English")])
    conn.close()
    fill = tmp_path / "fill.json"
    fill.write_text(json.dumps([{"seller": "incart", "added": 1, "price_now": 4.9,
                                 "unit_price": 4.9, "row_article_id": 1}]))
    wants = tmp_path / "wants.txt"
    wants.write_text("1 Erode\n")
    out = tmp_path / "plan.json"
    main(["--wants-file", str(wants), "--db", str(tmp_path / "offers.db"),
          "--on-top-of", str(fill), "--output", str(out)])
    plan = json.loads(out.read_text())
    # 7.50 from the seller already in the cart beats 7.00 + 3.00 shipping
    assert [order["seller"] for order in plan["sellers"]] == ["incart"]
    assert plan["grand_total_eur"] == 7.5


def test_seller_near_the_limit_is_left_out_when_tracked_would_cost_more():
    # "full" is in the cart with 24.94 EUR: anything more makes it a 12.44 EUR
    # tracked parcel; a 19.00 copy elsewhere (2.55 letter) is far cheaper
    offers = {"gsz": [OfferView("full", 20.79, 1), OfferView("fr", 19.0, 1)],
              "veil": [OfferView("full", 0.10, 1), OfferView("de", 0.15, 1)]}
    rates = {"full": ShippingRate(0.0, tracked=12.44, tracked_from=0.06),
             "fr": ShippingRate(2.55, tracked=8.15), "de": ShippingRate(1.4, tracked=3.95)}
    plan = ShoppingWizard({"gsz": 1, "veil": 1}, offers, {}, seller_shipping=rates).solve()
    assert sorted(order.seller for order in plan.sellers) == ["de", "fr"]
    assert round(plan.grand_total, 2) == round(19.0 + 2.55 + 0.15 + 1.4, 2)


def test_shipping_estimates_count_small_carts_that_went_tracked(tmp_path):
    conn = market_db.connect(tmp_path / "offers.db")
    tracked = _Quote("neues", "Austria", 5, 6.85)
    tracked.shipping_method = "Tracked Letter"
    big = _Quote("big", "Austria", 60, 6.85)  # 30 EUR: tracked by the limit, not a surprise
    big.shipping_method = "Tracked Letter"
    market_db.save_shipping_quotes(conn, [
        tracked, big, _Quote("a", "Austria", 3, 1.75), _Quote("b", "Austria", 4, 1.70)])
    austria = market_db.shipping_estimates(conn)["Austria"]
    assert austria["tracked_only_share"] == round(1 / 3, 4)
    assert austria["base"] == 1.75 and austria["tracked"] == 6.85


def _two_country_db(tmp_path):
    """Erode from an unknown Austrian seller (0.50) or a German one (1.50)."""
    conn = market_db.connect(tmp_path / "offers.db")
    card_id = market_db.upsert_card(conn, "Erode", "erode")
    market_db.save_offers(
        conn, card_id=card_id, card_name="Erode", expansion="STX", url="https://e.test/erode",
        offers=[replace(_offer("at-new", 0.5, "English"), seller_country="Austria"),
                _offer("de", 1.5, "English")])
    tracked = _Quote("at-old", "Austria", 2, 6.85)
    tracked.shipping_method = "Tracked Letter"
    market_db.save_shipping_quotes(conn, [
        tracked, _Quote("at-other", "Austria", 3, 1.75), _Quote("de-old", "Germany", 2, 1.25)])
    conn.close()
    wants = tmp_path / "wants.txt"
    wants.write_text("1 Erode\n")
    return wants


def test_unknown_seller_carries_the_countrys_tracked_only_risk(tmp_path):
    import json
    from scripts.shopping_wizard import main
    wants = _two_country_db(tmp_path)
    out = tmp_path / "plan.json"
    base = ["--wants-file", str(wants), "--db", str(tmp_path / "offers.db"),
            "--shipping-from-db", "--output", str(out)]
    # half of Austria's small carts went tracked: 0.50 + (1.75 + 0.5 * 5.10) > 1.50 + 1.25
    main(base)
    assert [order["seller"] for order in json.loads(out.read_text())["sellers"]] == ["de"]
    main(base + ["--no-tracked-only-risk"])
    assert [order["seller"] for order in json.loads(out.read_text())["sellers"]] == ["at-new"]


def test_excluded_sellers_are_never_planned(tmp_path):
    import json
    from scripts.shopping_wizard import main
    wants = _two_country_db(tmp_path)
    out = tmp_path / "plan.json"
    main(["--wants-file", str(wants), "--db", str(tmp_path / "offers.db"),
          "--no-tracked-only-risk", "--shipping-from-db", "--exclude-seller", "at-new,other",
          "--output", str(out)])
    plan = json.loads(out.read_text())
    assert [order["seller"] for order in plan["sellers"]] == ["de"]
    assert plan["excluded_sellers"] == ["at-new", "other"]
