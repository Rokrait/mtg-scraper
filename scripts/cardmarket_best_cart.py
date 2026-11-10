#!/usr/bin/env python3
"""Plan, fill and check the cart in rounds; keep the cheapest real cart.

One round is ``shopping_wizard.py`` (plan) + ``cardmarket_cart.py`` (fill,
read the real shipping, store the cart run).  A round whose cart holds the
whole list and costs what the plan said ends the search: the shipping
estimates were right, so every other combination is dearer by the wizard's
own (now confirmed) numbers.  A cart missing copies (an add refused, an offer
sold out without a substitute, a wrong printing) is never final.
A round with a **surprise** (a seller whose real shipping is above the plan,
e.g. tracked only) teaches the DB that price; the next round empties the
cart and plans again with it.  When the new plan is one already tried, the
surprise sellers and the sellers whose lines could not be added are left out
(``--exclude-seller``) to force a different combination.  After the last
round the cheapest real cart among those that match the list best is put back
in the cart if it is not the one in it.

Starts only on an empty cart (emptying it would drop other lists' articles).
Nothing is bought.  Options the script does not know go to the wizard.

Examples from the repository root::

    PYTHONPATH=. .venv/bin/python scripts/cardmarket_best_cart.py \
        --wants-file export/new3.csv --rounds 3

    # one seller is never wanted
    PYTHONPATH=. .venv/bin/python scripts/cardmarket_best_cart.py \
        --wants-file export/new3.csv --exclude-seller NeuesLeben
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
from datetime import datetime
from pathlib import Path

from mtg.deck import market_db
from mtg.deck.list_name import list_name
from mtg.deck.scrapers.cardmarket_base import DEFAULT_CHROME_PROFILE
from mtg.deck.scrapers.cardmarket_cart import CardmarketCart
from scripts import cardmarket_cart, shopping_wizard

_log = logging.getLogger(__name__)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--wants-file", type=Path, help="wants file (see shopping_wizard.py)")
    source.add_argument("--links-file", type=Path, help="links file (see shopping_wizard.py)")
    parser.add_argument(
        "--db", type=Path, default=Path("var/output/cardmarket_offers.db"),
        help="offers DB (default: %(default)s)")
    parser.add_argument(
        "--rounds", type=int, default=3, help="most cart fills to try (default: %(default)s)")
    parser.add_argument(
        "--surprise", type=float, default=cardmarket_cart.DEFAULT_SURPRISE,
        help="a seller's real shipping this much above the plan is a surprise "
             "(default: %(default)s EUR)")
    parser.add_argument(
        "--shipping", type=float, default=3.5,
        help="wizard shipping for countries without cart quotes (default: %(default)s)")
    parser.add_argument(
        "--name", help="list name for plans, fills and cart runs (default: the list's file name)")
    parser.add_argument("--plans-dir", type=Path, default=Path("var/output/plans"))
    parser.add_argument("--cart-dir", type=Path, default=Path("var/output/cart"))
    parser.add_argument("--chrome-cdp-url", default="http://127.0.0.1:9222")
    parser.add_argument("--chrome-user-data-dir", default=DEFAULT_CHROME_PROFILE)
    parser.add_argument("--verbose", action="store_true")
    return parser


def _surprises(run: dict, threshold: float) -> list[dict]:
    """Shipments of a run (started on an empty cart) that cost more than planned."""
    return [shipment for shipment in run["shipments"]
            if shipment["shipping_eur"] - (shipment["planned_shipping_eur"] or 0.0) > threshold]


def _failed_sellers(run: dict) -> set[str]:
    """Sellers of the plan lines the fill could not (fully) add."""
    return {problem["seller"] for problem in json.loads(run.get("fill_problems") or "[]")}


def _mismatch(run: dict) -> int:
    """Copies the cart is missing or has too many against the list."""
    return (run.get("missing_copies") or 0) + (run.get("extra_copies") or 0)


def _signature(plan: dict) -> frozenset:
    """What a plan buys from whom, to spot a plan that was already tried."""
    return frozenset(
        (order["seller"], item["url"], item.get("article_id"), item["quantity"])
        for order in plan["sellers"] for item in order["items"])


class _Rounds:
    def __init__(self, args, wizard_args: list[str]) -> None:
        self.args = args
        self.wizard_args = wizard_args
        self.list_path = args.wants_file or args.links_file
        self.list_flag = "--wants-file" if args.wants_file else "--links-file"
        self.name = args.name or list_name(self.list_path)
        self.chrome = ["--chrome-cdp-url", args.chrome_cdp_url,
                       "--chrome-user-data-dir", args.chrome_user_data_dir]

    def plan(self, path: Path, excluded: set[str]) -> dict:
        exclude = ["--exclude-seller", ",".join(sorted(excluded))] if excluded else []
        shopping_wizard.main([
            self.list_flag, str(self.list_path), "--db", str(self.args.db),
            "--shipping-from-db", "--shipping", str(self.args.shipping),
            "--output", str(path), *exclude, *self.wizard_args])
        return json.loads(path.read_text(encoding="utf-8"))

    def fill(self, plan_path: Path) -> dict:
        """Fill the (empty) cart with a plan; return the stored cart run."""
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        cardmarket_cart.main([
            "--plan", str(plan_path), "--db", str(self.args.db), "--source", self.name,
            "--list", str(self.list_path), "--surprise", str(self.args.surprise),
            "--output", str(self.args.cart_dir / f"fill-{self.name}-{stamp}.json"),
            *self.chrome])
        conn = market_db.connect(self.args.db)
        try:
            [latest] = market_db.cart_runs(conn, source=self.name, limit=1)
            return market_db.cart_run(conn, latest["id"])
        finally:
            conn.close()

    def empty(self) -> None:
        cardmarket_cart.main(["--empty-cart", "--db", str(self.args.db), *self.chrome])


def _cart_is_empty(args) -> bool:
    cart = CardmarketCart(use_browser=True, chrome_cdp_url=args.chrome_cdp_url,
                          chrome_user_data_dir=args.chrome_user_data_dir)
    try:
        return cart.cart_is_empty()
    finally:
        cart.close()


def _print_rounds(tried: list[dict], best: dict) -> None:
    print(f"\nBest cart — {len(tried)} round(s)\n")
    for entry in tried:
        run = entry["run"]
        mark = "  <- best" if entry is best else ""
        without = f"  without {', '.join(sorted(entry['excluded']))}" if entry["excluded"] else ""
        if run.get("missing_copies"):
            without += f"  {run['missing_copies']} missing"
        if run.get("extra_copies"):
            without += f"  {run['extra_copies']} extra"
        print(f"  round {entry['round']}: plan {run['planned_total_eur']:6.2f}  "
              f"real {run['total_eur']:6.2f} EUR  ({run['seller_count']} sellers, "
              f"run {run['id']}){without}{mark}")


def main(argv: list[str] | None = None) -> int:
    args, wizard_args = _build_parser().parse_known_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    rounds = _Rounds(args, wizard_args)
    if not rounds.list_path.exists():
        raise SystemExit(f"error: list not found: {rounds.list_path}")
    if not _cart_is_empty(args):
        raise SystemExit(
            "error: the shopping cart is not empty; the rounds empty it between fills, so "
            "start from an empty cart (`just empty-cart`)")
    args.plans_dir.mkdir(parents=True, exist_ok=True)
    args.cart_dir.mkdir(parents=True, exist_ok=True)

    tried: list[dict] = []
    excluded: set[str] = set()
    for number in range(1, max(args.rounds, 1) + 1):
        plan_path = args.plans_dir / f"{rounds.name}-round{number}.json"
        plan = rounds.plan(plan_path, excluded)
        if any(_signature(plan) == entry["signature"] for entry in tried):
            # the DB learned nothing that changes the plan: force another one
            excluded |= tried[-1]["surprises"] | tried[-1]["failed"]
            _log.info("Round %d: same plan as before; planning without %s",
                      number, ", ".join(sorted(tried[-1]["surprises"] | tried[-1]["failed"])))
            plan = rounds.plan(plan_path, excluded)
            if any(_signature(plan) == entry["signature"] for entry in tried):
                _log.info("Round %d: still a plan already tried; stopping", number)
                break
        if tried:
            rounds.empty()
        run = rounds.fill(plan_path)
        surprises = {shipment["seller"] for shipment in _surprises(run, args.surprise)}
        failed = _failed_sellers(run)
        tried.append({"round": number, "plan_path": plan_path, "signature": _signature(plan),
                      "run": run, "surprises": surprises, "failed": failed,
                      "excluded": set(excluded)})
        if not surprises and not failed and not _mismatch(run):
            _log.info("Round %d: the cart holds the list and costs what was planned "
                      "(%.2f EUR); done", number, run["total_eur"])
            break
        if failed or _mismatch(run):
            _log.info("Round %d: the cart does not match the list (%d missing, %d extra "
                      "copies; not added: %s)", number, run.get("missing_copies") or 0,
                      run.get("extra_copies") or 0, ", ".join(sorted(failed)) or "-")
        if surprises:
            _log.info("Round %d: real %.2f EUR vs plan %.2f EUR; surprise shipping from %s",
                      number, run["total_eur"], run["planned_total_eur"],
                      ", ".join(sorted(surprises)))

    # a cart missing copies only looks cheaper: the closest match to the list wins
    best = min(tried, key=lambda entry: (_mismatch(entry["run"]), entry["run"]["total_eur"]))
    _print_rounds(tried, best)
    if _mismatch(best["run"]):
        _log.warning("No round got the whole list into the cart; the best one is %d copies "
                     "off (see `just history --run %d`)", _mismatch(best["run"]),
                     best["run"]["id"])
    if best is not tried[-1]:
        _log.info("Putting round %d back into the cart", best["round"])
        rounds.empty()
        refill = rounds.fill(best["plan_path"])
        print(f"\n  round {best['round']} refilled: real {refill['total_eur']:.2f} EUR "
              f"(was {best['run']['total_eur']:.2f}; offers can sell out in between)")
    # `just cart` / `just plan` keep working on the plan that is in the cart
    shutil.copyfile(best["plan_path"], args.plans_dir / f"{rounds.name}.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
