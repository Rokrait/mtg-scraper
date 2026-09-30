#!/usr/bin/env python3
"""Scrape the Magic combo database from https://www.mtgpics.com/combos.

Writes a resumable JSON checkpoint (rewritten atomically after every page), so
re-running continues on the next unscraped page. Use ``--fresh`` to start over.
The checkpoint is then ingested into mtg-db with ``python3 -m mtg_artdb
ingest-combos``.

Examples from the repository root::

    # scrape every page of the default search (Win/Lock/Infinite/Threat/…)
    PYTHONPATH=. .venv/bin/python scripts/scrape_mtgpics_combos.py

    # quick test run: first 2 pages only
    PYTHONPATH=. .venv/bin/python scripts/scrape_mtgpics_combos.py --max-pages 2

    # custom search query
    PYTHONPATH=. .venv/bin/python scripts/scrape_mtgpics_combos.py \
        --query 'infinite_search=1&class[infinite]=1&ordre=class'
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from mtg.deck.scrapers.mtgpics_combos import DEFAULT_OUTPUT, DEFAULT_QUERY, scrape


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT,
                        help=f"output JSON checkpoint (default: {DEFAULT_OUTPUT})")
    parser.add_argument("--query", default=DEFAULT_QUERY,
                        help="results query string without page_nb (default: all classes, rare_sel=M)")
    parser.add_argument("--delay", type=float, default=1.0,
                        help="seconds between page requests (default: 1.0)")
    parser.add_argument("--timeout", type=float, default=30.0,
                        help="per-request timeout in seconds (default: 30)")
    parser.add_argument("--max-pages", type=int, default=None,
                        help="scrape at most N pages this run (default: until the last page)")
    parser.add_argument("--fresh", action="store_true",
                        help="ignore an existing checkpoint and rescrape everything")
    parser.add_argument("--verbose", action="store_true", help="debug logging")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    data = scrape(
        args.output,
        query=args.query,
        delay=args.delay,
        timeout=args.timeout,
        max_pages=args.max_pages,
        fresh=args.fresh,
    )
    print(
        f"{data['count']} combos, pages {data.get('last_page_scraped')}"
        f"/{data.get('total_pages')} -> {args.output}"
    )


if __name__ == "__main__":
    main()
