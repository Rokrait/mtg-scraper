#!/usr/bin/env python3
"""Scrape the EDHREC Commander combo database (https://edhrec.com/combos).

Writes a resumable JSON checkpoint (rewritten atomically after every page), so
re-running continues on the next page of each unfinished colour. ``--fresh``
starts over, ``--colors azorius,simic`` limits the run. At the end each colour
prints its scraped/expected count; below 98 % is flagged.

The data source is the static JSON on ``json.edhrec.com`` (see
``mtg.deck.scrapers.edhrec_combos``). The checkpoint is ingested into
mtg-db with ``python3 -m mtg_artdb ingest-combos --source edhrec`` or together
with mtgpics via ``python3 -m mtg_artdb refresh-combos``.

Examples from the repository root::

    # scrape every colour (~72k combos; resumable)
    PYTHONPATH=. .venv/bin/python scripts/scrape_edhrec_combos.py

    # quick smoke run for one colour
    PYTHONPATH=. .venv/bin/python scripts/scrape_edhrec_combos.py --colors colorless

    # first two pages only, then resume later
    PYTHONPATH=. .venv/bin/python scripts/scrape_edhrec_combos.py --max-pages 2
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from mtg.deck.scrapers.edhrec_combos import (
    COLOR_SLUGS,
    DEFAULT_OUTPUT,
    scrape,
    summary_line,
)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--output", type=Path, default=DEFAULT_OUTPUT,
        help=f"output JSON checkpoint (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--colors", default="",
        help="comma-separated colour identities to scrape (default: all 32)",
    )
    parser.add_argument(
        "--delay", type=float, default=1.0,
        help="seconds between page requests (default: 1.0)",
    )
    parser.add_argument(
        "--timeout", type=float, default=30.0,
        help="per-request timeout in seconds (default: 30)",
    )
    parser.add_argument(
        "--max-pages", type=int, default=None,
        help="scrape at most N pages this run (default: until each colour is done)",
    )
    parser.add_argument(
        "--fresh", action="store_true",
        help="ignore an existing checkpoint and rescrape everything",
    )
    parser.add_argument("--verbose", action="store_true", help="debug logging")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    colors = [part.strip() for part in args.colors.split(",") if part.strip()]
    unknown = [slug for slug in colors if slug not in COLOR_SLUGS]
    if unknown:
        parser.error(f"unknown colour identities: {', '.join(unknown)}")

    data = scrape(
        args.output,
        colors=colors or None,
        delay=args.delay,
        timeout=args.timeout,
        max_pages=args.max_pages,
        fresh=args.fresh,
    )

    summaries = data.get("color_summaries") or {}
    print("EDHREC completeness:")
    for slug in colors or COLOR_SLUGS:
        summary = summaries.get(slug)
        if summary:
            print(f"  {summary_line(summary)}")
        else:
            print(f"  {slug} not started")
    print(
        f"{data['count']} combos across "
        f"{sum(1 for s in summaries.values() if s.get('complete'))} completed colour(s)"
        f" -> {args.output}"
    )


if __name__ == "__main__":
    main()
