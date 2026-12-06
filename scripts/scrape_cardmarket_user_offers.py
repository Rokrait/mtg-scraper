#!/usr/bin/env python3
"""Search a Cardmarket seller's Singles offers for a list of wanted cards.

Examples from the repository root::

    PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_user_offers.py \
        --user-url "https://www.cardmarket.com/en/Magic/Users/cernyrytir/Offers/Singles" \
        --filter idLanguages=1 --filter condition=5 --filter sortBy=price_asc \
        --wants-file wants.txt \
        --launch-chrome \
        --output var/output/cardmarket_user_offers.json

A wants file is one card per line with an optional leading quantity::

    3	Vines of Vastwood
    1	Naturalize
    1	Archon of Falling Stars

Cardmarket is Cloudflare-protected.  With ``--launch-chrome`` (the recommended
mode) a visible Chrome window opens on a persistent profile; solve the "verify
you are human" challenge there and the scrape continues automatically.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from mtg.deck.scrapers.cardmarket_base import (
    DEFAULT_CHROME_PROFILE,
    copy_chrome_profile,
    reset_chrome_profile,
)
from mtg.deck.scrapers.cardmarket_user_offers import (
    CardmarketUserOffersScraper,
    WantedCard,
    parse_wants,
)

_log = logging.getLogger(__name__)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--user-url", action="append", default=[], metavar="URL",
        help="seller offers URL (repeatable), e.g. "
             "https://www.cardmarket.com/en/Magic/Users/<user>/Offers/Singles?idLanguages=1")
    parser.add_argument(
        "--user", action="append", default=[], metavar="NAME",
        help="shortcut for --user-url when you only have the seller name (repeatable)")
    parser.add_argument(
        "--users-file", type=Path, metavar="PATH",
        help="file with one seller URL or username per line (use '-' for stdin)")
    parser.add_argument(
        "--filter", action="append", default=[], metavar="KEY=VALUE",
        help="extra/override seller-offers query parameter (repeatable), "
             "e.g. --filter idLanguages=1 --filter condition=5 --filter sortBy=price_asc")
    parser.add_argument(
        "--card", action="append", default=[], metavar="[QTY ]NAME",
        help="a wanted card, e.g. --card '3 Vines of Vastwood' (repeatable)")
    parser.add_argument(
        "--wants", help="newline-separated wants list passed directly on the command line")
    parser.add_argument(
        "--wants-file", type=Path,
        help="path to a wants file (use '-' to read from stdin)")
    parser.add_argument(
        "--output", type=Path,
        default=Path("var/output/cardmarket_user_offers.json"),
        help="JSON output path (default: %(default)s)")
    parser.add_argument(
        "--max-pages", type=int, default=0,
        help="scrape only the first N result pages per card; 0 means all (default: %(default)s)")
    parser.add_argument(
        "--delay", type=float, default=2.0,
        help="minimum seconds between Cardmarket requests (default: %(default)s)")
    parser.add_argument(
        "--dump-html", type=Path,
        help="save each rendered page here to inspect the real markup")
    parser.add_argument(
        "--browser", action="store_true",
        help="use a Playwright Chromium session (needed when Cardmarket returns 403)")
    parser.add_argument(
        "--headless", action="store_true",
        help="run the browser headlessly; headed mode is the default for challenges")
    parser.add_argument(
        "--browser-profile",
        help="Chromium profile directory for a browser session that can access Cardmarket")
    parser.add_argument(
        "--chrome-executable",
        help="installed Chrome executable; detected automatically when omitted")
    parser.add_argument(
        "--chrome-cdp-url",
        help="attach to a running Chrome started with remote debugging, "
             "for example http://127.0.0.1:9222")
    parser.add_argument(
        "--launch-chrome", action="store_true",
        help="launch installed Chrome automatically and close it when scraping finishes")
    parser.add_argument(
        "--chrome-user-data-dir",
        default=DEFAULT_CHROME_PROFILE,
        help="persistent profile directory for --launch-chrome (default: %(default)s)")
    parser.add_argument(
        "--copy-chrome-profile", action="store_true",
        help="copy your normal Chrome profile (theme, cookies, Cloudflare clearance) into "
             "--chrome-user-data-dir and exit; quit Chrome first")
    parser.add_argument(
        "--reset-chrome-profile", action="store_true",
        help="delete the persistent Chrome profile at --chrome-user-data-dir and exit")
    parser.add_argument(
        "--chrome-source-profile",
        help="override your normal Chrome user-data directory used by --copy-chrome-profile")
    parser.add_argument(
        "--chrome-profile-name", default="Default",
        help="profile inside --chrome-source-profile to copy (default: %(default)s; "
             "for example Profile 1)")
    parser.add_argument(
        "--browser-wait", type=float, default=5.0,
        help="seconds to wait after each navigation before scraping (default: %(default)s)")
    parser.add_argument(
        "--challenge-wait", type=float, default=180.0,
        help="seconds to leave a headed browser open for manual Cloudflare verification "
             "(0 means indefinitely; default: %(default)s)")
    parser.add_argument("--verbose", action="store_true")
    return parser


def _parse_filters(values: list[str]) -> dict[str, list[str]]:
    filters: dict[str, list[str]] = {}
    for item in values:
        key, separator, value = item.partition("=")
        key = key.strip()
        if not separator or not key:
            raise SystemExit(f"error: --filter must be KEY=VALUE, got: {item!r}")
        filters.setdefault(key, []).append(value.strip())
    return filters


def _read_wants(args: argparse.Namespace) -> list[WantedCard]:
    chunks: list[str] = []
    if args.wants_file is not None:
        if str(args.wants_file) == "-":
            chunks.append(sys.stdin.read())
        else:
            chunks.append(args.wants_file.read_text(encoding="utf-8"))
    if args.wants:
        chunks.append(args.wants)
    if args.card:
        chunks.append("\n".join(args.card))
    cards = parse_wants("\n".join(chunks))
    if not cards:
        raise SystemExit(
            "error: no cards given; use --wants-file, --wants, or --card")
    return cards


def _read_sellers(args: argparse.Namespace) -> list[str]:
    sellers: list[str] = []
    sellers.extend(args.user_url or [])
    sellers.extend(args.user or [])
    if args.users_file is not None:
        if str(args.users_file) == "-":
            text = sys.stdin.read()
        else:
            text = args.users_file.read_text(encoding="utf-8")
        sellers.extend(
            line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#"))
    unique: list[str] = []
    seen: set[str] = set()
    for seller in sellers:
        key = seller.strip()
        if key and key not in seen:
            seen.add(key)
            unique.append(key)
    if not unique:
        raise SystemExit("error: pass --user-url, --user, or --users-file")
    return unique


def _print_card(card: dict) -> None:
    status = "OK" if card["available"] else "MISSING"
    best = card["best_seller"] or "-"
    total = card["best_total_eur"]
    price = f"{total:.2f} €" if total is not None else "-"
    _log.info(
        "%-30s want %-3d %-7s best %-18s %s",
        card["query"][:30], card["wanted"], status, best, price)
    for seller in card["sellers"]:
        if not seller["offers"]:
            continue
        cheapest = seller["cheapest_total_eur"]
        mark = "*" if seller["seller"] == card["best_seller"] else " "
        _log.info(
            "  %s %-20s have %-3d cheapest %s",
            mark, seller["seller"], seller["available_copies"],
            f"{cheapest:.2f} €" if cheapest is not None else "-")
        for offer in seller["offers"]:
            _log.info(
                "      %-30s %-3s %-16s %8s x%s%s",
                offer["name"][:30],
                offer["condition"] or "?",
                offer["language"] or "?",
                offer["price_text"] or "?",
                offer["quantity"] if offer["quantity"] is not None else "?",
                "  [not a name match]" if not offer["name_match"] else "")


def _print_plan(report: dict) -> None:
    plan = report["plan"]
    if not plan["sellers"]:
        _log.info("No buying plan (no offers found)")
        return
    for seller in plan["sellers"]:
        _log.info("Buy from %s (%.2f €):", seller["seller"], seller["total_eur"])
        for item in seller["items"]:
            unit = f"{item['unit_eur']:.2f}" if item["unit_eur"] is not None else "-"
            _log.info("    %2d x %-30s %s each = %.2f €",
                      item["take"], item["query"][:30], unit, item["total_eur"])
    _log.info(
        "Plan total: %.2f € (%d covered, %d missing)",
        plan["total_eur"], plan["cards_covered"], plan["cards_missing"])


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.copy_chrome_profile:
        copy_chrome_profile(
            args.chrome_source_profile, args.chrome_user_data_dir, args.chrome_profile_name)
        return 0
    if args.reset_chrome_profile:
        reset_chrome_profile(args.chrome_user_data_dir)
        return 0

    sellers = _read_sellers(args)
    wants = _read_wants(args)
    _log.info("Searching %d seller(s) for %d card(s)", len(sellers), len(wants))

    scraper = CardmarketUserOffersScraper(
        sellers,
        filters=_parse_filters(args.filter),
        delay=args.delay,
        max_pages=args.max_pages,
        dump_dir=args.dump_html,
        use_browser=args.browser or args.launch_chrome,
        browser_headless=args.headless,
        browser_profile=args.browser_profile,
        browser_wait=args.browser_wait,
        challenge_wait=args.challenge_wait,
        chrome_executable=args.chrome_executable,
        chrome_cdp_url=args.chrome_cdp_url or (
            "http://127.0.0.1:9222" if args.launch_chrome else None),
        launch_chrome=args.launch_chrome,
        chrome_user_data_dir=args.chrome_user_data_dir)

    try:
        report = scraper.search(wants)
    finally:
        scraper.close()

    for card in report["cards"]:
        _print_card(card)
    _print_plan(report)

    summary = report["summary"]
    _log.info(
        "Done: %d/%d cards fully available across %d seller(s), plan total %.2f €",
        summary["cards_available"], summary["cards_requested"],
        summary["sellers"], summary["cheapest_total_eur"])

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    _log.info("Wrote %s", args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
