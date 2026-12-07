#!/usr/bin/env python3
"""Price every Cardmarket precon product with the Shopping Wizard's filters.

The category scrape (``scrape_cardmarket_precons.py``) records each product's
unfiltered "From" price.  This command opens the product pages themselves with
the same buyer filters the Shopping Wizard uses (seller country/type/reputation,
language; a sealed product has no condition), and adds Cardmarket's Price Trend,
30-days average and unfiltered "From".

Examples from the repository root::

    PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precon_prices.py \
        --launch-chrome --refresh-catalog

    # only products whose name matches, while keeping both complete prices
    PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precon_prices.py \
        --launch-chrome --match "Enduring Enchantments"

Output is ``var/output/cardmarket_precon_prices.json`` (resumable, atomic).
Shipping is not included in any price.  The output's ``complete`` flag is true
only after a full run in which no product failed; a subset run never overwrites
the prices of products it did not visit. A completed full run with
--refresh-catalog also updates the sibling mtg-db databases.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

from mtg.deck.scrapers.cardmarket_base import (
    DEFAULT_CHROME_PROFILE,
    copy_chrome_profile,
    reset_chrome_profile,
)
from mtg.deck.scrapers.cardmarket_precon_prices import (
    CardmarketPreconPriceScraper,
    PriceTarget,
    load_catalog_products,
    load_product_urls,
    match_products,
    scrape_prices,
)
from mtg.deck.scrapers.cardmarket_shopping import DEFAULT_OFFER_FILTERS

_log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CATALOG = Path("var/output/cardmarket_preconstructed_decks.json")
DEFAULT_OUTPUT = Path("var/output/cardmarket_precon_prices.json")


def _parse_filters(values: list[str]) -> list[tuple[str, str]] | None:
    """The wizard defaults with ``KEY=VALUE`` overrides (``None`` = defaults)."""
    if not values:
        return None
    overrides: dict[str, str] = {}
    for item in values:
        key, separator, value = item.partition("=")
        key = key.strip()
        if not separator or not key:
            raise SystemExit(f"error: --filters must be KEY=VALUE, got: {item!r}")
        overrides[key] = value.strip()
    filters: list[tuple[str, str]] = []
    for key, value in DEFAULT_OFFER_FILTERS:
        filters.append((key, overrides.pop(key, value)))
    filters.extend(overrides.items())
    return filters


def catalog_staging_path(catalog: Path) -> Path:
    """Where a catalog refresh is written before it replaces the live catalog."""
    catalog = Path(catalog)
    return catalog.with_name(f".{catalog.stem}.refresh{catalog.suffix}")


def _staging_is_resumable(staging: Path) -> bool:
    """An unfinished earlier refresh continues instead of starting over."""
    if not staging.exists():
        return False
    try:
        data = json.loads(staging.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return data.get("complete") is not True


def _promote_staging(staging: Path, catalog: Path) -> bool:
    """Replace the live catalog with a complete refresh; keep it otherwise."""
    try:
        data = json.loads(staging.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _log.error("The refreshed catalog %s could not be read: %s", staging, exc)
        return False
    if data.get("complete") is not True:
        return False
    staging.replace(catalog)
    products = sum(len(entry.get("products", [])) for entry in data.get("expansions", []))
    _log.info(
        "Precon catalog refreshed: %d products in %d expansions -> %s",
        products, len(data.get("expansions", [])), catalog)
    return True


def _refresh_catalog(args: argparse.Namespace) -> bool:
    """Re-scrape the category listing from scratch before reading the catalog.

    The category scraper skips expansions its checkpoint marks as scraped, so a
    real refresh needs ``--fresh``.  ``--fresh`` empties its output first, so the
    refresh writes to a staging file next to the catalog and only replaces the
    live catalog (which ``mtg-db ingest-precon`` also reads) once the refresh is
    complete.  An interrupted refresh keeps the old catalog and resumes from the
    staging file on the next ``--refresh-catalog``.  Returns ``True`` when the
    live catalog was replaced.
    """
    script = REPO_ROOT / "scripts" / "scrape_cardmarket_precons.py"
    catalog = args.catalog.resolve()
    staging = catalog_staging_path(catalog)
    command = [
        sys.executable, str(script),
        "--output", str(staging),
        "--delay", str(args.delay),
    ]
    if _staging_is_resumable(staging):
        _log.info("Resuming the unfinished catalog refresh in %s", staging)
    else:
        command.append("--fresh")
    for flag in ("--browser", "--headless", "--launch-chrome"):
        if getattr(args, flag[2:].replace("-", "_"), False):
            command.append(flag)
    for option, value in (
            ("--browser-profile", args.browser_profile),
            ("--chrome-executable", args.chrome_executable),
            ("--chrome-cdp-url", args.chrome_cdp_url),
            ("--chrome-user-data-dir", args.chrome_user_data_dir),
            ("--browser-wait", args.browser_wait),
            ("--challenge-wait", args.challenge_wait)):
        if value is not None:
            command.extend([option, str(value)])
    if args.verbose:
        command.append("--verbose")
    environment = dict(os.environ)
    environment["PYTHONPATH"] = os.pathsep.join(filter(None, (
        str(REPO_ROOT), environment.get("PYTHONPATH"))))
    _log.info("Refreshing the precon catalog first: %s", " ".join(command))
    subprocess.run(command, cwd=REPO_ROOT, env=environment, check=True)
    return _promote_staging(staging, catalog)


def _ingest_prices(args: argparse.Namespace) -> None:
    db_repo = REPO_ROOT.parent / "mtg-db"
    if not (db_repo / "mtg_artdb").is_dir():
        raise FileNotFoundError(f"expected the mtg-db checkout at {db_repo}")
    _log.info("Loading the refreshed catalog and prices into mtg-db")
    subprocess.run(
        [
            sys.executable, "-m", "mtg_artdb", "ingest-precon", "--update-cardmarket",
            "--cardmarket", str(args.catalog.resolve()), "--prices", str(args.output.resolve()),
        ],
        cwd=db_repo,
        check=True,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--catalog", type=Path, default=DEFAULT_CATALOG,
        help="precon category-scrape checkpoint with the product URLs "
             "(default: %(default)s)")
    parser.add_argument(
        "--refresh-catalog", action="store_true",
        help="refresh the category before pricing and update mtg-db after a complete full run")
    parser.add_argument(
        "--no-ingest", action="store_true",
        help="with --refresh-catalog, save the scrape files without updating mtg-db")
    parser.add_argument(
        "--products", type=Path,
        help="file with one precon product URL per line (prices only these; "
             "metadata from --catalog when the URL is listed there)")
    parser.add_argument(
        "--match", metavar="TEXT",
        help="only products whose URL, name or expansion contains TEXT")
    parser.add_argument(
        "--output", type=Path, default=DEFAULT_OUTPUT,
        help="price checkpoint JSON (default: %(default)s)")
    parser.add_argument(
        "--max-age-days", type=float, default=0,
        help="skip products priced more recently than this; 0 re-reads all "
             "(default: %(default)s)")
    parser.add_argument(
        "--filters", action="append", default=[], metavar="KEY=VALUE",
        help="override a buyer filter for this run (repeatable); defaults to the "
             "Shopping Wizard's DEFAULT_OFFER_FILTERS")
    parser.add_argument(
        "--delay", type=float, default=2.0,
        help="minimum seconds between Cardmarket requests (default: %(default)s)")
    parser.add_argument(
        "--browser", action="store_true",
        help="use one persistent Playwright session (needed for protected pages)")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--browser-profile", help="logged-in Chromium profile directory")
    parser.add_argument("--chrome-executable", help="installed Chrome executable")
    parser.add_argument("--chrome-cdp-url", help="attach to a running debug Chrome")
    parser.add_argument(
        "--launch-chrome", action="store_true",
        help="launch installed Chrome and close it when the scrape finishes")
    parser.add_argument(
        "--chrome-user-data-dir", default=DEFAULT_CHROME_PROFILE,
        help="persistent profile for --launch-chrome (default: %(default)s)")
    parser.add_argument("--copy-chrome-profile", action="store_true")
    parser.add_argument("--reset-chrome-profile", action="store_true")
    parser.add_argument("--chrome-source-profile")
    parser.add_argument(
        "--chrome-profile-name", default="Default",
        help="profile inside --chrome-source-profile to copy (default: %(default)s; "
             "for example Profile 1)")
    parser.add_argument("--browser-wait", type=float, default=5.0)
    parser.add_argument("--challenge-wait", type=float, default=180.0)
    parser.add_argument("--verbose", action="store_true")
    return parser


def _targets(args: argparse.Namespace) -> list[PriceTarget]:
    catalog: list[PriceTarget] = []
    if args.catalog.exists():
        catalog = load_catalog_products(args.catalog)
    if args.products:
        by_url = {target.url: target for target in catalog}
        try:
            urls = load_product_urls(args.products)
        except ValueError as error:
            raise SystemExit(f"error: {args.products}: {error}") from None
        targets = [by_url.get(url, PriceTarget(url)) for url in urls]
    else:
        if not catalog:
            raise SystemExit(
                f"error: no products in {args.catalog}; run with --refresh-catalog "
                "or pass --products")
        targets = catalog
    if args.match:
        targets = match_products(targets, args.match)
    if not targets:
        raise SystemExit("error: no products matched")
    return targets


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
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

    if args.refresh_catalog:
        try:
            refreshed = _refresh_catalog(args)
        except subprocess.CalledProcessError as exc:
            _log.error(
                "The precon catalog refresh failed (exit %s); the previous catalog is "
                "kept. Run --refresh-catalog again to resume it.", exc.returncode)
            return 1
        if not refreshed:
            _log.error(
                "The precon catalog refresh did not finish (see the log above, e.g. a "
                "challenge or login stop); the previous catalog %s is kept. Run "
                "--refresh-catalog again to resume the refresh.", args.catalog)
            return 1

    targets = _targets(args)
    filters = _parse_filters(args.filters)
    scraper = CardmarketPreconPriceScraper(
        offer_filters=filters,
        delay=args.delay,
        use_browser=args.browser or args.launch_chrome or bool(args.chrome_cdp_url),
        browser_headless=args.headless,
        browser_profile=args.browser_profile,
        browser_wait=args.browser_wait,
        challenge_wait=args.challenge_wait,
        chrome_executable=args.chrome_executable,
        chrome_cdp_url=args.chrome_cdp_url or (
            "http://127.0.0.1:9222" if args.launch_chrome else None),
        launch_chrome=args.launch_chrome,
        chrome_user_data_dir=args.chrome_user_data_dir)

    full_run = not args.products and not args.match
    try:
        data = scrape_prices(
            scraper, targets, args.output,
            max_age_days=args.max_age_days,
            full_run=full_run)
    finally:
        scraper.close()

    products = data["products"]
    priced = sum(1 for record in products.values() if record.get("status") == "ok")
    no_offers = sum(
        1 for record in products.values()
        if record.get("status") == "no-offers-with-filters")
    failed = sum(
        1 for record in products.values()
        if record.get("status") in ("challenge", "error"))
    _log.info(
        "Wrote %d product(s) to %s: %d ok, %d no offers with filters, %d failed "
        "(complete=%s; shipping not included)",
        len(products), args.output, priced, no_offers, failed, data["complete"])
    if args.refresh_catalog and full_run and not args.no_ingest:
        if not data["complete"]:
            _log.error("Price scrape incomplete. Resume it before loading prices into mtg-db.")
            return 1
        try:
            _ingest_prices(args)
        except (OSError, subprocess.CalledProcessError) as exc:
            _log.error("Could not update mtg-db: %s. The scrape files were saved.", exc)
            return 1
        return 0
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
