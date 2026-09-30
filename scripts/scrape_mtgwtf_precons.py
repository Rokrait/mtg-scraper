#!/usr/bin/env python3
"""Scrape every preconstructed decklist from https://mtg.wtf/deck.

Produces a resumable JSON checkpoint (rewritten atomically after every deck), so
re-running continues where it left off. Use ``--fresh`` to start over.

Examples from the repository root::

    # fetch only the index (deck list) without visiting each deck page
    PYTHONPATH=. .venv/bin/python scripts/scrape_mtgwtf_precons.py --index-only

    # scrape everything
    PYTHONPATH=. .venv/bin/python scripts/scrape_mtgwtf_precons.py

    # small test runs
    PYTHONPATH=. .venv/bin/python scripts/scrape_mtgwtf_precons.py --limit 5
    PYTHONPATH=. .venv/bin/python scripts/scrape_mtgwtf_precons.py --set DSC --type "Commander Deck"
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from mtg.deck.scrapers.mtgwtf_precons import DEFAULT_OUTPUT, scrape


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT,
                        help=f"output JSON (default: {DEFAULT_OUTPUT})")
    parser.add_argument("--delay", type=float, default=1.0,
                        help="seconds between deck requests (default: 1.0)")
    parser.add_argument("--timeout", type=float, default=30.0,
                        help="per-request timeout in seconds (default: 30)")
    parser.add_argument("--limit", type=int, default=None,
                        help="scrape at most N unscraped decks this run")
    parser.add_argument("--set", dest="sets", default="",
                        help="only decks in these set codes (comma-separated, e.g. DSC,LTC)")
    parser.add_argument("--type", dest="types", default="",
                        help="only these product types (comma-separated, e.g. 'Commander Deck')")
    parser.add_argument("--deck-types-only", action="store_true",
                        help="keep only real preconstructed deck types (drop Box Sets, Jumpstart, Toolkits, …)")
    parser.add_argument("--fresh", action="store_true",
                        help="ignore an existing checkpoint and rescrape everything")
    parser.add_argument("--index-only", action="store_true",
                        help="only fetch/parse the index; do not visit deck pages")
    parser.add_argument("--verbose", action="store_true", help="debug logging")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    data = scrape(
        args.output,
        delay=args.delay,
        timeout=args.timeout,
        limit=args.limit,
        sets={s.strip().upper() for s in args.sets.split(",") if s.strip()},
        types={t.strip().lower() for t in args.types.split(",") if t.strip()},
        deck_types_only=args.deck_types_only,
        fresh=args.fresh,
        index_only=args.index_only,
    )
    scraped = sum(1 for deck in data["decks"] if deck.get("scraped"))
    print(f"{len(data['decks'])} decks, {scraped} scraped -> {args.output}")


if __name__ == "__main__":
    main()
