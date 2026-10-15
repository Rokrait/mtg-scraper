from mtg.deck.market_wizard import OfferView, ShoppingWizard, load_demand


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
