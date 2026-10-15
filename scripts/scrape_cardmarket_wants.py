#!/usr/bin/env python3
"""Export your Cardmarket wants list as a wants file for the seller search.

Examples from the repository root::

    PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_wants.py \
        --launch-chrome \
        --output var/output/cardmarket_wants.txt

    # only wants whose name contains "new"
    PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_wants.py \
        --name new --launch-chrome \
        --output var/output/cardmarket_wants_new.txt

The wants page needs a login, so run with a Chrome profile that is logged in to
Cardmarket (copy your real profile once with --copy-chrome-profile).  If the
browser opens on the login page, log in there and the scraper reads the list
once it appears.
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from mtg.deck.scrapers.cardmarket_base import (
    DEFAULT_CHROME_PROFILE,
    copy_chrome_profile,
    reset_chrome_profile,
)
from mtg.deck.scrapers.cardmarket_wants import (
    WANTS_URL,
    CardmarketWantsScraper,
)

_log = logging.getLogger(__name__)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=WANTS_URL, help="wants page URL (default: %(default)s)")
    parser.add_argument("--name", help="only wants whose name matches this text (adds name=…)")
    parser.add_argument(
        "--filter", action="append", default=[], metavar="KEY=VALUE",
        help="extra wants-page query parameter (repeatable)")
    parser.add_argument(
        "--output", type=Path, default=Path("var/output/cardmarket_wants.txt"),
        help="output path; .json writes the full report, anything else writes qty<TAB>name "
             "(default: %(default)s)")
    parser.add_argument(
        "--max-pages", type=int, default=0,
        help="read only the first N pages; 0 means all (default: %(default)s)")
    parser.add_argument(
        "--delay", type=float, default=1.0,
        help="minimum seconds between Cardmarket requests (default: %(default)s)")
    parser.add_argument(
        "--dump-html", type=Path,
        help="save each rendered page here to inspect the real markup")
    parser.add_argument(
        "--browser", action="store_true",
        help="use a Playwright Chromium session (needed for the logged-in wants page)")
    parser.add_argument(
        "--headless", action="store_true",
        help="run the browser headlessly; headed mode is required to log in")
    parser.add_argument(
        "--browser-profile",
        help="Chromium profile directory for a browser session that is logged in")
    parser.add_argument(
        "--chrome-executable",
        help="installed Chrome executable; detected automatically when omitted")
    parser.add_argument(
        "--chrome-cdp-url",
        help="attach to a running Chrome started with remote debugging")
    parser.add_argument(
        "--launch-chrome", action="store_true",
        help="launch installed Chrome automatically and close it when done")
    parser.add_argument(
        "--chrome-user-data-dir", default=DEFAULT_CHROME_PROFILE,
        help="persistent profile directory for --launch-chrome (default: %(default)s)")
    parser.add_argument(
        "--copy-chrome-profile", action="store_true",
        help="copy your normal Chrome profile into --chrome-user-data-dir and exit; quit Chrome first")
    parser.add_argument(
        "--reset-chrome-profile", action="store_true",
        help="delete the persistent Chrome profile at --chrome-user-data-dir and exit")
    parser.add_argument(
        "--chrome-source-profile",
        help="override your normal Chrome user-data directory used by --copy-chrome-profile")
    parser.add_argument(
        "--browser-wait", type=float, default=5.0,
        help="seconds to wait after each navigation before reading (default: %(default)s)")
    parser.add_argument(
        "--challenge-wait", type=float, default=180.0,
        help="seconds to leave the browser open for the Cloudflare check or manual login "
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

    filters = _parse_filters(args.filter)
    if args.name:
        filters.setdefault("name", []).append(args.name)

    scraper = CardmarketWantsScraper(
        args.url,
        filters=filters,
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
        report = scraper.scrape()
    finally:
        scraper.close()

    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.suffix.lower() == ".json":
        args.output.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    else:
        args.output.write_text(report["text"], encoding="utf-8")

    _log.info(
        "Wrote %d wants (%d cards) to %s",
        report["count"], report["total_cards"], args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
