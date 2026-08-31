#!/usr/bin/env python3
"""Import existing eBay JSONL records into the local SQLite database.

Usage::

    python ebay/import_to_db.py [--data ebay/data] [--db ebay/data/ebay.db]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

try:
    from .ebay_scraper import init_db, upsert_listing
except ImportError:  # direct execution: python ebay/import_to_db.py
    from ebay_scraper import init_db, upsert_listing  # type: ignore[no-redef]


LOCAL_DATA = Path(__file__).resolve().parent / "data"


def main() -> None:
    parser = argparse.ArgumentParser(description="Import scraped JSONL into SQLite")
    parser.add_argument("--data", type=Path, default=LOCAL_DATA, help="scraper output directory")
    parser.add_argument("--db", type=Path, default=LOCAL_DATA / "ebay.db", help="SQLite database")
    args = parser.parse_args()

    init_db(args.db)
    count = 0
    for path in sorted(args.data.rglob("items.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(line)
            except (TypeError, ValueError):
                continue
            upsert_listing(args.db, record)
            count += 1
    print(f"imported {count} record(s) into {args.db}")


if __name__ == "__main__":
    main()
