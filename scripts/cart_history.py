#!/usr/bin/env python3
"""Planned vs real cart history and the shipping every seller/country charged.

``scripts/cardmarket_cart.py`` stores every cart it fills as a cart run (the
list, the plan, each shipment and article).  This script only reads the offers
DB; it needs no browser.

Examples from the repository root::

    # every cart run, newest first (planned vs real totals)
    PYTHONPATH=. .venv/bin/python scripts/cart_history.py

    # only the runs of one list (its file or its name)
    PYTHONPATH=. .venv/bin/python scripts/cart_history.py export/new3.csv

    # one run: each seller planned vs real, and every card in the cart
    PYTHONPATH=. .venv/bin/python scripts/cart_history.py --run 3

    # shipping seen per seller country (letter / tracked, tracked-only carts)
    PYTHONPATH=. .venv/bin/python scripts/cart_history.py --shipping

    # ... and per seller of one country
    PYTHONPATH=. .venv/bin/python scripts/cart_history.py --shipping --sellers --country Austria
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from mtg.deck import market_db
from mtg.deck.list_name import list_name
from mtg.deck.market_wizard import DEFAULT_TRACKED_FROM


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db", type=Path, default=Path("var/output/cardmarket_offers.db"),
        help="offers DB (default: %(default)s)")
    parser.add_argument(
        "source", nargs="?",
        help="only the runs of this list: its file (export/new3.csv) or name (new3)")
    parser.add_argument("--limit", type=int, default=30, help="runs to list (default: %(default)s)")
    parser.add_argument("--run", type=int, metavar="ID", help="show one run in detail")
    parser.add_argument(
        "--shipping", action="store_true",
        help="shipping seen in every cart read, per seller country")
    parser.add_argument("--sellers", action="store_true", help="with --shipping: per seller")
    parser.add_argument("--country", help="with --shipping: only this seller country")
    parser.add_argument(
        "--tracked-from", type=float, default=DEFAULT_TRACKED_FROM,
        help="untracked letter limit; a cart below it without a letter option counts as "
             "tracked only (default: %(default)s EUR)")
    return parser


def _money(value: float | None) -> str:
    return "    -" if value is None else f"{value:6.2f}"


def _print_runs(runs: list[dict]) -> None:
    if not runs:
        print("No cart runs stored yet (they are stored by `just cart`).")
        return
    print(f"{'run':>4}  {'when (UTC)':<16}  {'list':<12} {'sellers':>7} {'copies':>6}  "
          f"{'planned':>7} {'real':>7} {'diff':>6}  real goods + shipping")
    for run in runs:
        diff = (run["total_eur"] - run["planned_total_eur"]
                if run["planned_total_eur"] is not None else None)
        excluded = json.loads(run["excluded_sellers"] or "[]")
        print(f"{run['id']:>4}  {run['created_at'][:16].replace('T', ' '):<16}  "
              f"{(run['source'] or '?'):<12} {run['seller_count']:>7} {run['article_count']:>6}  "
              f"{_money(run['planned_total_eur']):>7} {_money(run['total_eur']):>7} "
              f"{'' if diff is None else f'{diff:+6.2f}':>6}  "
              f"{run['goods_eur']:.2f} + {run['shipping_eur']:.2f}"
              + (f"  without {', '.join(excluded)}" if excluded else "")
              + (f"  {run['missing_copies']} MISSING" if run["missing_copies"] else "")
              + (f"  {run['extra_copies']} EXTRA" if run["extra_copies"] else ""))


def _print_run(run: dict) -> None:
    print(f"Run {run['id']} — {run['source'] or '?'} at {run['created_at'][:19]} UTC"
          + (f" ({run['list_path']})" if run["list_path"] else ""))
    excluded = json.loads(run["excluded_sellers"] or "[]")
    if excluded:
        print(f"Planned without: {', '.join(excluded)}")
    print(f"\n  {'seller':<24} {'country':<12} {'copies':>6}  {'planned':>15}  "
          f"{'real':>15}{'diff':>7}  method")
    for shipment in run["shipments"]:
        planned = ("" if shipment["planned_goods_eur"] is None else
                   f"{shipment['planned_goods_eur']:.2f} + {shipment['planned_shipping_eur']:.2f}")
        diff = ("" if shipment["planned_shipping_eur"] is None else
                f"  {shipment['shipping_eur'] - shipment['planned_shipping_eur']:+.2f}")
        options = ", ".join(f"{name} {price:.2f}" for name, price in
                            json.loads(shipment["shipping_options"] or "[]"))
        real = f"{shipment['articles_value_eur']:.2f} + {shipment['shipping_eur']:.2f}"
        print(f"  {shipment['seller']:<24} {shipment['seller_country'] or '?':<12} "
              f"{shipment['article_count']:>6}  {planned:>15}  {real:>15}{diff:>7}  "
              f"{shipment['shipping_method'] or ''}  [{options}]")
    if run["planned_total_eur"] is not None:
        print(f"\n  planned {run['planned_goods_eur']:.2f} + {run['planned_shipping_eur']:.2f} = "
              f"{run['planned_total_eur']:.2f} EUR")
    print(f"  real    {run['goods_eur']:.2f} + {run['shipping_eur']:.2f} = "
          f"{run['total_eur']:.2f} EUR")
    if run["list_problems"] is not None:
        problems = json.loads(run["list_problems"])
        print("\n  List check: " + ("every row is in the cart" if not problems else
                                    f"{len(problems)} row(s) do not match"))
        for problem in problems:
            print(f"    {problem['row']}: {problem['in_cart']} in the cart, "
                  f"{problem['wanted']} wanted")
    for problem in json.loads(run["fill_problems"] or "[]"):
        print(f"  not added: {problem['seller']} {problem['added']}/{problem['quantity']}x "
              f"{problem['card']} ({problem['status']})")
    print("\n  Cards in the cart")
    for line in run["lines"]:
        print(f"    {line['seller']:<24} {line['amount']}x {line['card'] or '?'} "
              f"[{line['expansion'] or '?'}] @ {line['price_eur']:.2f}")


def _median(values: list[float]) -> float | None:
    return values[len(values) // 2] if values else None


def _print_shipping(history: dict, *, sellers: bool, country: str | None) -> None:
    bucket = history["sellers" if sellers else "countries"]
    rows = [(name, entry) for name, entry in bucket.items()
            if country is None or (entry["country"] or "").casefold() == country.casefold()]
    rows.sort(key=lambda row: (row[1]["country"] or "", row[0].casefold()))
    label = "seller" if sellers else "country"
    print(f"  {label:<24} {'country' if sellers else '':<12} {'carts':>5} {'tracked only':>12}  "
          f"{'letter':>13}  {'tracked':>13}  values")
    for name, entry in rows:
        def span(values):
            if not values:
                return "-"
            low, high = values[0], values[-1]
            return f"{low:.2f}" if low == high else f"{low:.2f}-{high:.2f}"
        values = entry["values"]
        print(f"  {name:<24} {(entry['country'] or '?') if sellers else '':<12} "
              f"{entry['shipments']:>5} {entry['tracked_only']:>12}  "
              f"{span(entry['letter']):>13}  {span(entry['tracked']):>13}  "
              f"{span(values)} EUR (median {_median(values) or 0:.2f})")
    print("\n  tracked only = carts below the untracked limit where Cardmarket offered no "
          "letter, so the seller charged tracked shipping")


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if not args.db.exists():
        raise SystemExit(f"error: offers DB not found: {args.db}")
    conn = market_db.connect(args.db)
    try:
        if args.run is not None:
            run = market_db.cart_run(conn, args.run)
            if run is None:
                raise SystemExit(f"error: no cart run {args.run}")
            _print_run(run)
        elif args.shipping:
            _print_shipping(market_db.shipping_history(conn, tracked_from=args.tracked_from),
                            sellers=args.sellers, country=args.country)
        else:
            source = list_name(args.source) if args.source else None
            _print_runs(market_db.cart_runs(conn, source=source, limit=args.limit))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
