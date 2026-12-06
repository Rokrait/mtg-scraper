#!/usr/bin/env python3
"""Export available Cardmarket Magic preconstructed products as JSON.

Examples from the repository root::

    PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precons.py \
        --output var/output/cardmarket_preconstructed_decks.json

    PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precons.py \
        --discover-only --output var/output/cardmarket_expansions.json

The expansion selector is discovered from Cardmarket itself.  Do not use a
numeric ID range: Cardmarket IDs are not chronological, and the selector also
contains Commander and other expansions that need to be retained.
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from bs4 import BeautifulSoup

from mtg.deck.scrapers.cardmarket_base import (
    DEFAULT_CHROME_PROFILE,
    CardmarketChallengeError,
    CardmarketLoginError,
    copy_chrome_profile,
    reset_chrome_profile,
)
from mtg.deck.scrapers.cardmarket_precons import (
    BASE_URL,
    CardmarketPreconstructedScraper,
    Expansion,
)

_log = logging.getLogger(__name__)


def _parse_expansion_ids(value: str) -> list[Expansion]:
    """Parse optional ``id:name,id:name`` overrides used for small test runs."""
    result = []
    for item in value.split(","):
        item = item.strip()
        if not item:
            continue
        expansion_id, separator, name = item.partition(":")
        result.append(Expansion(expansion_id.strip(), name.strip() if separator else expansion_id.strip()))
    return result


def _expansion_manifest(scraper: CardmarketPreconstructedScraper, expansion: Expansion) -> dict:
    """Create a durable, not-yet-scraped expansion checkpoint entry."""
    return {
        "id": expansion.id,
        "name": expansion.name,
        "url": scraper.expansion_url(expansion),
        "pages": 0,
        "scraped": False,
        "scraped_at": None,
        "products": [],
    }


def _was_scraped(entry: dict) -> bool:
    """Only an explicit success flag is allowed to skip an expansion."""
    return entry.get("scraped") is True


def _load_existing_expansions(path: Path, *, fresh: bool) -> dict[str, dict]:
    if fresh or not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _log.warning("Could not load checkpoint %s; starting a new one: %s", path, exc)
        return {}
    return {
        str(entry["id"]): entry
        for entry in data.get("expansions", [])
        if isinstance(entry, dict) and entry.get("id") is not None
    }


def _write_checkpoint(path: Path, data: dict) -> None:
    """Atomically replace the output so an interruption cannot leave half JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = datetime.now(timezone.utc).isoformat()
    data["complete"] = all(entry.get("scraped") is True for entry in data["expansions"])
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def _checkpoint_data(
        scraper: CardmarketPreconstructedScraper,
        expansions: list[Expansion],
        output: Path,
        *,
        fresh: bool) -> dict:
    existing = _load_existing_expansions(output, fresh=fresh)
    entries = []
    for expansion in expansions:
        old = existing.get(expansion.id)
        if old is None:
            entries.append(_expansion_manifest(scraper, expansion))
            continue
        entry = dict(old)
        entry.update({
            "id": expansion.id,
            "name": expansion.name,
            "url": scraper.expansion_url(expansion),
            "scraped": _was_scraped(old),
            "scraped_at": old.get("scraped_at"),
            "pages": old.get("pages", 0),
            "products": old.get("products", []),
        })
        entries.append(entry)

    return {
        "schema_version": 2,
        "source": scraper.base_url,
        "category": "Preconstructed Decks",
        "only_available": True,
        "sort": "date_asc",
        "per_site": scraper.per_site,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "complete": False,
        "expansions": entries,
    }


def _scrape_with_checkpoint(
        scraper: CardmarketPreconstructedScraper,
        expansions: list[Expansion],
        output: Path,
        *,
        max_pages: int,
        fresh: bool) -> dict:
    data = _checkpoint_data(scraper, expansions, output, fresh=fresh)
    _write_checkpoint(output, data)
    total = len(data["expansions"])
    complete_before = sum(entry.get("scraped") is True for entry in data["expansions"])
    if complete_before:
        _log.info("Loaded checkpoint: skipping %d already scraped expansions", complete_before)

    for index, expansion in enumerate(expansions):
        entry = data["expansions"][index]
        if entry.get("scraped") is True:
            _log.info(
                "Skipping %s (%s): already scraped with %d decks [%d/%d]",
                expansion.name, expansion.id, len(entry.get("products", [])), index + 1, total)
            continue

        try:
            result = scraper.scrape_expansion(expansion, max_pages=max_pages)
        except (CardmarketLoginError, CardmarketChallengeError) as exc:
            _log.error(
                "Stopping at %s (%s): %s. The checkpoint keeps every finished expansion.",
                expansion.name, expansion.id, exc)
            data["error"] = str(exc)
            break
        result["scraped"] = not bool(max_pages)
        result["scraped_at"] = datetime.now(timezone.utc).isoformat()
        data["expansions"][index] = result
        _write_checkpoint(output, data)
        _log.info(
            "Scraped %d available decks from %s (%s) [%d/%d]; checkpoint saved",
            len(result["products"]), expansion.name, expansion.id, index + 1, total)

    if data.get("error"):
        _write_checkpoint(output, data)
    return data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog-url", default=BASE_URL)
    parser.add_argument(
        "--output", type=Path,
        default=Path("var/output/cardmarket_preconstructed_decks.json"),
        help="JSON output path (default: %(default)s)")
    parser.add_argument(
        "--fresh", action="store_true",
        help="ignore an existing output checkpoint and start every expansion again")
    parser.add_argument(
        "--delay", type=float, default=2.0,
        help="minimum seconds between Cardmarket requests (default: %(default)s)")
    parser.add_argument(
        "--per-site", type=int, default=30,
        help="Cardmarket results per page (default: %(default)s)")
    parser.add_argument(
        "--max-expansions", type=int, default=0,
        help="scrape only the first N expansions; 0 means all (default: %(default)s)")
    parser.add_argument(
        "--max-pages", type=int, default=0,
        help="scrape only the first N pages per expansion; 0 means all (default: %(default)s)")
    parser.add_argument(
        "--expansions",
        help="optional comma-separated overrides such as 1718:Aether Revolt,108:Alara Reborn")
    parser.add_argument(
        "--catalog-html", type=Path,
        help="use a saved catalog HTML page for expansion discovery instead of fetching it")
    parser.add_argument(
        "--discover-only", action="store_true",
        help="write every discovered expansion but do not fetch product pages")
    parser.add_argument(
        "--browser", action="store_true",
        help="use one persistent Playwright Chromium session (needed when Cardmarket returns 403)")
    parser.add_argument(
        "--headless", action="store_true",
        help="run Playwright headlessly; headed mode is the default for bot-protected pages")
    parser.add_argument(
        "--browser-profile",
        help="optional Chromium profile directory for a browser session that can access Cardmarket")
    parser.add_argument(
        "--chrome-executable",
        help="installed Chrome executable; detected automatically when omitted")
    parser.add_argument(
        "--chrome-cdp-url",
        help="attach to an already-running Chrome started with remote debugging, "
             "for example http://127.0.0.1:9222")
    parser.add_argument(
        "--launch-chrome", action="store_true",
        help="launch installed Chrome automatically and close it when scraping finishes")
    parser.add_argument(
        "--chrome-user-data-dir",
        default=DEFAULT_CHROME_PROFILE,
        help="persistent profile directory for --launch-chrome (default: %(default)s)")
    parser.add_argument(
        "--copy-chrome-profile", action="store_true",
        help="copy your normal Chrome profile (theme, cookies, Cloudflare clearance) into "
             "--chrome-user-data-dir and exit; quit Chrome first")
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
        help="seconds to wait after each browser navigation before scraping (default: %(default)s)")
    parser.add_argument(
        "--challenge-wait", type=float, default=180.0,
        help="seconds to leave a headed browser open for manual Cloudflare verification "
             "(0 means indefinitely; default: %(default)s)")
    parser.add_argument("--verbose", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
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

    scraper = CardmarketPreconstructedScraper(
        args.catalog_url,
        delay=args.delay,
        per_site=args.per_site,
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
        if args.expansions:
            expansions = _parse_expansion_ids(args.expansions)
        elif args.catalog_html:
            soup = BeautifulSoup(args.catalog_html.read_bytes(), "lxml")
            expansions = scraper.discover_expansions(soup)
        else:
            soup = scraper.fetch(args.catalog_url)
            expansions = scraper.discover_expansions(soup)
    except (CardmarketLoginError, CardmarketChallengeError) as exc:
        scraper.close()
        _log.error("Stopping before the checkpoint was created: %s", exc)
        return 1
    except BaseException:
        # The browser may have been launched while fetching the catalog. Make
        # sure a failed startup or challenge does not leave it behind.
        scraper.close()
        raise

    if args.max_expansions:
        expansions = expansions[:args.max_expansions]
    _log.info("Discovered %d Cardmarket expansions", len(expansions))

    try:
        if args.discover_only:
            data = _checkpoint_data(scraper, expansions, args.output, fresh=args.fresh)
            _write_checkpoint(args.output, data)
        else:
            data = _scrape_with_checkpoint(
                scraper, expansions, args.output,
                max_pages=args.max_pages,
                fresh=args.fresh)

        product_count = sum(len(expansion.get("products", [])) for expansion in data["expansions"])
        _log.info(
            "Wrote checkpoint with %d products in %d expansions to %s",
            product_count, len(data["expansions"]), args.output)
        return 1 if data.get("error") else 0
    finally:
        scraper.close()


if __name__ == "__main__":
    raise SystemExit(main())
