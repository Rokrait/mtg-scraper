#!/usr/bin/env python3
"""Shopping Wizard: choose the cheapest set of Cardmarket sellers for a wants list.

Reads a wants list (``qty name``, ``qty;name[;link]`` rows, or a JSON list whose
``printings`` may name alternative exact printings for the same copies) and the
offers DB built by
``scripts/scrape_cardmarket_offers.py``, then finds the buy plan that minimises

    sum(card price x quantity) + shipping x (number of distinct sellers)

where every seller charges a flat average shipping fee (default 3 EUR, charged
once per seller).  This is the fixed-charge transportation problem; the wizard
solves it with a greedy build, add/remove/swap local search and iterated
perturbation (see ``mtg/deck/market_wizard.py``).

Examples from the repository root::

    PYTHONPATH=. .venv/bin/python scripts/shopping_wizard.py \
        --wants-file export/new.txt --db var/output/cardmarket_offers.db

    # custom shipping fee and a JSON plan
    PYTHONPATH=. .venv/bin/python scripts/shopping_wizard.py \
        --wants-file export/new.txt --shipping 5 --output var/output/plan.json

    # exact printings from a links file (scrape it with --links-file first)
    PYTHONPATH=. .venv/bin/python scripts/shopping_wizard.py \
        --links-file export/auction.txt --output var/output/auction_plan.json

    # a second list on top of a filled cart (sellers in it ship for free)
    PYTHONPATH=. .venv/bin/python scripts/shopping_wizard.py \
        --wants-file export/new2.txt --shipping-from-db \
        --on-top-of var/output/cart_fill.json --output var/output/plan_new2.json

    # the same list without two sellers (e.g. after a surprise tracked shipping)
    PYTHONPATH=. .venv/bin/python scripts/shopping_wizard.py \
        --wants-file export/new3.csv --shipping-from-db --exclude-seller NeuesLeben,Flotschy
"""

from __future__ import annotations

import argparse
import json
import logging
from dataclasses import replace
from pathlib import Path

from mtg.deck import market_db
from mtg.deck.scrapers.cardmarket_shopping import parse_links, split_wants
from mtg.deck.scrapers.cardmarket_user_offers import load_wants_file
from mtg.deck.market_wizard import (
    DEFAULT_LANGUAGES,
    DEFAULT_SHIPPING,
    DEFAULT_TRACKED_FROM,
    ShippingRate,
    ShoppingWizard,
    demand_from_cards,
    load_link_wants,
    load_offers,
    plan_to_dict,
)

_log = logging.getLogger(__name__)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--wants-file", type=Path,
        help="wants file with 'qty name' lines, 'qty;name[;link]' rows, or a .json "
             "list with alternative 'printings' (a row without links buys any printing)")
    source.add_argument(
        "--links-file", type=Path,
        help="one Cardmarket card link per line: buy exactly that printing (a repeated "
             "link means one more copy; a /Cards/ link means any printing)")
    parser.add_argument(
        "--db", type=Path, default=Path("var/output/cardmarket_offers.db"),
        help="offers SQLite DB from scrape_cardmarket_offers.py (default: %(default)s)")
    parser.add_argument(
        "--shipping", type=float, default=DEFAULT_SHIPPING,
        help="flat shipping fee per seller in EUR (default: %(default)s)")
    parser.add_argument(
        "--shipping-from-db", action="store_true",
        help="estimate each seller's shipping from the real cart quotes stored by "
             "scripts/cardmarket_cart.py (per seller country: base + per copy); "
             "countries with too few quotes use --shipping")
    parser.add_argument(
        "--min-quotes", type=int, default=1,
        help="letter quotes a country needs before its estimate is used (default: %(default)s)")
    parser.add_argument(
        "--tracked-shipping", type=float, default=9.0,
        help="tracked shipping for countries without a cart quote, used once an order "
             "reaches --tracked-from (default: %(default)s; with --shipping-from-db)")
    parser.add_argument(
        "--tracked-from", type=float, default=DEFAULT_TRACKED_FROM,
        help="order value from which Cardmarket requires tracked shipping "
             "(default: %(default)s EUR; with --shipping-from-db)")
    parser.add_argument(
        "--no-tracked-only-risk", action="store_true",
        help="price a seller without own cart quotes at its country's letter price, even "
             "where sellers often ship tracked only (default: letter and tracked weighted "
             "by how often that country's small carts went tracked)")
    parser.add_argument(
        "--on-top-of", type=Path, action="append", default=[], metavar="CART_FILL_JSON",
        help="plan only the extra cost on top of a filled cart: the --output of "
             "scripts/cardmarket_cart.py (repeatable). Sellers already in the cart ship "
             "for free until their order reaches --tracked-from")
    parser.add_argument(
        "--exclude-seller", action="append", default=[], metavar="SELLER[,SELLER...]",
        help="never buy from these sellers (repeatable, comma-separated); sellers "
             "already in the cart are not affected")
    parser.add_argument(
        "--output", type=Path, help="also write the plan as JSON to this path")
    parser.add_argument(
        "--languages", default=",".join(DEFAULT_LANGUAGES),
        help="comma-separated card languages to buy, or 'any' (default: %(default)s)")
    parser.add_argument(
        "--iterations", type=int, default=200,
        help="max perturbation rounds after the first local search (default: %(default)s)")
    parser.add_argument(
        "--patience", type=int, default=50,
        help="stop after this many rounds without improvement (default: %(default)s)")
    parser.add_argument(
        "--seed", type=int, default=0, help="random seed for the perturbation rounds")
    parser.add_argument("--verbose", action="store_true")
    return parser


def _print_plan(plan, shipping_note: str, cart: dict[str, float] | None = None) -> None:
    print(f"\nShopping Wizard plan — {len(plan.sellers)} seller(s), {shipping_note}\n")
    for index, order in enumerate(plan.sellers, start=1):
        in_cart = (f" [in cart: {cart[order.seller]:.2f} EUR already]"
                   if cart and order.seller in cart else "")
        print(f"{index:2}. {order.seller}{in_cart}  "
              f"(goods {order.goods_total:.2f} + shipping {order.shipping:.2f}"
              f"{' tracked' if order.tracked else ''} = {order.total:.2f} EUR)")
        for item in order.items:
            print(f"      {item.quantity}x {item.card}  @ {item.unit_price:.2f} "
                  f"= {item.cost:.2f}  [{item.expansion or '?'}]")
        print()
    if plan.uncovered:
        print("UNCOVERED (no stock):", ", ".join(f"{c} x{q}" for c, q in plan.uncovered.items()))
    print(f"goods   {plan.goods_total:>8.2f} EUR")
    print(f"shipping{plan.shipping_total:>8.2f} EUR  ({len(plan.sellers)} sellers)")
    print(f"TOTAL   {plan.grand_total:>8.2f} EUR")


def _seller_shipping(conn, args) -> tuple[dict[str, ShippingRate], str]:
    """Per-seller shipping rates from the stored cart quotes, plus a summary line."""
    flat = f"{args.shipping:.2f} EUR shipping each"
    if not args.shipping_from_db:
        return {}, flat
    estimates = market_db.shipping_estimates(
        conn, min_quotes=args.min_quotes, tracked_from=args.tracked_from)
    if not estimates:
        _log.warning("No country has %d+ cart quotes yet; using the flat %.2f EUR",
                     args.min_quotes, args.shipping)
        return {}, flat
    for country, estimate in sorted(estimates.items()):
        _log.info("Shipping estimate %-12s letter %s EUR, tracked %s (%d quotes)%s",
                  country, ", ".join(
                      f"{price:.2f}" if start == 1 else f"{price:.2f} from {start} copies"
                      for start, price in estimate["letter_steps"]),
                  f"{estimate['tracked']:.2f}" if estimate["tracked"] is not None else "?",
                  estimate["quotes"],
                  f", {estimate['tracked_only_share']:.0%} of small carts tracked only"
                  if estimate["tracked_only_share"] else "")
    quoted = market_db.quoted_sellers(conn)
    rates = {}
    for seller, country in market_db.seller_countries(conn).items():
        estimate = estimates.get(country)
        if estimate is not None:
            tracked = (estimate["tracked"] if estimate["tracked"] is not None
                       else args.tracked_shipping)
            base, steps = estimate["base"], estimate["letter_steps"]
            # A seller never seen in a cart may ship tracked only (no letter):
            # expect the tracked price as often as the country's sellers did.
            if not args.no_tracked_only_risk and seller not in quoted:
                share = estimate["tracked_only_share"]
                base += share * max(tracked - base, 0.0)
                steps = tuple((start, price + share * max(tracked - price, 0.0))
                              for start, price in steps)
            rates[seller] = ShippingRate(
                base, estimate["per_article"], tracked, letter_steps=steps)
    # sellers seen shipping tracked-only (no letter) pay that on every order
    for seller, price in market_db.seller_shipping_quotes(
            conn, tracked_from=args.tracked_from).items():
        tracked = rates[seller].tracked if seller in rates else args.tracked_shipping
        rates[seller] = ShippingRate(price, 0.0, max(price, tracked or price))
        _log.info("Shipping for %s: tracked only, %.2f EUR", seller, price)
    return rates, (f"shipping estimated for {len(estimates)} countr"
                   f"{'y' if len(estimates) == 1 else 'ies'}, else {flat}; tracked from "
                   f"{args.tracked_from:.0f} EUR")


def _cart_contents(paths: list[Path]) -> tuple[dict[str, float], dict[int, int]]:
    """``({seller: goods in the cart}, {article id: copies in the cart})``."""
    goods: dict[str, float] = {}
    copies: dict[int, int] = {}
    for path in paths:
        for line in json.loads(path.read_text(encoding="utf-8")):
            if not line.get("added"):
                continue
            seller = line.get("seller_now") or line["seller"]
            price = line.get("price_now") or line["unit_price"]
            goods[seller] = goods.get(seller, 0.0) + line["added"] * price
            if line.get("row_article_id") is not None:
                copies[line["row_article_id"]] = copies.get(line["row_article_id"], 0) + line["added"]
    return goods, copies


def _on_top_of_cart(conn, args, rates: dict[str, ShippingRate],
                    cart: dict[str, float]) -> None:
    """Sellers in the cart already ship: only a switch to tracked costs extra."""
    tracked_only = market_db.seller_shipping_quotes(conn, tracked_from=args.tracked_from)
    for seller, value in cart.items():
        rate = rates.get(seller) or ShippingRate(
            args.shipping, tracked=args.tracked_shipping if args.shipping_from_db else None)
        if seller in tracked_only or value >= args.tracked_from or rate.tracked is None:
            rates[seller] = ShippingRate(0.0)
        else:
            rates[seller] = ShippingRate(
                0.0, 0.0, max(rate.tracked - rate.base, 0.0),
                tracked_from=args.tracked_from - value)


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    wants_path = args.wants_file or args.links_file
    if not wants_path.exists():
        raise SystemExit(f"error: wants file not found: {wants_path}")
    if not args.db.exists():
        raise SystemExit(
            f"error: offers DB not found: {args.db}\n"
            "Run scripts/scrape_cardmarket_offers.py first.")

    text = wants_path.read_text(encoding="utf-8")
    if args.links_file:
        try:
            links = parse_links(text)
        except ValueError as error:
            raise SystemExit(f"error: {wants_path}: {error}") from None
        if not links:
            raise SystemExit("error: the links file has no links")
        demand, names = {}, {}
    else:
        try:
            cards = load_wants_file(wants_path)
            plain, links = split_wants(cards)
        except ValueError as error:
            raise SystemExit(f"error: {wants_path}: {error}") from None
        demand, names = demand_from_cards(plain)
        if not demand and not links:
            raise SystemExit("error: the wants file has no cards")

    languages = None if args.languages.strip().lower() == "any" else [
        language.strip() for language in args.languages.split(",") if language.strip()]
    conn = market_db.connect(args.db)
    try:
        seller_shipping, shipping_note = _seller_shipping(conn, args)
        offers = load_offers(conn, demand, languages=languages) if demand else {}
        _log.info("Loaded offers for %d of %d card(s)", len(offers), len(demand))
        if links:
            link_demand, link_offers, link_names = load_link_wants(
                conn, links, languages=languages)
            demand.update(link_demand)
            offers.update(link_offers)
            names.update(link_names)
        excluded = {seller.strip() for value in args.exclude_seller
                    for seller in value.split(",") if seller.strip()}
        if excluded:
            offers = {card: [offer for offer in items if offer.seller not in excluded]
                      for card, items in offers.items()}
            _log.info("Leaving out %d seller(s): %s", len(excluded), ", ".join(sorted(excluded)))
        cart, in_cart = _cart_contents(args.on_top_of)
        if cart:
            _on_top_of_cart(conn, args, seller_shipping, cart)
            # copies already in the cart cannot be bought twice
            offers = {
                card: [replace(offer, quantity=offer.quantity - in_cart.get(offer.article_id, 0))
                       for offer in items
                       if offer.quantity - in_cart.get(offer.article_id, 0) > 0]
                for card, items in offers.items()}
            shipping_note += (f"; on top of a cart with {len(cart)} seller(s), "
                              "who ship for free")
    finally:
        conn.close()

    missing = [names[card] for card in demand if not offers.get(card)]
    if missing:
        _log.warning(
            "No buyable offers in the DB for %d card(s): %s "
            "(re-run `just refresh` if a scrape ran while logged out)",
            len(missing), ", ".join(missing))

    tracked = args.shipping_from_db and bool(seller_shipping)
    if cart and not args.shipping_from_db:
        _log.warning("--on-top-of without --shipping-from-db: new sellers cost the flat "
                     "--shipping and the 25 EUR tracked limit is ignored")
    wizard = ShoppingWizard(
        demand, offers, names, shipping=args.shipping, seller_shipping=seller_shipping,
        default_tracked=args.tracked_shipping if tracked else None,
        tracked_from=args.tracked_from,
        iterations=args.iterations, patience=args.patience, seed=args.seed)
    plan = wizard.solve()

    _print_plan(plan, shipping_note, cart)

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps({**plan_to_dict(plan), "excluded_sellers": sorted(excluded)},
                       indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")
        _log.info("Wrote plan to %s", args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
