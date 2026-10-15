#!/usr/bin/env python3
"""Shopping Wizard: choose the cheapest set of Cardmarket sellers for a wants list.

Reads a wants list (``qty name``) and the offers DB built by
``scripts/scrape_cardmarket_offers.py``, then finds the buy plan that minimises

    sum(card price x quantity) + shipping x (number of distinct sellers)

where every seller charges a flat average shipping fee (default 3 EUR, charged
once per seller).  This is the fixed-charge transportation problem; the wizard
solves it with a greedy facility-location build plus add/remove/swap local
search (see ``mtg/deck/market_wizard.py``).

Examples from the repository root::

    PYTHONPATH=. .venv/bin/python scripts/shopping_wizard.py \
        --wants-file export/new.txt --db var/output/cardmarket_offers.db

    # custom shipping fee and a JSON plan
    PYTHONPATH=. .venv/bin/python scripts/shopping_wizard.py \
        --wants-file export/new.txt --shipping 5 --output var/output/plan.json
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from mtg.deck import market_db
from mtg.deck.market_wizard import (
    DEFAULT_SHIPPING,
    ShoppingWizard,
    load_demand,
    load_offers,
    plan_to_dict,
)

_log = logging.getLogger(__name__)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wants-file", type=Path, required=True, help="wants file with 'qty name' lines")
    parser.add_argument(
        "--db", type=Path, default=Path("var/output/cardmarket_offers.db"),
        help="offers SQLite DB from scrape_cardmarket_offers.py (default: %(default)s)")
    parser.add_argument(
        "--shipping", type=float, default=DEFAULT_SHIPPING,
        help="flat shipping fee per seller in EUR (default: %(default)s)")
    parser.add_argument(
        "--output", type=Path, help="also write the plan as JSON to this path")
    parser.add_argument(
        "--top-candidates", type=int, default=10,
        help="cheapest sellers per card to keep as candidates (default: %(default)s)")
    parser.add_argument(
        "--anchor-min-cards", type=int, default=5,
        help="keep sellers that stock at least this many wanted cards (default: %(default)s)")
    parser.add_argument("--verbose", action="store_true")
    return parser


def _print_plan(plan, shipping: float) -> None:
    print(f"\nShopping Wizard plan — {len(plan.sellers)} seller(s), "
          f"{shipping:.2f} EUR shipping each\n")
    for index, order in enumerate(plan.sellers, start=1):
        print(f"{index:2}. {order.seller}  "
              f"(goods {order.goods_total:.2f} + shipping {order.shipping:.2f} "
              f"= {order.total:.2f} EUR)")
        for item in order.items:
            print(f"      {item.quantity}x {item.card}  @ {item.unit_price:.2f} "
                  f"= {item.cost:.2f}  [{item.expansion or '?'}]")
        print()
    if plan.uncovered:
        print("UNCOVERED (no stock):", ", ".join(f"{c} x{q}" for c, q in plan.uncovered.items()))
    print(f"goods   {plan.goods_total:>8.2f} EUR")
    print(f"shipping{plan.shipping_total:>8.2f} EUR  ({len(plan.sellers)} sellers)")
    print(f"TOTAL   {plan.grand_total:>8.2f} EUR")


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if not args.wants_file.exists():
        raise SystemExit(f"error: wants file not found: {args.wants_file}")
    if not args.db.exists():
        raise SystemExit(
            f"error: offers DB not found: {args.db}\n"
            "Run scripts/scrape_cardmarket_offers.py first.")

    demand, names = load_demand(args.wants_file.read_text(encoding="utf-8"))
    if not demand:
        raise SystemExit("error: the wants file has no cards")

    conn = market_db.connect(args.db)
    try:
        offers = load_offers(conn, demand)
    finally:
        conn.close()

    missing = [names[card] for card in demand if not offers.get(card)]
    if missing:
        _log.warning("No offers in the DB for %d card(s): %s",
                     len(missing), ", ".join(missing))

    wizard = ShoppingWizard(
        demand, offers, names, shipping=args.shipping,
        top_candidates=args.top_candidates, anchor_min_cards=args.anchor_min_cards)
    plan = wizard.solve()

    _print_plan(plan, args.shipping)

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(plan_to_dict(plan), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")
        _log.info("Wrote plan to %s", args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
