#!/usr/bin/env python3
"""Scrape the MTG eBay watchlist into the auction-vision input folder.

This module deliberately keeps eBay-specific behavior in ``ebay_scraper``.
It only supplies the MTG watchlist configuration and adapts the generic
dataset output to the vision pipeline's one-folder-per-auction layout.

The default run uses the TCG watchlist and writes images to::

    ../vision/open/<ebay_item_id>/1.jpg

The listing metadata remains in the local eBay dataset under ``ebay/data``
and is also copied to ``ebay.json`` in each vision input folder.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

try:
    from . import ebay_scraper as generic
except ImportError:  # direct execution: python ebay/mtg_ebay_scraper.py
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ebay_scraper as generic  # type: ignore[no-redef]


EBAY_DIR = Path(__file__).resolve().parent
MTG_SCRAPER_DIR = EBAY_DIR.parent
MTG_DIR = MTG_SCRAPER_DIR.parent

DEFAULT_DATA = EBAY_DIR / "data"
DEFAULT_PROFILE = EBAY_DIR / "browser_profile"
DEFAULT_DB = DEFAULT_DATA / "ebay.db"
DEFAULT_WATCHLISTS = EBAY_DIR / "watchlists.txt"
DEFAULT_VISION_OPEN = MTG_DIR / "vision" / "open"

TCG_WATCHLIST_URL = (
    "https://www.ebay.de/mye/myebay/watchlist?"
    "custom_list_id=WATCH_LIST&filter=listing_status:ACTIVE,category:2536.EBAY-DE"
)

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
ITEM_ID_RE = re.compile(r"\d{10,13}\Z")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scrape the MTG eBay watchlist into vision/open/<item_id>."
    )
    parser.add_argument(
        "--watchlist",
        action="append",
        metavar="URL",
        help="watchlist URL; repeat for multiple lists (default: the TCG list)",
    )
    parser.add_argument(
        "--watchlists",
        nargs="?",
        const=DEFAULT_WATCHLISTS,
        type=Path,
        metavar="FILE",
        help="use labelled watchlists from FILE (without FILE: ebay/watchlists.txt)",
    )
    parser.add_argument(
        "--label",
        default="TCG",
        metavar="NAME",
        help="label for --watchlist entries (default: TCG)",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_DATA, help="local eBay dataset directory")
    parser.add_argument(
        "--vision-out",
        type=Path,
        default=DEFAULT_VISION_OPEN,
        help="vision input parent directory (default: ../vision/open)",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB,
        help="SQLite database (default: ebay/data/ebay.db; use 'none' to disable)",
    )
    parser.add_argument("--browser", choices=generic.BROWSERS, default="chrome", help="browser engine (default: chrome)")
    parser.add_argument("--profile", type=Path,
                        help="persistent browser profile (default: ebay/browser_profile or ebay/browser_profile_firefox)")
    parser.add_argument("--delay", type=float, default=3.0, help="seconds between pages/listings")
    parser.add_argument("--max-images", type=int, default=None, help="maximum images per listing")
    parser.add_argument("--retries", type=int, default=2, help="attempts per listing")
    parser.add_argument("--max-pages", type=int, default=50, help="maximum watchlist pages")
    parser.add_argument("--headful", action="store_true", help="show a real browser window")
    parser.add_argument("--force", action="store_true", help="re-scrape listings already in ebay/data")
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="re-scrape every ACTIVE watchlist listing (e.g. to backfill auction_end/"
        "listing_end after a scraper update) instead of skipping already-scraped items",
    )
    parser.add_argument("--login", action="store_true", help="open the selected browser and save the eBay login state")
    parser.add_argument(
        "--copy-profile",
        action="store_true",
        help="copy the normal Chrome profile into --profile and exit",
    )
    parser.add_argument(
        "--dump-watchlist",
        type=Path,
        metavar="FILE",
        help="save the first watchlist page HTML to FILE and exit",
    )
    parser.add_argument(
        "--capture-ajax",
        action="store_true",
        help="save watchlist AJAX responses under ebay/debug/ajax",
    )
    return parser


def resolve_path(path: Path) -> Path:
    """Resolve a CLI path without changing the absolute defaults."""
    return path.expanduser().resolve()


def configured_watchlists(args: argparse.Namespace) -> list[tuple[str | None, str]]:
    """Return labelled watchlists, defaulting to the starter TCG list."""
    if args.watchlist and args.watchlists is not None:
        raise ValueError("--watchlist and --watchlists cannot be used together")
    if args.watchlists is not None:
        return generic.parse_watchlists_file(resolve_path(args.watchlists))
    urls = args.watchlist or [TCG_WATCHLIST_URL]
    return [(args.label, url) for url in urls]


def _item_id(record: dict) -> str:
    item_id = str(record.get("item_id") or "")
    if not ITEM_ID_RE.fullmatch(item_id):
        raise ValueError(f"unsafe or missing eBay item id: {item_id!r}")
    return item_id


def _remove_source_images(destination: Path) -> None:
    """Remove only old source images, preserving any vision result directory."""
    for path in destination.iterdir():
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES:
            path.unlink()


def publish_record(record: dict, vision_root: Path) -> Path:
    """Publish one generic scraper record as a vision auction folder.

    Image files are renumbered densely because failed image downloads can
    leave gaps in the generic scraper's source filenames.  Hidden pipeline
    output such as ``.auction-vision`` is intentionally retained on updates.
    """
    item_id = _item_id(record)
    destination = vision_root / item_id
    destination.mkdir(parents=True, exist_ok=True)
    _remove_source_images(destination)

    vision_images: list[str] = []
    for source_name in record.get("images") or []:
        source = Path(source_name)
        if not source.is_file():
            print(f"warning: downloaded image is missing: {source}", file=sys.stderr)
            continue
        suffix = source.suffix.lower()
        if suffix not in IMAGE_SUFFIXES:
            print(f"warning: unsupported image type, skipping: {source}", file=sys.stderr)
            continue
        target = destination / f"{len(vision_images) + 1}{suffix}"
        shutil.copy2(source, target)
        vision_images.append(str(target.resolve()))

    metadata = dict(record)
    metadata["source_images"] = list(record.get("images") or [])
    metadata["images"] = vision_images
    metadata["vision_directory"] = str(destination.resolve())
    (destination / "ebay.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    if record.get("description_html") is not None:
        (destination / "description.html").write_text(
            str(record["description_html"]), encoding="utf-8"
        )
    else:
        (destination / "description.html").unlink(missing_ok=True)
    if record.get("description_text") is not None:
        (destination / "description.txt").write_text(
            str(record["description_text"]), encoding="utf-8"
        )
    else:
        (destination / "description.txt").unlink(missing_ok=True)
    return destination


def load_dataset_records(data_root: Path) -> dict[str, dict]:
    """Load the latest JSONL record for each item in the generic dataset."""
    records: dict[str, dict] = {}
    if not data_root.is_dir():
        return records
    for path in sorted(data_root.rglob("items.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(line)
                if not isinstance(record, dict):
                    continue
                item_id = _item_id(record)
            except (AttributeError, TypeError, ValueError, json.JSONDecodeError):
                continue
            records[item_id] = record
    return records


def vision_record_is_missing(item_id: str, vision_root: Path) -> bool:
    """Whether the vision handoff for an item needs to be created/repaired."""
    destination = vision_root / item_id
    return not (destination / "ebay.json").is_file()


def _normalise_args(args: argparse.Namespace) -> None:
    args.out = resolve_path(args.out)
    args.profile = resolve_path(generic.browser_profile(args.browser, args.profile, DEFAULT_PROFILE))
    args.vision_out = resolve_path(args.vision_out)
    if args.dump_watchlist is not None:
        args.dump_watchlist = resolve_path(args.dump_watchlist)


def _watchlist_site(watchlists: list[tuple[str | None, str]]) -> str:
    return urlsplit(watchlists[0][1]).netloc or generic.MARKETPLACE


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        _normalise_args(args)
        watchlists = configured_watchlists(args)

        if args.copy_profile:
            if args.browser != "chrome":
                raise ValueError("--copy-profile supports Chrome only; use --browser firefox --login for Firefox")
            generic.copy_chrome_profile(generic.CHROME_USER_DATA, args.profile)
            return 0

        if args.login:
            asyncio.run(generic.login(args.profile, _watchlist_site(watchlists), browser=args.browser))
            return 0

        if args.dump_watchlist:
            args.dump_watchlist.parent.mkdir(parents=True, exist_ok=True)
            asyncio.run(generic._dump(args, watchlists[0][1]))
            return 0

        args.debug_dir = EBAY_DIR / "debug"
        db_path = None if str(args.db).lower() == "none" else resolve_path(args.db)
        failed_urls: list[str] = []
        targets, records = asyncio.run(generic.run_watchlists(
            args, watchlists, skip_existing=not (args.force or args.refresh),
            db_path=db_path, failed_urls=failed_urls,
        ))
        if not targets:
            print("nothing to scrape: watchlists are empty")
            return 0

        args.vision_out.mkdir(parents=True, exist_ok=True)
        records_by_id = {_item_id(record): record for record in records}
        target_ids = {
            generic.normalize_url(url).rsplit("/", 1)[-1] for url, _label in targets
        }
        if not args.force:
            for item_id, record in load_dataset_records(args.out).items():
                if item_id in target_ids and vision_record_is_missing(item_id, args.vision_out):
                    records_by_id.setdefault(item_id, record)
        for record in records_by_id.values():
            destination = publish_record(record, args.vision_out)
            print(f"published {destination} ({len(record.get('images') or [])} image(s))")
        if records_by_id:
            print(
                f"done: {len(records_by_id)} listing(s) published under {args.vision_out}"
            )
        else:
            print("nothing new to publish")
        return 1 if generic.report_failures(failed_urls, args.out) else 0
    except (RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\ninterrupted — already-scraped listings remain saved; rerun to continue", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
