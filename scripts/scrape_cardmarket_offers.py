#!/usr/bin/env python3
"""Scrape every Cardmarket offer for each card of a wants file into a SQLite DB.

This is the data-collection half of a Cardmarket Shopping Wizard.  For each
wanted card it finds every expansion, opens each expansion's Singles page with
the buyer filters (seller country/type/reputation, language, minimum condition),
clicks **Show more results** until all offers are visible, and stores every offer
(seller, seller country, seller reputation, condition, language, copies, price)
in a separate SQLite DB.

Examples from the repository root::

    # one card, into the default DB
    PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_offers.py \
        --card "Adarkar Wastes" --launch-chrome

    # every card of an exported wants list
    PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_offers.py \
        --wants-file export/new.txt --launch-chrome \
        --db var/output/cardmarket_offers.db

The pages need a login; run with a copied, logged-in Chrome profile
(``--copy-chrome-profile`` from any Cardmarket script) just like the other
Cardmarket scrapers.
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from pathlib import Path

from mtg.deck import market_db
from mtg.deck.scrapers.cardmarket_base import (
    DEFAULT_CHROME_PROFILE,
    copy_chrome_profile,
    reset_chrome_profile,
)
from mtg.deck.scrapers.cardmarket_shopping import (
    DEFAULT_OFFER_FILTERS,
    CardmarketShoppingScraper,
)
from mtg.deck.scrapers.cardmarket_user_offers import WantedCard, normalize_card_name, parse_wants

_log = logging.getLogger(__name__)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wants-file", type=Path, help="wants file with 'qty name' lines")
    parser.add_argument(
        "--card", action="append", default=[], metavar="NAME",
        help="scrape one card by name; repeatable (alternative to --wants-file)")
    parser.add_argument(
        "--db", type=Path, default=Path("var/output/cardmarket_offers.db"),
        help="SQLite DB for the scraped offers (default: %(default)s)")
    parser.add_argument(
        "--filter", action="append", default=[], metavar="KEY=VALUE",
        help="override a Singles-page buyer filter (repeatable); defaults to "
             "sellerCountry/sellerType/sellerReputation/language/minCondition")
    parser.add_argument(
        "--per-site", type=int, default=100,
        help="search results per page (default: %(default)s)")
    parser.add_argument(
        "--max-cards", type=int, default=0,
        help="only the first N wanted cards; 0 means all (default: %(default)s)")
    parser.add_argument(
        "--max-expansions", type=int, default=0,
        help="only the first N expansions per card; 0 means all (default: %(default)s)")
    parser.add_argument(
        "--refresh", action="store_true",
        help="re-scrape products already in the DB (default: skip them)")
    parser.add_argument(
        "--reset", action="store_true",
        help="delete the DB before scraping")
    parser.add_argument(
        "--delay", type=float, default=2.0,
        help="minimum seconds between Cardmarket requests; 2s keeps clear of the "
             "Cloudflare bot challenge (default: %(default)s)")
    parser.add_argument("--dump-html", type=Path, help="save rendered pages here for inspection")
    parser.add_argument(
        "--report", type=Path,
        help="also write the full scrape report as JSON to this path")
    parser.add_argument(
        "--browser", action="store_true",
        help="use a browser session (required: offers need a login and Show more results)")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--browser-profile", help="Chromium profile directory that is logged in")
    parser.add_argument("--chrome-executable", help="installed Chrome executable")
    parser.add_argument("--chrome-cdp-url", help="attach to a running debug Chrome")
    parser.add_argument(
        "--launch-chrome", action="store_true",
        help="launch installed Chrome automatically and close it when done")
    parser.add_argument(
        "--chrome-user-data-dir", default=DEFAULT_CHROME_PROFILE,
        help="persistent profile for --launch-chrome (default: %(default)s)")
    parser.add_argument("--copy-chrome-profile", action="store_true")
    parser.add_argument("--reset-chrome-profile", action="store_true")
    parser.add_argument("--chrome-source-profile", help="override Chrome user-data directory")
    parser.add_argument("--browser-wait", type=float, default=5.0)
    parser.add_argument("--challenge-wait", type=float, default=180.0)
    parser.add_argument("--verbose", action="store_true")
    return parser


def _parse_filters(values: list[str]) -> list[tuple[str, str]]:
    overrides: dict[str, str] = {}
    for item in values:
        key, separator, value = item.partition("=")
        key = key.strip()
        if not separator or not key:
            raise SystemExit(f"error: --filter must be KEY=VALUE, got: {item!r}")
        overrides[key] = value.strip()
    if not values:
        return list(DEFAULT_OFFER_FILTERS)
    filters: list[tuple[str, str]] = []
    for key, value in DEFAULT_OFFER_FILTERS:
        filters.append((key, overrides.pop(key, value)))
    filters.extend(overrides.items())
    return filters


def _load_wants(args: argparse.Namespace) -> list[WantedCard]:
    cards: list[WantedCard] = [WantedCard(name, 1) for name in args.card if name.strip()]
    if args.wants_file:
        cards = parse_wants(args.wants_file.read_text(encoding="utf-8")) + cards
    # de-duplicate by normalized name so the same card is not scraped twice
    seen: set[str] = set()
    unique: list[WantedCard] = []
    for card in cards:
        key = normalize_card_name(card.name)
        if key and key not in seen:
            seen.add(key)
            unique.append(card)
    if args.max_cards:
        unique = unique[:args.max_cards]
    return unique


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.copy_chrome_profile:
        copy_chrome_profile(args.chrome_source_profile, args.chrome_user_data_dir)
        return 0
    if args.reset_chrome_profile:
        reset_chrome_profile(args.chrome_user_data_dir)
        return 0

    wants = _load_wants(args)
    if not wants:
        raise SystemExit("error: pass --wants-file and/or --card")

    use_browser = args.browser or args.launch_chrome
    if not use_browser:
        _log.warning(
            "No --browser/--launch-chrome given: offer pages need a logged-in browser and "
            "'Show more results', so only the first batch of offers will be read.")

    if args.reset and args.db.exists():
        args.db.unlink()
    conn = market_db.connect(args.db)

    if not args.refresh:
        have = {row[0] for row in conn.execute("SELECT normalized_name FROM cards")}
        before = len(wants)
        wants = [wanted for wanted in wants if normalize_card_name(wanted.name) not in have]
        if before - len(wants):
            _log.info(
                "Skipping %d card(s) already in the DB (pass --refresh to re-scrape them)",
                before - len(wants))
    if not wants:
        _log.info("Nothing to do — every wanted card is already in %s", args.db)
        conn.close()
        return 0

    scraper = CardmarketShoppingScraper(
        offer_filters=_parse_filters(args.filter),
        per_site=args.per_site,
        delay=args.delay,
        dump_dir=args.dump_html,
        use_browser=use_browser,
        browser_headless=args.headless,
        browser_profile=args.browser_profile,
        browser_wait=args.browser_wait,
        challenge_wait=args.challenge_wait,
        chrome_executable=args.chrome_executable,
        chrome_cdp_url=args.chrome_cdp_url or (
            "http://127.0.0.1:9222" if args.launch_chrome else None),
        launch_chrome=args.launch_chrome,
        chrome_user_data_dir=args.chrome_user_data_dir)

    max_expansions = args.max_expansions
    saved = {"products": 0, "offers": 0}
    started = time.monotonic()

    def sink(product, offers) -> None:
        # Sellers that do not ship to the buyer's country have no price on the
        # page, so they can never be bought; drop them from the store.
        usable = [offer for offer in offers if offer.seller and offer.price_eur is not None]
        card_id = market_db.upsert_card(
            conn, product.card_name, normalize_card_name(product.card_name))
        _, count = market_db.save_offers(
            conn, card_id=card_id, card_name=product.card_name,
            expansion=product.expansion, url=product.url, offers=usable)
        saved["products"] += 1
        saved["offers"] += count

    def product_filter(product) -> bool:
        return args.refresh or not market_db.product_scraped(conn, product.url)

    report: dict = {}
    try:
        if max_expansions:
            # scrape the wanted cards but cap each card's expansions
            report = _scrape_capped(
                scraper, wants, max_expansions, sink, product_filter)
        else:
            report = scraper.scrape(
                wants, sink=sink, product_filter=product_filter)
    finally:
        scraper.close()

    counts = market_db.stats(conn)
    conn.close()

    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    elapsed = time.monotonic() - started
    _log.info(
        "Done in %.0fs — saved %d product(s) / %d offer(s) this run. DB now: "
        "%d cards, %d products, %d offers, %d sellers (%s)",
        elapsed, saved["products"], saved["offers"],
        counts["cards"], counts["products"], counts["offers"], counts["sellers"], args.db)
    return 0


def _scrape_capped(scraper, wants, max_expansions, sink, product_filter) -> dict:
    """Scrape each card but keep only the first ``max_expansions`` expansions."""
    from dataclasses import asdict

    card_reports: list[dict] = []
    for index, wanted in enumerate(wants, start=1):
        products = scraper.search_expansions(wanted.name)[:max_expansions]
        _log.info(
            "Card %r (%d/%d): %d expansion(s) (capped)",
            wanted.name, index, len(wants), len(products))
        expansions: list[dict] = []
        for product in products:
            if not product_filter(product):
                _log.info("Skipping already-scraped product: %s", product.url)
                continue
            offers = scraper.scrape_offers(product)
            sink(product, offers)
            expansions.append({**asdict(product), "offer_count": len(offers)})
        card_reports.append({"query": wanted.name, "wanted": wanted.quantity, "expansions": expansions})
    return {"cards": card_reports}


if __name__ == "__main__":
    raise SystemExit(main())
