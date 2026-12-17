#!/usr/bin/env python3
"""Scrape offers for a wants file and run the Shopping Wizard in one job.

Wrapper used by the mtg-builder Buy lists page (market_service.py / market.ts):
it runs ``scrape_cardmarket_offers.py`` for the given wants file, then
``shopping_wizard.py`` with ``--shipping-from-db`` and writes the JSON plan.

The wants file may be a plain text wants list or a JSON file with optional
``printings`` per card (see docs/shopping-wizard.md). Run it from mtg-scraper.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wants-file", type=Path, required=True)
    parser.add_argument("--plan-out", type=Path, required=True)
    parser.add_argument(
        "--db", type=Path, default=Path("var/output/cardmarket_offers.db"))
    parser.add_argument("--delay", type=float, default=2.0)
    parser.add_argument("--max-age-hours", type=float, default=None)
    parser.add_argument("--max-expansions", type=int, default=5)
    parser.add_argument("--estimate", action="store_true")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--skip-scrape", action="store_true")
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--launch-chrome", action="store_true")
    parser.add_argument("--chrome-cdp-url")
    parser.add_argument("--chrome-user-data-dir")
    parser.add_argument("--no-shipping-from-db", action="store_true")
    parser.add_argument("--languages", default=None)
    return parser


def _run(command: list[str], label: str) -> int:
    print(f"[wizard] {label}: {' '.join(command)}", flush=True)
    return subprocess.run(command, cwd=str(REPO), check=False).returncode


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    wants = args.wants_file
    if not wants.is_file():
        print(f"error: wants file not found: {wants}", file=sys.stderr)
        return 2

    if not args.skip_scrape:
        scrape = [
            sys.executable, str(SCRIPTS / "scrape_cardmarket_offers.py"),
            "--wants-file", str(wants),
            "--db", str(args.db),
            "--delay", str(args.delay),
            "--max-expansions", str(args.max_expansions),
        ]
        if args.max_age_hours is not None:
            scrape += ["--max-age-hours", str(args.max_age_hours)]
        if args.estimate:
            scrape.append("--estimate")
        if args.refresh:
            scrape.append("--refresh")
        if args.chrome_user_data_dir:
            scrape += ["--chrome-user-data-dir", str(args.chrome_user_data_dir)]
        if args.chrome_cdp_url:
            scrape += ["--browser", "--chrome-cdp-url", str(args.chrome_cdp_url)]
        elif args.browser:
            scrape.append("--browser")
        if args.launch_chrome:
            scrape.append("--launch-chrome")
        code = _run(scrape, "scraping offers")
        if code:
            print(f"[wizard] offer scrape failed with exit code {code}", file=sys.stderr)
            return code

    plan = [
        sys.executable, str(SCRIPTS / "shopping_wizard.py"),
        "--wants-file", str(wants),
        "--db", str(args.db),
        "--output", str(args.plan_out),
    ]
    if not args.no_shipping_from_db:
        plan.append("--shipping-from-db")
    if args.languages:
        plan += ["--languages", args.languages]
    return _run(plan, "computing plan")


if __name__ == "__main__":
    raise SystemExit(main())
