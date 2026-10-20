import json

from mtg.deck import market_db
from mtg.deck.scrapers.cardmarket_cart import CartLine, CartShipment

PLAN = {
    "grand_total_eur": 7.0, "goods_total_eur": 4.0, "shipping_total_eur": 3.0,
    "sellers": [
        {"seller": "de", "goods_total_eur": 2.0, "shipping_eur": 1.25, "tracked": False},
        {"seller": "at", "goods_total_eur": 2.0, "shipping_eur": 1.75, "tracked": False},
    ],
}
SHIPMENTS = [
    CartShipment("de", "Germany", 2, 2.0, 1.25, "Letter",
                 shipping_options=(("Letter", 1.25), ("Tracked Letter", 3.95))),
    CartShipment("at", "Austria", 2, 2.0, 6.85, "Tracked Letter",
                 shipping_options=(("Tracked Letter", 6.85), ("Tracked Parcel", 19.39))),
    CartShipment("old", "Germany", 1, 3.0, 1.25, "Letter"),
]


def test_cart_runs_keep_the_plan_next_to_the_real_cart(tmp_path):
    conn = market_db.connect(tmp_path / "offers.db")
    lines = [CartLine("at", 7, "Nix", "Future Sight", "https://e.test/nix", 2, 1.0)]
    run_id = market_db.save_cart_run(
        conn, shipments=SHIPMENTS, lines=lines, plan=PLAN, source="new3",
        list_path="export/new3.csv", list_text="2 Nix\n", excluded_sellers={"x"})
    [summary] = market_db.cart_runs(conn, source="new3")
    assert summary["id"] == run_id and summary["planned_total_eur"] == 7.0
    assert (summary["goods_eur"], summary["shipping_eur"], summary["total_eur"]) == (
        7.0, 9.35, 16.35)
    assert market_db.cart_runs(conn, source="other") == []

    run = market_db.cart_run(conn, run_id)
    assert json.loads(run["plan_json"]) == PLAN and run["list_text"] == "2 Nix\n"
    by_seller = {shipment["seller"]: shipment for shipment in run["shipments"]}
    assert by_seller["at"]["planned_shipping_eur"] == 1.75
    assert by_seller["at"]["shipping_eur"] == 6.85
    assert by_seller["old"]["planned_shipping_eur"] is None  # not part of this plan
    assert [(line["card"], line["amount"]) for line in run["lines"]] == [("Nix", 2)]


def test_shipping_history_counts_tracked_only_carts_per_seller_and_country(tmp_path):
    conn = market_db.connect(tmp_path / "offers.db")
    market_db.save_shipping_quotes(conn, SHIPMENTS)
    history = market_db.shipping_history(conn)
    austria = history["countries"]["Austria"]
    assert (austria["shipments"], austria["tracked_only"]) == (1, 1)
    assert austria["letter"] == [] and austria["tracked"] == [6.85]
    germany = history["countries"]["Germany"]
    assert (germany["shipments"], germany["tracked_only"], germany["letter"]) == (
        2, 0, [1.25, 1.25])
    assert history["sellers"]["at"]["country"] == "Austria"


def test_compare_with_plan_flags_a_tracked_only_seller(capsys):
    from scripts.cardmarket_cart import _compare_with_plan
    # "old" was already in the cart before this fill (another list)
    surprises = _compare_with_plan(PLAN, SHIPMENTS, {"de": 2, "at": 2}, 0.25)
    assert [(seller, planned, real) for seller, _, planned, real, *_ in surprises] == [
        ("at", 1.75, 6.85)]
    out = capsys.readouterr().out
    assert "shipping +5.10 !" in out and "(earlier cart)" in out


def test_compare_with_plan_skips_sellers_that_already_had_articles():
    from scripts.cardmarket_cart import _compare_with_plan
    # the plan priced only the extra copy; the seller's 6.85 covers older articles too
    shipments = [CartShipment("at", "Austria", 3, 3.0, 6.85, "Tracked Letter")]
    assert _compare_with_plan(PLAN, shipments, {"at": 1}, 0.25) == []
