#!/usr/bin/env python3
"""Put a Shopping Wizard plan into the Cardmarket cart and record real shipping.

Reads the JSON plan written by ``scripts/shopping_wizard.py --output``, adds
every line to the shopping cart of the logged-in Chrome session, then reads the
cart: one shipment per seller with the real shipping Cardmarket charges.  Those
shipments are stored in the offers DB (``shipping_quotes``) so later wizard runs
can use ``--shipping-from-db`` for per-country shipping estimates.

Nothing is bought.  Cardmarket does not like carts kept full without buying,
so ``--empty-after`` removes everything again once the quotes are stored, and
``--empty-cart`` only empties the cart.

Examples from the repository root::

    # see what would be added (opens the product pages, adds nothing)
    PYTHONPATH=. .venv/bin/python scripts/cardmarket_cart.py \
        --plan var/output/shopping_plan.json --dry-run

    # fill the cart and store the shipping quotes
    PYTHONPATH=. .venv/bin/python scripts/cardmarket_cart.py \
        --plan var/output/shopping_plan.json

    # fill the cart, store the quotes, then empty the cart again
    PYTHONPATH=. .venv/bin/python scripts/cardmarket_cart.py \
        --plan var/output/shopping_plan.json --empty-after

    # only read the current cart into shipping_quotes
    PYTHONPATH=. .venv/bin/python scripts/cardmarket_cart.py --quotes-only

    # only empty the cart
    PYTHONPATH=. .venv/bin/python scripts/cardmarket_cart.py --empty-cart

    # what is in the cart right now, for shopping_wizard.py --on-top-of
    PYTHONPATH=. .venv/bin/python scripts/cardmarket_cart.py --snapshot var/output/cart.json

The cart needs a login: use the same logged-in Chrome as the offers scrape
(``--launch-chrome`` reuses a running debug Chrome on port 9222).
"""

from __future__ import annotations

import argparse
import json
import logging
from dataclasses import asdict
from pathlib import Path

from mtg.deck import market_db
from mtg.deck.scrapers.cardmarket_base import DEFAULT_CHROME_PROFILE
from mtg.deck.scrapers.cardmarket_cart import (
    DEFAULT_MAX_PRICE_INCREASE,
    DEFAULT_MAX_SUBSTITUTE_EXTRA,
    DEFAULT_NEW_SELLER_COST,
    CardmarketCart,
    planned_articles,
)

_log = logging.getLogger(__name__)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--plan", type=Path, default=Path("var/output/shopping_plan.json"),
        help="wizard plan JSON (default: %(default)s)")
    parser.add_argument(
        "--db", type=Path, default=Path("var/output/cardmarket_offers.db"),
        help="offers DB that stores the shipping quotes (default: %(default)s)")
    parser.add_argument("--dry-run", action="store_true", help="match rows, add nothing")
    parser.add_argument(
        "--quotes-only", action="store_true",
        help="do not add anything; only read the current cart into shipping_quotes")
    parser.add_argument(
        "--empty-after", action="store_true",
        help="empty the whole cart after the shipping quotes are stored")
    parser.add_argument(
        "--empty-cart", action="store_true", help="only empty the cart, nothing else")
    parser.add_argument(
        "--snapshot", type=Path, metavar="JSON",
        help="only read what is in the cart now and write it as JSON (the format of "
             "--output, for shopping_wizard.py --on-top-of); nothing is changed or stored")
    parser.add_argument(
        "--allow-nonempty-cart", action="store_true",
        help="add even if the cart already has articles (their shipments would be "
             "mixed into the quotes)")
    parser.add_argument(
        "--max-price-increase", type=float, default=DEFAULT_MAX_PRICE_INCREASE,
        help="skip a line whose price rose more than this fraction (default: %(default)s)")
    parser.add_argument(
        "--no-substitute", action="store_true",
        help="do not replace sold-out or pricier offers with live ones from the same page")
    parser.add_argument(
        "--max-substitute-extra", type=float, default=DEFAULT_MAX_SUBSTITUTE_EXTRA,
        help="a replacement may cost this much more per copy than planned, shipping of "
             "a new seller included (default: %(default)s EUR)")
    parser.add_argument(
        "--new-seller-cost", type=float, default=DEFAULT_NEW_SELLER_COST,
        help="shipping assumed for a replacement seller not in the cart yet "
             "(default: %(default)s EUR)")
    parser.add_argument(
        "--source", help="label stored with the quotes (default: the plan file name)")
    parser.add_argument("--output", type=Path, help="write the per-line results as JSON")
    parser.add_argument("--delay", type=float, default=2.0,
                        help="minimum seconds between Cardmarket requests (default: %(default)s)")
    parser.add_argument("--chrome-cdp-url", default="http://127.0.0.1:9222")
    parser.add_argument(
        "--launch-chrome", action="store_true",
        help="launch Chrome on the CDP port if it is not running yet")
    parser.add_argument("--chrome-user-data-dir", default=DEFAULT_CHROME_PROFILE)
    parser.add_argument("--browser-wait", type=float, default=3.0)
    parser.add_argument("--challenge-wait", type=float, default=180.0)
    parser.add_argument("--verbose", action="store_true")
    return parser


def _print_shipments(shipments) -> None:
    print(f"\nCart — {len(shipments)} shipment(s)\n")
    for shipment in shipments:
        print(f"  {shipment.seller:<24} {shipment.seller_country or '?':<12} "
              f"{shipment.article_count:>3} art.  value {shipment.articles_value_eur:>7.2f}  "
              f"shipping {shipment.shipping_eur:>5.2f}  {shipment.shipping_method or ''}")
    goods = sum(shipment.articles_value_eur for shipment in shipments)
    shipping = sum(shipment.shipping_eur for shipment in shipments)
    print(f"\n  articles {goods:.2f} + shipping {shipping:.2f} = {goods + shipping:.2f} EUR")


def _save_seller_status(db: Path, statuses: dict[str, bool]) -> None:
    """Remember which sellers the buyer can (not) buy from, for the wizard."""
    if not statuses:
        return
    conn = market_db.connect(db)
    try:
        market_db.save_seller_status(conn, statuses)
    finally:
        conn.close()
    blocked = sorted(seller for seller, buyable in statuses.items() if not buyable)
    _log.info("Seller status: %d seller(s) seen, %d cannot be bought from%s",
              len(statuses), len(blocked), f": {', '.join(blocked)}" if blocked else "")


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    cart = CardmarketCart(
        delay=args.delay,
        use_browser=True,
        browser_wait=args.browser_wait,
        challenge_wait=args.challenge_wait,
        chrome_cdp_url=args.chrome_cdp_url,
        launch_chrome=args.launch_chrome,
        chrome_user_data_dir=args.chrome_user_data_dir)
    try:
        if args.snapshot:
            lines = cart.read_lines()
            args.snapshot.parent.mkdir(parents=True, exist_ok=True)
            args.snapshot.write_text(json.dumps(
                [{"seller": line.seller, "card": line.card, "url": line.url,
                  "quantity": line.amount, "unit_price": line.price,
                  "article_id": line.article_id, "expansion": line.expansion,
                  "status": "in_cart", "added": line.amount,
                  "row_article_id": line.article_id, "price_now": line.price,
                  "seller_now": line.seller} for line in lines],
                indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            sellers = {line.seller for line in lines}
            print(f"Cart: {len(sellers)} seller(s), {sum(l.amount for l in lines)} article(s), "
                  f"{sum(l.amount * l.price for l in lines):.2f} EUR of cards -> {args.snapshot}")
            return 0
        if args.empty_cart:
            removed = cart.empty_cart()
            _log.info("Cart emptied (%d seller(s) removed)", removed)
            return 0
        if not args.quotes_only:
            articles = planned_articles(json.loads(args.plan.read_text(encoding="utf-8")))
            if not args.dry_run and not args.allow_nonempty_cart and not cart.cart_is_empty():
                raise SystemExit(
                    "error: the shopping cart is not empty; empty it first so the shipping "
                    "quotes only cover this plan, or pass --allow-nonempty-cart")
            results = cart.add_plan(
                articles, dry_run=args.dry_run, max_price_increase=args.max_price_increase,
                substitute=not args.no_substitute,
                max_substitute_extra=args.max_substitute_extra,
                new_seller_cost=args.new_seller_cost)
            problems = [result for result in results
                        if result.status not in ("added", "dry_run", "substitute")]
            substitutes = [result for result in results if result.status == "substitute"]
            for result in substitutes:
                _log.info("  replaced: %s", result.describe())
            still_missing = sum(article.quantity for article in articles) - sum(
                result.added for result in results)
            _log.info("Cart: %d substitute line(s); %d planned cop%s still missing",
                      len(substitutes), still_missing, "y" if still_missing == 1 else "ies")
            _log.info("Cart: %d line(s) handled, %d with problems",
                      len(results), len(problems))
            for result in problems:
                _log.warning("  %s", result.describe())
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(
                    [{**asdict(result.article), "status": result.status, "added": result.added,
                      "row_article_id": result.article_id, "price_now": result.price,
                      "seller_now": result.seller or result.article.seller}
                     for result in results], indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8")
            _save_seller_status(args.db, cart.seller_status)
            if args.dry_run:
                return 0

        shipments = cart.read_shipments()
        _print_shipments(shipments)
        conn = market_db.connect(args.db)
        try:
            stored = market_db.save_shipping_quotes(
                conn, shipments, source=args.source or args.plan.name, skip_unchanged=True)
        finally:
            conn.close()
        _log.info("Stored %d new or changed shipping quote(s) in %s", stored, args.db)
        if args.empty_after:
            removed = cart.empty_cart()
            _log.info("Cart emptied (%d seller(s) removed)", removed)
    finally:
        cart.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
