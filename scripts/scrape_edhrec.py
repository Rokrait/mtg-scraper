#!/usr/bin/env python3
"""Scrape EDHREC card and tag pages into JSON files (one file per page).

Output: ``var/output/edhrec/cards/<slug>.json`` and ``.../tags/<path>.json``;
``--raw`` also keeps EDHREC's untouched payload under ``raw/``. Pages EDHREC does not
have are listed in ``cards/_missing.jsonl`` / ``tags/_missing.jsonl``.

Three modes (combinable):

* explicit pages::

      --card https://edhrec.com/cards/garruks-uprising --tag https://edhrec.com/tags/tokens/budget

* ``--db-cards``: every commander-legal card of the mtg-db (slug built from the card
  name, e.g. "Talisman of Creativity" -> /cards/talisman-of-creativity); resumable.
* ``--all-tags``: every tag page of edhrec-links.tsv (base, colour, budget/expensive
  variants); resumable. ``--sitemap-only`` skips the generated (unverified) URLs.

Examples from the mtg-scraper directory::

    PYTHONPATH=. .venv/bin/python scripts/scrape_edhrec.py --db-cards --limit 25 --shuffle 1
    PYTHONPATH=. .venv/bin/python scripts/scrape_edhrec.py --all-tags --limit 25 --shuffle 1

    # normal run: resume (only pages without a file or not known-missing)
    PYTHONPATH=. .venv/bin/python scripts/scrape_edhrec.py --db-cards
    # force: re-scrape every page, including ones that already have a file
    PYTHONPATH=. .venv/bin/python scripts/scrape_edhrec.py --db-cards --force
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
from urllib.parse import urlparse

from mtg.deck.scrapers import edhrec_data as ed


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--card", action="append", default=[], metavar="URL_OR_SLUG",
                        help="card page (repeatable)")
    parser.add_argument("--tag", action="append", default=[], metavar="URL_OR_PATH",
                        help="tag page, e.g. tokens or tokens/mono-white/budget (repeatable)")
    parser.add_argument("--page", action="append", default=[], metavar="URL_OR_PATH",
                        help="plain list page, e.g. top/enchantments (repeatable)")
    parser.add_argument("--variants", action="store_true",
                        help="with --page/--tag: also scrape the sublinks (top: brackets, week/month; "
                             "tag: budget/expensive and the 32 colour identities); resumable")
    parser.add_argument("--db-cards", action="store_true", help="scrape every commander-legal card of the DB")
    parser.add_argument("--all-tags", action="store_true", help="scrape every tag page of the links file")
    parser.add_argument("--extra-tags", action="store_true",
                        help="scrape only the extra card-list tags (all-mana-rocks, game-changers); "
                             "no limit by default, -f/--refresh re-scrapes existing files")
    parser.add_argument("--status", action="store_true", help="show progress (done / missing / remaining) and exit")
    parser.add_argument("--sitemap-only", action="store_true", help="with --all-tags: only pages listed in the sitemap")
    parser.add_argument("--artdb", type=Path, default=ed.DEFAULT_ARTDB, help=f"card DB (default: {ed.DEFAULT_ARTDB})")
    parser.add_argument("--links-tsv", type=Path, default=ed.DEFAULT_LINKS_TSV,
                        help=f"link list (default: {ed.DEFAULT_LINKS_TSV})")
    parser.add_argument("--limit", type=int, default=None, help="request at most N pages per mode this run")
    parser.add_argument("--shuffle", type=int, default=None, metavar="SEED",
                        help="random order (for test runs on a sample)")
    parser.add_argument("-f", "--force", "--refresh", dest="refresh", action="store_true",
                        help="force re-scrape of pages that already have a file (all pages; --refresh is a synonym)")
    parser.add_argument("--retry-missing", action="store_true", help="retry pages listed as missing")
    parser.add_argument("--output-dir", type=Path, default=ed.DEFAULT_OUTPUT_DIR,
                        help=f"output directory (default: {ed.DEFAULT_OUTPUT_DIR})")
    parser.add_argument("--raw", action="store_true", help="also save EDHREC's raw JSON under raw/")
    parser.add_argument("--delay", type=float, default=1.0, help="seconds between requests (default: 1.0)")
    parser.add_argument("--timeout", type=float, default=30.0, help="per-request timeout in seconds")
    parser.add_argument("--verbose", action="store_true", help="debug logging")
    args = parser.parse_args(argv)
    if not (args.card or args.tag or args.page or args.db_cards or args.all_tags
            or args.extra_tags or args.status):
        parser.error("give --card, --tag, --page, --db-cards, --all-tags, --extra-tags or --status")

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")

    if args.status:
        for kind, st in ed.status(args.artdb, args.links_tsv, args.output_dir,
                                  sitemap_only=args.sitemap_only).items():
            print(f"{kind:6} total {st['total']:>6}  done {st['done']:>6}  "
                  f"missing {st['missing']:>6}  remaining {st['remaining']:>6}")
        return
    common = dict(limit=args.limit, shuffle_seed=args.shuffle, refresh=args.refresh,
                  retry_missing=args.retry_missing, raw=args.raw, delay=args.delay, timeout=args.timeout)
    if args.page or (args.tag and args.variants):
        jobs = []
        for value in args.page:
            path = urlparse(value).path.strip("/") if "://" in value else value.strip("/")
            jobs += [("page", p) for p in (ed.top_variants(path) if args.variants else [path])]
        for value in args.tag:
            tag = ed.parse_target(value, "tags")
            jobs += [("tag", p) for p in (ed.tag_variants(tag) if args.variants else [tag])]
        print(json.dumps({"pages": ed.scrape_jobs(jobs, args.output_dir, refresh=args.refresh,
                                                  retry_missing=args.retry_missing, raw=args.raw,
                                                  delay=args.delay, timeout=args.timeout)}))
        args.tag = []
    if args.card or args.tag:
        for path in ed.scrape([ed.parse_target(c, "cards") for c in args.card],
                              [ed.parse_target(t, "tags") for t in args.tag],
                              args.output_dir, raw=args.raw, delay=args.delay, timeout=args.timeout):
            print(path)
    if args.db_cards:
        print(json.dumps({"cards": ed.scrape_db_cards(args.artdb, args.output_dir, **common)}))
    if args.all_tags:
        print(json.dumps({"tags": ed.scrape_tag_pages(args.links_tsv, args.output_dir,
                                                       sitemap_only=args.sitemap_only, **common)}))
    if args.extra_tags:
        print(json.dumps({"tags": ed.scrape_extra_tag_pages(args.output_dir, **common)}))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        # every page is written atomically as soon as it is scraped, so nothing is lost
        print("\nInterrupted. Run the same command again to resume (finished pages are skipped).")
        raise SystemExit(130)
