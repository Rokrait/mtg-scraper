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

    # exact printings: one Cardmarket link per line, a repeated link = 1 more copy
    PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_offers.py \
        --links-file export/auction.txt --launch-chrome

A rescrape only re-reads each card's ``--top-expansions`` cheapest printings
(default 5, by the last scrape's cheapest English offer) plus new printings and
the products of any ``--keep-plan`` file: an expensive printing does not become
the cheapest within hours, and skipping it saves ~40% of the pages.  The first
scrape of a card always reads every printing; ``--top-expansions 0`` does too.

A links file needs no search: each ``/Products/Singles/<expansion>/<card>``
link is opened directly with the buyer filters.  A ``/Cards/<card>`` link
(any printing) is searched like a ``--wants-file`` name.  The wants file may
also use semicolon rows, ``qty;name[;link]``: a name with commas stays intact
and a row with a link is scraped as that exact printing while a row without a
link searches every expansion.  A ``.json`` wants file may list several
``printings`` per card; all of them are scraped as alternatives for the same
copies.

Each scrape adds a timestamped snapshot of a product's offers; older
snapshots are kept for price history.  Products scraped within
``--max-age-hours`` (default 12) are skipped, so a run started the next day
re-scrapes everything while an interrupted run resumes.

The pages need a login; run with a copied, logged-in Chrome profile
(``--copy-chrome-profile`` from any Cardmarket script) just like the other
Cardmarket scrapers.
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from datetime import timedelta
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
    WantedLink,
    parse_links,
    split_wants,
)
from mtg.deck.scrapers.cardmarket_user_offers import (
    WantedCard,
    load_wants_file,
    normalize_card_name,
)

_log = logging.getLogger(__name__)

DEFAULT_MAX_AGE_HOURS = 12.0
ESTIMATE_MAX_AGE_DAYS = 14


def _max_age(args: argparse.Namespace) -> timedelta:
    """How old a scrape may be before it is read again (an explicit value wins)."""
    if args.max_age_hours is not None:
        return timedelta(hours=args.max_age_hours)
    if args.estimate:
        return timedelta(days=ESTIMATE_MAX_AGE_DAYS)
    return timedelta(hours=DEFAULT_MAX_AGE_HOURS)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--wants-file", type=Path,
        help="wants file with 'qty name' lines, 'qty;name[;link]' rows, or a .json "
             "list with alternative 'printings' (a row without links searches every "
             "expansion)")
    parser.add_argument(
        "--links-file", type=Path,
        help="file with one Cardmarket card link per line (exact printings; a repeated "
             "link means one more copy)")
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
        "--max-expansions", type=int, default=5,
        help="only the N cheapest expansions per card (the search lists them by "
             "price); 0 means every expansion (default: %(default)s)")
    parser.add_argument(
        "--max-age-hours", type=float, default=None,
        help="re-scrape products whose last scrape is older than this; younger ones "
             "are skipped so an interrupted run resumes (default: "
             f"{DEFAULT_MAX_AGE_HOURS:g}, or {ESTIMATE_MAX_AGE_DAYS} days with --estimate)")
    parser.add_argument(
        "--estimate", action="store_true",
        help="quick price estimate: keep every card/product scraped within the last "
             f"{ESTIMATE_MAX_AGE_DAYS} days and only read what is missing or older, so "
             "an earlier (even days old) run is continued instead of started again. "
             "Prices may be stale: before buying, scrape without it (or use "
             "`just refresh`/`just add`) so the cart gets current offers")
    parser.add_argument(
        "--top-expansions", type=int, default=5,
        help="on a rescrape, only re-read each card's N cheapest printings (plus new "
             "ones); 0 re-reads every printing (default: %(default)s)")
    parser.add_argument(
        "--keep-plan", type=Path, action="append", default=[], metavar="PLAN_JSON",
        help="always re-read the products of this wizard plan (repeatable)")
    parser.add_argument(
        "--refresh", action="store_true",
        help="re-scrape every product regardless of --max-age-hours")
    parser.add_argument(
        "--reset", action="store_true",
        help="delete the DB before scraping (this also deletes the price history)")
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
    parser.add_argument(
        "--chrome-profile-name", default="Default",
        help="profile inside --chrome-source-profile to copy (default: %(default)s; "
             "for example Profile 1)")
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


def _load_wants(args: argparse.Namespace) -> tuple[list[WantedCard], list[WantedLink]]:
    """Read name wants and exact-printing links from the wants file and --card."""
    cards: list[WantedCard] = [WantedCard(name, 1) for name in args.card if name.strip()]
    if args.wants_file:
        try:
            cards = load_wants_file(args.wants_file) + cards
        except ValueError as error:
            raise SystemExit(f"error: {args.wants_file}: {error}") from None
    try:
        wants, links = split_wants(cards)
    except ValueError as error:
        raise SystemExit(f"error: {args.wants_file or 'wants'}: {error}") from None
    # de-duplicate by normalized name so the same card is not scraped twice
    seen: set[str] = set()
    unique: list[WantedCard] = []
    for card in wants:
        key = normalize_card_name(card.name)
        if key and key not in seen:
            seen.add(key)
            unique.append(card)
    if args.max_cards:
        unique = unique[:args.max_cards]
        links = links[:args.max_cards]
    return unique, links


def _merge_links(*groups: list[WantedLink]) -> list[WantedLink]:
    """Combine link lists, adding the copies of a repeated link."""
    quantities: dict[str, int] = {}
    for group in groups:
        for link in group:
            quantities[link.url] = quantities.get(link.url, 0) + link.quantity
    return [WantedLink(url, quantity) for url, quantity in quantities.items()]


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

    wants, links = _load_wants(args)
    if args.links_file:
        try:
            file_links = parse_links(args.links_file.read_text(encoding="utf-8"))
        except ValueError as error:
            raise SystemExit(f"error: {args.links_file}: {error}") from None
        if args.max_cards:
            file_links = file_links[:args.max_cards]
        links = _merge_links(links, file_links)
    if not wants and not links:
        raise SystemExit("error: pass --wants-file, --links-file and/or --card")

    use_browser = args.browser or args.launch_chrome or bool(args.chrome_cdp_url)
    if not use_browser:
        _log.warning(
            "No --browser/--launch-chrome given: offer pages need a logged-in browser and "
            "'Show more results', so only the first batch of offers will be read.")

    if args.reset and args.db.exists():
        args.db.unlink()
    conn = market_db.connect(args.db)

    # Every scrape adds a timestamped snapshot; only stale products are re-read.
    max_age = _max_age(args)
    if args.estimate:
        _log.info("Estimate mode: keeping offers scraped within %d days; prices may be "
                  "stale, scrape without --estimate before buying", ESTIMATE_MAX_AGE_DAYS)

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
    saved = {"products": 0, "offers": 0, "skipped_expensive": 0}
    started = time.monotonic()

    def sink(product, offers, card_id: int | None = None) -> None:
        # Rows without a seller or price cannot be bought; drop them.  Rows
        # whose cart button is greyed out (no shipping to the buyer's country)
        # are kept with buyable=0 so the seller is remembered as unbuyable.
        usable = [offer for offer in offers if offer.seller and offer.price_eur is not None]
        if card_id is None:
            card_id = market_db.upsert_card(
                conn, product.card_name, normalize_card_name(product.card_name))
        _, count = market_db.save_offers(
            conn, card_id=card_id, card_name=product.card_name,
            expansion=product.expansion, url=product.url, offers=usable)
        saved["products"] += 1
        saved["offers"] += count

    keep_urls = {
        item["url"] for plan_path in args.keep_plan
        for order in json.loads(plan_path.read_text(encoding="utf-8"))["sellers"]
        for item in order["items"]}
    cheapest: dict[str, set[str]] = {}

    def product_filter(product) -> bool:
        if not args.refresh and market_db.product_scraped(conn, product.url, max_age=max_age):
            if market_db.product_has_buyable_offers(conn, product.url):
                return False
            _log.info("Re-scraping %s: its last snapshot has no buyable offers", product.url)
            return True
        if (args.top_expansions and product.url not in keep_urls
                and market_db.product_scraped(conn, product.url)):
            key = normalize_card_name(product.card_name)
            # Do not prune a card that has no usable offers at all: all its
            # printings must be re-read to recover from a bad snapshot.
            if not market_db.card_has_buyable_offers(conn, key):
                return True
            if key not in cheapest:
                cheapest[key] = set(market_db.cheapest_products(
                    conn, key, args.top_expansions))
            if product.url not in cheapest[key]:
                _log.info("Skipping printing outside the %d cheapest: %s",
                          args.top_expansions, product.url)
                saved["skipped_expensive"] += 1
                return False
        return True

    def on_search(wanted, products) -> None:
        card_id = market_db.upsert_card(conn, wanted.name, normalize_card_name(wanted.name))
        unlisted = market_db.mark_listed(conn, card_id, [product.url for product in products])
        if unlisted:
            _log.info("  %d stored product(s) of %r are no longer listed; ignoring them",
                      unlisted, wanted.name)

    report: dict = {}
    try:
        if links:
            # exact printings are always wanted: only skip fresh ones
            report["links"] = _scrape_links(
                scraper, conn, links, sink,
                # A fresh product whose snapshot has no buyable offer (for example
                # because the browser was not logged in) must be re-read.
                lambda product: args.refresh or not (
                    market_db.product_scraped(conn, product.url, max_age=max_age)
                    and market_db.product_has_buyable_offers(conn, product.url)))
            # /Cards/ links mean any printing: search them like wanted names
            wants = wants + report["links"].pop("any_printing")
        if not args.refresh:
            before = len(wants)
            wants = [
                wanted for wanted in wants
                if not (
                    market_db.card_scraped(
                        conn, normalize_card_name(wanted.name), max_age=max_age)
                    and market_db.card_has_buyable_offers(
                        conn, normalize_card_name(wanted.name)))]
            if before - len(wants):
                _log.info(
                    "Skipping %d card(s) with fresh, buyable offers (pass --refresh to "
                    "re-scrape)", before - len(wants))
        if max_expansions:
            # scrape the wanted cards but cap each card's expansions
            report.update(_scrape_capped(
                scraper, wants, max_expansions, sink, product_filter))
        elif wants:
            report.update(scraper.scrape(
                wants, sink=sink, product_filter=product_filter, on_search=on_search))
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
        "%d cards, %d products, %d current offers, %d sellers, %d offer rows incl. "
        "history (%s); %d expensive printing(s) not re-read",
        elapsed, saved["products"], saved["offers"],
        counts["cards"], counts["products"], counts["offers"], counts["sellers"],
        counts["offer_history"], args.db, saved["skipped_expensive"])
    return 0


def _scrape_links(scraper, conn, links, sink, product_filter) -> dict:
    """Scrape exact product links; resolve ``/Cards/`` links to card names.

    Returns ``{"products": [...], "any_printing": [WantedCard, ...]}``; the
    caller searches the ``any_printing`` cards like ``--wants-file`` names.
    """
    from mtg.deck.scrapers.cardmarket_shopping import Product

    products = [link for link in links if link.is_product]
    reports: list[dict] = []
    for index, link in enumerate(products, start=1):
        for url in link.urls:
            if not product_filter(Product(link.slug_name, "", url)):
                _log.info("Link %d/%d: skipping fresh product %s",
                          index, len(products), url)
                continue
            product, offers = scraper.scrape_product_link(url)
            # a product already stored under a searched card name stays with it
            sink(product, offers, card_id=market_db.product_card(conn, product.url))
            _log.info("Link %d/%d: %s [%s] — %d offer(s), want %d",
                      index, len(products), product.card_name, product.expansion,
                      len(offers), link.quantity)
            reports.append({"url": url, "card": product.card_name,
                            "expansion": product.expansion, "wanted": link.quantity,
                            "group": list(link.urls), "offer_count": len(offers)})

    resolved = market_db.card_link_names(conn)
    any_printing: list[WantedCard] = []
    for link in links:
        if link.is_product:
            continue
        name = resolved[link.url][0] if link.url in resolved else scraper.card_link_name(link.url)
        card_id = market_db.upsert_card(conn, name, normalize_card_name(name))
        market_db.save_card_link(conn, link.url, card_id)
        _log.info("Link %s means any printing of %r", link.url, name)
        any_printing.append(WantedCard(name, link.quantity))
    return {"products": reports, "any_printing": any_printing}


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
