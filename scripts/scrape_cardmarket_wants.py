#!/usr/bin/env python3
"""Export your Cardmarket wants lists as decklists.

Each saved wants list is written to ``export/<list>.json`` as a JSON wants file
(``--export-format txt`` writes a ``qty name`` decklist instead), overwriting the
previous file.  A want limited to expansions carries ``printings``: the exact
Cardmarket links of those expansions, any mix of which may cover its copies.
Examples from the repository root::

    # scrape every saved list; one decklist per list under export/
    PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_wants.py \
        --launch-chrome --output var/output/cardmarket_wants.json

    # only the lists named "new" and "next", into another directory
    PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_wants.py \
        --list new --list next --launch-chrome \
        --export-dir export --output var/output/cardmarket_wants.json

The wants pages need a login, so run with a Chrome profile that is logged in to
Cardmarket (copy your real profile once with --copy-chrome-profile).  The
scraper logs itself in by submitting the login form that Chrome's password
manager has already filled from the saved credentials; if nothing is saved it
opens the window and waits for you to log in.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
from pathlib import Path

from mtg.deck.scrapers.cardmarket_base import (
    DEFAULT_CHROME_PROFILE,
    copy_chrome_profile,
    reset_chrome_profile,
)
from mtg.deck.scrapers.cardmarket_shopping import CardmarketShoppingScraper
from mtg.deck.scrapers.cardmarket_wants import (
    WANTS_URL,
    CardmarketWantsScraper,
)
from mtg.deck.scrapers.cardmarket_wants_export import build_wants_json, database_lookup

_log = logging.getLogger(__name__)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=WANTS_URL, help="wants page URL (default: %(default)s)")
    parser.add_argument(
        "--list", action="append", default=[], dest="lists", metavar="NAME",
        help="scrape only the named wants list(s); repeatable (default: every list)")
    parser.add_argument("--name", help="only wants whose name matches this text (adds name=…)")
    parser.add_argument(
        "--filter", action="append", default=[], metavar="KEY=VALUE",
        help="extra wants-page query parameter (repeatable)")
    parser.add_argument(
        "--output", type=Path, default=Path("var/output/cardmarket_wants.txt"),
        help="output path; .json writes the full report, anything else writes qty<TAB>name "
             "(default: %(default)s)")
    parser.add_argument(
        "--export-dir", type=Path, default=Path("export"),
        help="write one decklist (qty name, sorted) per wants list into this directory, "
             "overwriting existing files (default: %(default)s)")
    parser.add_argument(
        "--export-format", choices=("json", "txt"), default="json",
        help="json: wants file with the exact printings of expansion-limited wants; "
             "txt: plain 'qty name' decklist (default: %(default)s)")
    parser.add_argument(
        "--db", type=Path, default=Path("var/output/cardmarket_offers.db"),
        help="offers DB whose known products resolve a want's expansions to links "
             "(default: %(default)s)")
    parser.add_argument(
        "--no-live-search", action="store_true",
        help="never search Cardmarket for expansions missing from --db; such wants "
             "are listed under 'unresolved' instead")
    parser.add_argument(
        "--no-export", action="store_true",
        help="do not write the per-list files")
    parser.add_argument(
        "--max-pages", type=int, default=0,
        help="read only the first N pages; 0 means all (default: %(default)s)")
    parser.add_argument(
        "--delay", type=float, default=2.0,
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
        "--chrome-profile-name", default="Default",
        help="profile inside --chrome-source-profile to copy (default: %(default)s; "
             "for example Profile 1)")
    parser.add_argument(
        "--browser-wait", type=float, default=5.0,
        help="seconds to wait after each navigation before reading (default: %(default)s)")
    parser.add_argument(
        "--challenge-wait", type=float, default=180.0,
        help="seconds to leave the browser open for the Cloudflare check or manual login "
             "(0 means indefinitely; default: %(default)s)")
    parser.add_argument("--verbose", action="store_true")
    return parser


class _LiveSearch:
    """Search Cardmarket for a card's expansions, opening the browser only when asked."""

    def __init__(self, args: argparse.Namespace) -> None:
        self._args = args
        self._scraper: CardmarketShoppingScraper | None = None

    def lookup(self, card_name: str):
        if self._scraper is None:
            args = self._args
            self._scraper = CardmarketShoppingScraper(
                use_browser=True,
                browser_headless=args.headless,
                browser_profile=args.browser_profile,
                browser_wait=args.browser_wait,
                challenge_wait=args.challenge_wait,
                chrome_executable=args.chrome_executable,
                chrome_cdp_url=args.chrome_cdp_url or (
                    "http://127.0.0.1:9222" if args.launch_chrome else None),
                launch_chrome=args.launch_chrome,
                chrome_user_data_dir=args.chrome_user_data_dir)
        _log.info("Searching Cardmarket for the expansions of %r", card_name)
        return self._scraper.search_expansions(card_name)

    def close(self) -> None:
        if self._scraper is not None:
            self._scraper.close()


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
        copy_chrome_profile(
            args.chrome_source_profile, args.chrome_user_data_dir, args.chrome_profile_name)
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
        list_names=args.lists,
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

    if not args.no_export:
        args.export_dir.mkdir(parents=True, exist_ok=True)
        live = None if args.no_live_search else _LiveSearch(args)
        lookups = [database_lookup(args.db)] + ([live.lookup] if live else [])
        try:
            for wants_list in report["lists"]:
                slug = re.sub(r"[^a-zA-Z0-9]+", "-", wants_list["name"]).strip("-") or "list"
                if args.export_format == "txt":
                    path = args.export_dir / f"{slug}.txt"
                    path.write_text(wants_list["decklist"], encoding="utf-8")
                else:
                    path = args.export_dir / f"{slug}.json"
                    wants_json = build_wants_json(
                        wants_list, lookups, scraped_at=report["scraped_at"])
                    path.write_text(
                        json.dumps(wants_json, indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8")
                    restricted = sum(1 for card in wants_json["cards"] if "printings" in card)
                    _log.info(
                        "List %r: %d wants limited to expansions, %d unresolved",
                        wants_list["name"], restricted, len(wants_json["unresolved"]))
                _log.info("Wrote list %r to %s", wants_list["name"], path)
        finally:
            if live:
                live.close()

    for wants_list in report["lists"]:
        _log.info(
            "List %r: %d wants (%d cards)",
            wants_list["name"], wants_list["count"], wants_list["total_cards"])
    _log.info(
        "Wrote %d lists, %d wants (%d cards) to %s",
        len(report["lists"]), report["count"], report["total_cards"], args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
