#!/usr/bin/env python3
"""Put a Shopping Wizard plan into the Cardmarket cart and record real shipping.

Reads the JSON plan written by ``scripts/shopping_wizard.py --output``, adds
every line to the shopping cart of the logged-in Chrome session, then reads the
cart: one shipment per seller with the real shipping Cardmarket charges.  Those
shipments are stored in the offers DB (``shipping_quotes``) so later wizard runs
can use ``--shipping-from-db`` for per-country shipping estimates.

After a fill it compares the plan with the real cart per seller (a seller that
ships tracked only costs more than the planned letter), checks with ``--list``
that the cart holds every row of the list (a pinned printing link only counts
that printing) and stores the whole cart with the plan as a cart run
(``cart_runs``, see ``scripts/cart_history.py``).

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
    DEFAULT_RETRY_WAIT,
    CardmarketCart,
    check_list,
    lines_added,
    planned_articles,
)
from mtg.deck.scrapers.cardmarket_shopping import parse_links, split_wants
from mtg.deck.scrapers.cardmarket_user_offers import load_wants_file, parse_wants

_log = logging.getLogger(__name__)

DEFAULT_SURPRISE = 0.25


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
    parser.add_argument(
        "--list", type=Path, metavar="WANTS_FILE",
        help="the list the plan was made from: stored with the cart run and named in the "
             "re-plan hint")
    parser.add_argument(
        "--surprise", type=float, default=DEFAULT_SURPRISE,
        help="report a seller whose real shipping is this much above the plan "
             "(default: %(default)s EUR)")
    parser.add_argument("--output", type=Path, help="write the per-line results as JSON")
    parser.add_argument(
        "--retry-wait", type=float, default=DEFAULT_RETRY_WAIT,
        help="seconds before retrying an add Cardmarket refused with HTTP 403/429 "
             "(default: %(default)s)")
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


def _compare_with_plan(plan: dict, shipments, added: dict[str, int],
                       threshold: float) -> list[tuple]:
    """Print the plan next to the real cart; return the shipping surprises.

    ``added`` is how many copies this fill put in the cart per seller.  A
    seller whose shipment holds more copies was already in the cart, so the
    plan only priced the extra and the seller is not compared.  A surprise is
    ``(seller, country, planned shipping, real shipping, method, options)``.
    """
    planned = {order["seller"]: order for order in plan.get("sellers", ())}
    surprises = []
    print("\nPlanned vs real\n")
    for shipment in shipments:
        order = planned.get(shipment.seller)
        mine = added.get(shipment.seller, 0)
        real = (f"{shipment.articles_value_eur:6.2f} + {shipment.shipping_eur:5.2f} "
                f"{shipment.shipping_method or '':<15}")
        if mine and shipment.article_count > mine:
            note = "(also holds earlier cart articles)"
        elif order is None and mine:
            note = f"(not in the plan: substitute) {shipment.shipping_eur:+.2f}"
            surprises.append((shipment.seller, shipment.seller_country, 0.0,
                              shipment.shipping_eur, shipment.shipping_method,
                              shipment.shipping_options))
        elif order is None:
            note = "(earlier cart)"
        else:
            diff = shipment.shipping_eur - order["shipping_eur"]
            note = (f"planned {order['goods_total_eur']:6.2f} + {order['shipping_eur']:5.2f}"
                    f"{' tracked' if order.get('tracked') else ''}")
            short = order["goods_total_eur"] - shipment.articles_value_eur
            if short > 0.005:
                note += f"  goods {-short:+.2f} (not all added)"
            if diff > threshold:
                note += f"  shipping {diff:+.2f} !"
                surprises.append((shipment.seller, shipment.seller_country,
                                  order["shipping_eur"], shipment.shipping_eur,
                                  shipment.shipping_method, shipment.shipping_options))
        print(f"  {shipment.seller:<24} {shipment.seller_country or '?':<12} real {real} {note}")
    real_total = sum(s.articles_value_eur + s.shipping_eur for s in shipments)
    print(f"\n  plan {plan.get('grand_total_eur', 0.0):.2f} EUR, cart now {real_total:.2f} EUR "
          f"({real_total - plan.get('grand_total_eur', 0.0):+.2f})")
    return surprises


def _report_surprises(surprises, list_path: Path | None) -> None:
    if not surprises:
        return
    for seller, country, planned, real, method, options in surprises:
        offered = ", ".join(f"{name} {price:.2f}" for name, price in options) or "?"
        _log.warning("%s (%s): shipping %.2f %s instead of %.2f planned (offered: %s)",
                     seller, country or "?", real, method or "", planned, offered)
    target = list_path or Path("<list>")
    sellers = ",".join(seller for seller, *_ in surprises)
    _log.warning(
        "The DB now has these real shipping prices. Re-plan with them: "
        "`just replan %s` (empties the cart, plans, fills); to leave the seller(s) out: "
        "`just replan %s --exclude-seller %s`", target, target, sellers)


def _read_list(path: Path):
    """``(name rows, link rows)`` of a wants or links file (kind as in the Makefile)."""
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        return split_wants(load_wants_file(path))
    rows = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    if not any(";" in line for line in rows) and "cardmarket.com/" in text:
        return [], parse_links(text)
    return split_wants(parse_wants(text))


def _check_list(db: Path, list_path: Path, lines) -> list[dict]:
    """Report every list row the fill's cart articles do not match."""
    names, links = _read_list(list_path)
    conn = market_db.connect(db)
    try:
        link_names = {url: name for url, (name, _) in market_db.card_link_names(conn).items()}
    finally:
        conn.close()
    problems = check_list(lines, names, links, link_names)
    if not problems:
        _log.info("List check: the cart holds every row of %s", list_path)
    for problem in problems:
        _log.warning("List check: %s -> %d in the cart, %d wanted",
                     problem["row"], problem["in_cart"], problem["wanted"])
    return problems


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
        chrome_user_data_dir=args.chrome_user_data_dir,
        retry_wait=args.retry_wait)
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
            plan = json.loads(args.plan.read_text(encoding="utf-8"))
            uncovered = plan.get("uncovered") or {}
            if uncovered:
                _log.warning(
                    "The plan is missing %d card(s), so the cart will be incomplete: %s",
                    len(uncovered),
                    ", ".join(f"{card} x{qty}" for card, qty in uncovered.items()))
            articles = planned_articles(plan)
            if not args.dry_run and not args.allow_nonempty_cart and not cart.cart_is_empty():
                raise SystemExit(
                    "error: the shopping cart is not empty; empty it first so the shipping "
                    "quotes only cover this plan, or pass --allow-nonempty-cart")
            # what was in the cart before, so the list check sees only this fill
            before = cart.read_lines() if args.list and not args.dry_run else []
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

        shipments, lines = cart.read_cart()
        _print_shipments(shipments)
        surprises = []
        if not args.quotes_only:
            added: dict[str, int] = {}
            for result in results:
                seller = result.seller or result.article.seller
                added[seller] = added.get(seller, 0) + result.added
            surprises = _compare_with_plan(plan, shipments, added, args.surprise)
        list_problems = None
        if not args.quotes_only and args.list and args.list.exists():
            list_problems = _check_list(args.db, args.list, lines_added(before, lines))
        conn = market_db.connect(args.db)
        try:
            stored = market_db.save_shipping_quotes(
                conn, shipments, source=args.source or args.plan.name, skip_unchanged=True)
            if not args.quotes_only:
                run_id = market_db.save_cart_run(
                    conn, shipments=shipments, lines=lines, plan=plan,
                    source=args.source or args.plan.stem,
                    list_path=str(args.list) if args.list else None,
                    list_text=(args.list.read_text(encoding="utf-8")
                               if args.list and args.list.exists() else None),
                    excluded_sellers=plan.get("excluded_sellers") or (),
                    list_problems=list_problems,
                    fill_problems=[
                        {"seller": result.article.seller, "card": result.article.card,
                         "url": result.article.url, "quantity": result.article.quantity,
                         "added": result.added, "status": result.status}
                        for result in problems])
                _log.info("Stored the cart as run %d (scripts/cart_history.py --run %d)",
                          run_id, run_id)
        finally:
            conn.close()
        _log.info("Stored %d new or changed shipping quote(s) in %s", stored, args.db)
        _report_surprises(surprises, args.list)
        if args.empty_after:
            removed = cart.empty_cart()
            _log.info("Cart emptied (%d seller(s) removed)", removed)
    finally:
        cart.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
