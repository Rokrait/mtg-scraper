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


def test_letter_steps_follow_the_article_count(tmp_path):
    from mtg.deck.market_wizard import ShippingRate
    conn = market_db.connect(tmp_path / "offers.db")
    market_db.save_shipping_quotes(conn, [
        CartShipment(f"s{n}", "Germany", n, n * 0.5, 1.25 if n < 5 else 1.40, "Letter")
        for n in (1, 2, 4, 5, 9)] + [
        CartShipment("cheap", "Germany", 11, 5.5, 1.25, "Letter")])  # never cheaper again
    steps = market_db.shipping_estimates(conn)["Germany"]["letter_steps"]
    assert steps == ((1, 1.25), (5, 1.4))
    rate = ShippingRate(1.25, letter_steps=steps)
    assert [rate.letter(n) for n in (1, 4, 5, 30)] == [1.25, 1.25, 1.4, 1.4]
    assert ShippingRate(1.0, 0.1).letter(3) == 1.3  # no steps: base + per copy


def _round_plan(*sellers):
    return {"grand_total_eur": 5.0, "sellers": [
        {"seller": seller, "goods_total_eur": 1.0, "shipping_eur": 1.25, "tracked": False,
         "items": [{"url": "https://e.test/c", "article_id": index, "quantity": 1}]}
        for index, seller in enumerate(sellers)]}


def _run(run_id, total, surprise=None, copies=2, missing=0, failed=None):
    shipments = [{"seller": "ok", "shipping_eur": 1.25, "planned_shipping_eur": 1.25}]
    if surprise:
        shipments.append({"seller": surprise, "shipping_eur": 6.85, "planned_shipping_eur": 1.75})
    fill_problems = [{"seller": failed, "card": "c", "url": "u", "quantity": 1, "added": 0,
                      "status": "failed"}] if failed else []
    return {"id": run_id, "total_eur": total, "planned_total_eur": 5.0, "article_count": copies,
            "seller_count": len(shipments), "shipments": shipments,
            "missing_copies": missing, "extra_copies": 0,
            "fill_problems": json.dumps(fill_problems)}


def _fake_rounds(monkeypatch, tmp_path, plans, runs):
    """Replay planned/filled rounds; returns the calls made."""
    from scripts import cardmarket_best_cart as best
    calls = []
    monkeypatch.setattr(best, "_cart_is_empty", lambda args: True)

    def plan(self, path, excluded):
        result = plans.pop(0)
        calls.append(("plan", sorted(excluded)))
        path.write_text(json.dumps(result))
        return result

    def fill(self, plan_path):
        calls.append(("fill", plan_path.name))
        return runs.pop(0)

    monkeypatch.setattr(best._Rounds, "plan", plan)
    monkeypatch.setattr(best._Rounds, "fill", fill)
    monkeypatch.setattr(best._Rounds, "empty", lambda self: calls.append(("empty",)))
    wants = tmp_path / "new3.csv"
    wants.write_text("1 Nix\n")
    best.main(["--wants-file", str(wants), "--plans-dir", str(tmp_path / "plans"),
               "--cart-dir", str(tmp_path / "cart")])
    return calls


def test_best_cart_stops_when_the_cart_costs_what_was_planned(monkeypatch, tmp_path):
    calls = _fake_rounds(monkeypatch, tmp_path, [_round_plan("ok")], [_run(1, 5.0)])
    assert calls == [("plan", []), ("fill", "new3-round1.json")]
    assert (tmp_path / "plans" / "new3.json").exists()


def test_best_cart_replans_after_a_surprise_and_refills_the_cheapest(monkeypatch, tmp_path):
    plans = [_round_plan("ok", "at"), _round_plan("ok", "de"), _round_plan("ok", "fr")]
    expected = plans[1]
    # round 2 still has a surprise but is the cheapest; round 3 is dearer
    runs = [_run(1, 9.0, "at"), _run(2, 6.0, "de"), _run(3, 7.0, "fr"), _run(4, 6.1)]
    calls = _fake_rounds(monkeypatch, tmp_path, plans, runs)
    assert calls == [
        ("plan", []), ("fill", "new3-round1.json"),
        ("plan", []), ("empty",), ("fill", "new3-round2.json"),
        ("plan", []), ("empty",), ("fill", "new3-round3.json"),
        ("empty",), ("fill", "new3-round2.json")]
    assert json.loads((tmp_path / "plans" / "new3.json").read_text()) == expected


def test_best_cart_never_settles_for_a_cart_missing_copies(monkeypatch, tmp_path):
    plans = [_round_plan("ok", "at"), _round_plan("ok", "de"), _round_plan("ok", "fr")]
    # round 2 is cheapest and has no surprise, but a copy is missing (e.g. HTTP 403)
    runs = [_run(1, 9.0, "at"), _run(2, 4.0, missing=1), _run(3, 9.5, "fr"), _run(4, 9.0)]
    calls = _fake_rounds(monkeypatch, tmp_path, plans, runs)
    assert ("fill", "new3-round3.json") in calls
    assert calls[-2:] == [("empty",), ("fill", "new3-round1.json")]


def test_best_cart_leaves_out_a_seller_whose_add_failed(monkeypatch, tmp_path):
    plans = [_round_plan("ok", "du"), _round_plan("ok", "du"), _round_plan("ok", "de")]
    runs = [_run(1, 5.0, missing=1, failed="du"), _run(2, 5.5)]
    calls = _fake_rounds(monkeypatch, tmp_path, plans, runs)
    assert calls == [
        ("plan", []), ("fill", "new3-round1.json"),
        ("plan", []), ("plan", ["du"]), ("empty",), ("fill", "new3-round2.json")]


def test_best_cart_leaves_out_surprise_sellers_when_the_plan_repeats(monkeypatch, tmp_path):
    plans = [_round_plan("ok", "at"), _round_plan("ok", "at"), _round_plan("ok", "de")]
    runs = [_run(1, 9.0, "at"), _run(2, 5.0)]
    calls = _fake_rounds(monkeypatch, tmp_path, plans, runs)
    assert calls == [
        ("plan", []), ("fill", "new3-round1.json"),
        ("plan", []), ("plan", ["at"]), ("empty",), ("fill", "new3-round2.json")]


CORE = "https://www.cardmarket.com/en/Magic/Products/Singles/Core-Set-2021/Containment-Priest"
MB2 = "https://www.cardmarket.com/en/Magic/Products/Singles/Mystery-Booster-2/Containment-Priest"
NIX = "https://www.cardmarket.com/en/Magic/Products/Singles/Future-Sight/Nix"
WANTS = f"""1;Containment Priest;{CORE}
1;Containment Priest;{MB2}
4;Nix
"""


def _line(url, amount, card="Containment Priest", article_id=1, seller="s"):
    return CartLine(seller, article_id, card, None, url, amount, 0.3)


def _check(lines, text=WANTS):
    from mtg.deck.scrapers.cardmarket_cart import check_list
    from mtg.deck.scrapers.cardmarket_shopping import split_wants
    from mtg.deck.scrapers.cardmarket_user_offers import parse_wants
    names, links = split_wants(parse_wants(text))
    return check_list(lines, names, links)


def test_list_check_passes_when_every_pinned_printing_is_in_the_cart():
    assert _check([_line(CORE, 1, article_id=1), _line(MB2, 1, article_id=2),
                   _line(NIX, 4, card="Nix", article_id=3)]) == []


def test_list_check_catches_two_copies_of_one_pinned_printing():
    problems = _check([_line(MB2, 2), _line(NIX, 4, card="Nix", article_id=3)])
    assert [(p["row"], p["in_cart"], p["wanted"]) for p in problems] == [
        (f"1;Containment Priest;{CORE}", 0, 1),
        ("0;Containment Priest (other printing or extra)", 1, 0)]


def test_list_check_reports_missing_name_rows_and_unwanted_cards():
    problems = _check([_line(CORE, 1), _line(MB2, 1, article_id=2),
                       _line(NIX, 3, card="Nix", article_id=3),
                       _line(NIX, 1, card="Erode", article_id=4)])
    assert [(p["row"], p["in_cart"], p["wanted"]) for p in problems] == [
        ("0;Erode (other printing or extra)", 1, 0), ("4;Nix", 3, 4)]


def test_list_check_ignores_the_version_suffix_of_alternative_printings():
    text = "4;Void Mirror\n"
    assert _check([_line(MB2, 3, card="Void Mirror (V.3)"),
                   _line(NIX, 1, card="Void Mirror", article_id=2)], text) == []


def test_list_check_accepts_any_mix_of_alternative_printings():
    v1 = "https://www.cardmarket.com/en/Magic/Products/Singles/Mystical-Archive/Snakeskin-Veil-V1"
    v3 = "https://www.cardmarket.com/en/Magic/Products/Singles/Mystical-Archive/Snakeskin-Veil-V3"
    text = f"4;Snakeskin Veil;{v1}|{v3}\n"
    assert _check([_line(v1, 3, card="Snakeskin Veil (V.1)"),
                   _line(v3, 1, card="Snakeskin Veil (V.3)", article_id=2)], text) == []
    problems = _check([_line(v1, 2, card="Snakeskin Veil (V.1)"),
                       _line(v3, 1, card="Snakeskin Veil (V.3)", article_id=2)], text)
    assert [(p["wanted"], p["in_cart"]) for p in problems] == [(4, 3)]


def test_list_check_lets_extra_copies_of_a_pinned_printing_cover_a_name_row():
    text = f"1;Nix;{NIX}\n2;Nix\n"
    assert _check([_line(NIX, 3, card="Nix")], text) == []


def test_lines_added_leaves_out_what_was_in_the_cart_before():
    from mtg.deck.scrapers.cardmarket_cart import lines_added
    before = [_line(NIX, 1, card="Nix", article_id=3)]
    after = [_line(NIX, 3, card="Nix", article_id=3), _line(CORE, 1, article_id=1)]
    assert [(line.article_id, line.amount) for line in lines_added(before, after)] == [
        (3, 2), (1, 1)]


def test_a_refused_add_is_retried_once():
    from mtg.deck.scrapers.cardmarket_cart import CardmarketCart
    cart = CardmarketCart(retry_wait=0)
    calls = []

    def put(article_id, amount):
        calls.append(article_id)
        if len(calls) == 1:
            raise RuntimeError(f"Cardmarket refused adding article {article_id}: HTTP 403")

    cart._put_in_cart = put
    assert cart._add(7, 1) and calls == [7, 7]
    calls.clear()
    cart._put_in_cart = lambda article_id, amount: (_ for _ in ()).throw(
        RuntimeError("HTTP 403"))
    assert not cart._add(8, 1)


def test_read_list_detects_links_files(tmp_path):
    from scripts.cardmarket_cart import _read_list
    links = tmp_path / "links.txt"
    links.write_text(f"{CORE}\n{CORE}\n")
    names, wanted = _read_list(links)
    assert names == [] and [(link.url, link.quantity) for link in wanted] == [(CORE, 2)]
    wants = tmp_path / "wants.csv"
    wants.write_text(WANTS)
    names, wanted = _read_list(wants)
    assert [card.name for card in names] == ["Nix"] and len(wanted) == 2
    json_list = tmp_path / "wants.json"
    json_list.write_text(
        '{"cards": [{"name": "Snakeskin Veil", "quantity": 4, "printings": '
        f'["{CORE}", "{MB2}"]}}, {{"name": "Nix", "quantity": 4}}]}}')
    names, wanted = _read_list(json_list)
    assert [card.name for card in names] == ["Nix"]
    assert [(link.quantity, link.urls) for link in wanted] == [(4, (CORE, MB2))]
