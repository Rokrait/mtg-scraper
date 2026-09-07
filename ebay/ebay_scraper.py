#!/usr/bin/env python3
"""eBay listing scraper.

Scrapes title, all pictures, description, seller info and end timestamps
(auction countdown end and listing end, UTC ISO 8601) from eBay item
pages and writes a small dataset (JSON lines + CSV + downloaded images).

Usage:
    # scrape single/multiple listings
    python ebay_scraper.py URL [URL ...]
    python ebay_scraper.py --file urls.txt

    # log in once with your real Chrome (state saved in browser_profile/)
    python ebay_scraper.py --login

    # scrape everything in a watchlist, skipping already-scraped items
    python ebay_scraper.py --watchlist "https://www.ebay.de/mye/myebay/watchlist?custom_list_id=WATCH_LIST&filter=listing_status:ACTIVE,category:3326.EBAY-DE"

    # scrape multiple watchlists listed in watchlists.txt
    python ebay_scraper.py --watchlists
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlparse, urlunparse

try:
    import requests
    _REQUESTS_IMPORT_ERROR: Exception | None = None
except ModuleNotFoundError as exc:  # keep parsing/help/imports usable before optional install
    requests = None  # type: ignore[assignment]
    _REQUESTS_IMPORT_ERROR = exc

try:
    from playwright.async_api import (
        BrowserContext,
        Page,
        TimeoutError as PWTimeoutError,
        async_playwright,
    )
    _PLAYWRIGHT_IMPORT_ERROR: Exception | None = None
except ModuleNotFoundError as exc:  # keep parsing/help/imports usable before optional install
    BrowserContext = Any  # type: ignore[misc,assignment]
    Page = Any  # type: ignore[misc,assignment]
    PWTimeoutError = TimeoutError  # type: ignore[misc,assignment]
    async_playwright = None  # type: ignore[assignment]
    _PLAYWRIGHT_IMPORT_ERROR = exc

DEFAULT_OUT = Path("data")
DEFAULT_PROFILE = Path("browser_profile")
DEFAULT_DB = DEFAULT_OUT / "ebay.db"
MARKETPLACE = "www.ebay.de"
CHROME_USER_DATA = Path.home() / "Library/Application Support/Google/Chrome"
ITEM_ID_RE = re.compile(r"/itm/(\d{10,13})")

try:
    csv.field_size_limit(10 ** 9)
except OverflowError:
    csv.field_size_limit(2 ** 31 - 1)


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def require_playwright() -> None:
    """Fail with an actionable message when the optional browser dependency is absent."""
    if async_playwright is None:
        raise RuntimeError(
            "Playwright is required for eBay scraping. "
            "Install it with `python -m pip install -r ebay/requirements.txt` "
            "and then run `python -m playwright install chromium`."
        ) from _PLAYWRIGHT_IMPORT_ERROR


def require_requests() -> None:
    """Fail with an actionable message when image downloading is unavailable."""
    if requests is None:
        raise RuntimeError(
            "requests is required for downloading eBay images. "
            "Install it with `python -m pip install -r ebay/requirements.txt`."
        ) from _REQUESTS_IMPORT_ERROR

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['de-DE', 'de', 'en-US', 'en']});
Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
window.chrome = window.chrome || {runtime: {}};
Object.defineProperty(navigator, 'connection', {get: () => ({effectiveType: '4g', rtt: 50, downlink: 10, saveData: false})});
"""

# JS snippets run inside the page / description frame
EXTRACT_PAGE = """
() => {
  const out = {};

  const h1 = document.querySelector('h1');
  out.title = h1 ? h1.innerText.trim() : null;

  const scripts = [...document.querySelectorAll('script[type="application/ld+json"]')]
    .map(s => { try { return JSON.parse(s.textContent); } catch (e) { return null; } })
    .filter(Boolean);
  const prod = scripts.find(x => x['@type'] === 'Product');
  if (prod) {
    out.product = prod;
  }

  const sellerNameEl = document.querySelector(
    '.x-sellercard-atf__about-seller-item--seller-name, [data-testid="ux-seller-profile__container"] .ux-textspans--BOLD'
  );
  out.sellerName = sellerNameEl ? sellerNameEl.textContent.trim() : null;

  const sellerLink = document.querySelector('a[href*="/usr/"], a[href*="/str/"]');
  out.sellerUrl = sellerLink ? sellerLink.href : null;

  const card = document.querySelector('.x-sellercard-atf');
  out.sellerCard = card ? card.innerText.trim() : null;

  const condEl = document.querySelector('.x-item-condition-text, [data-testid="x-item-condition"]');
  out.condition = condEl ? condEl.innerText.trim() : null;

  return out;
}
"""

EXTRACT_TIMES = """
() => {
  // eBay embeds absolute end timestamps (UTC ISO 8601) in inline JSON:
  // - TimerModel  -> the countdown end of a timed/auction listing
  // - listingLifecycle.endDate -> when the current listing ends (also
  //   present for time-limited fixed-price offers)
  // 'ended' detects an already-finished auction ("Beendet" countdown area)
  // whose countdown payload is gone but whose end date still exists.
  const out = { auctionEnd: null, listingEnd: null, ended: false };
  const reTimer = /"endTime":\\{\\s*"_type"\\s*:\\s*"TimerModel"\\s*,\\s*"endTime"\\s*:\\s*\\{\\s*"value"\\s*:\\s*"([0-9T:.+Z-]+)"/;
  const reLife1 = /"listingLifecycle":\\{\\s*"endDate"\\s*:\\s*"([0-9T:.+Z-]+)"/;
  const reLife2 = /"listingLifecycle":\\{\\s*"__typename"\\s*:\\s*"ListingLifecycle"[\\s\\S]*?"endDate"\\s*:\\s*"([0-9T:.+Z-]+)"/;
  for (const s of document.querySelectorAll('script:not([src])')) {
    const t = s.textContent || '';
    if (out.auctionEnd === null) {
      const m = t.match(reTimer);
      if (m) out.auctionEnd = m[1];
    }
    if (out.listingEnd === null) {
      const m = t.match(reLife1) || t.match(reLife2);
      if (m) out.listingEnd = m[1];
    }
    if (out.auctionEnd !== null && out.listingEnd !== null) break;
  }
  const endEl = document.querySelector('.x-end-time');
  const label = endEl ? endEl.innerText.trim() : '';
  out.ended = /Beendet|Ended|abgelaufen|ended/i.test(label) && out.listingEnd !== null;
  return out;
}
"""

EXTRACT_DESC = """
() => {
  const div = document.querySelector('#ds_div, [data-testid="x-item-description-child"], .x-item-description-child');
  if (!div) return null;
  const clone = div.cloneNode(true);
  clone.querySelectorAll('script, style, iframe, noscript').forEach(e => e.remove());
  // some seller templates blow up to gigabytes of whitespace/pipes when
  // rendered headless; cap the transfer at sane limits
  const MAX_HTML = 5000000;
  const MAX_TEXT = 1000000;
  let html = clone.innerHTML;
  let text = clone.innerText;
  let truncated = false;
  if (html.length > MAX_HTML) { html = html.slice(0, MAX_HTML); truncated = true; }
  if (text.length > MAX_TEXT) { text = text.slice(0, MAX_TEXT); truncated = true; }
  if (truncated) {
    html += '<!-- description truncated by scraper -->';
    text += '\\n[description truncated by scraper]';
  }
  return { html: html, text: text };
}
"""

EXTRACT_WATCHLIST_IDS = """
() => {
  const out = new Set();
  // only real watch cards have the bulk-edit checkbox; ads, notifications
  // and recommendations do not
  for (const inp of document.querySelectorAll('input[item-id], input[data-itemid]')) {
    const v = inp.getAttribute('item-id') || inp.getAttribute('data-itemid');
    if (v && /^\\d{10,13}$/.test(v)) out.add(v);
  }
  return [...out];
}
"""

SCROLL_ALL_JS = """
() => {
  let n = 0;
  const els = [...document.querySelectorAll('*')].filter(e =>
    e.scrollHeight > e.clientHeight + 50 && e.scrollTop + e.clientHeight < e.scrollHeight - 50
  );
  for (const el of els) { el.scrollTop = el.scrollHeight; n++; }
  window.scrollTo(0, document.body.scrollHeight);
  return n;
}
"""


async def extract_watchlist_ids(page: Page) -> list[str]:
    """Collect item ids from the bulk-edit checkboxes of watch cards only."""
    ids: set[str] = set()
    try:
        ids.update(await page.evaluate(EXTRACT_WATCHLIST_IDS))
    except Exception:
        pass
    if not ids:
        try:
            html = await page.content()
            ids.update(re.findall(r"item-id=(\d{10,13})", html))
        except Exception:
            pass
    return list(ids)


def normalize_url(url: str) -> Optional[str]:
    """Extract the item id and return a clean /itm/<id> URL, or None."""
    m = ITEM_ID_RE.search(url)
    if not m:
        return None
    item_id = m.group(1)
    parts = urlsplit(url)
    return f"https://{parts.netloc}/itm/{item_id}"


def parse_input_urls(args: argparse.Namespace) -> list[str]:
    raw: list[str] = list(args.urls)
    if args.file:
        path = Path(args.file)
        if not path.exists():
            sys.exit(f"error: file not found: {path}")
        raw += [line.strip() for line in path.read_text().splitlines() if line.strip()]
    if not raw:
        sys.exit("error: no URLs given (pass URLs as arguments or use --file)")

    urls, seen = [], set()
    for u in raw:
        if not u.startswith("http"):
            u = "https://" + u
        clean = normalize_url(u)
        if not clean:
            print(f"warning: skipping, no eBay item id found: {u}", file=sys.stderr)
            continue
        if clean in seen:
            continue
        seen.add(clean)
        urls.append(clean)
    if not urls:
        sys.exit("error: no valid eBay item URLs found")
    return urls


def parse_watchlists_file(path: Path) -> list[tuple[str, str]]:
    """Read a watchlists file into (label, url) pairs.

    Accepted line formats (blank lines and #-comments ignored):
        https://www.ebay.de/mye/myebay/watchlist?...
        1. https://www.ebay.de/mye/myebay/watchlist?...      (numbering)
        TCG https://www.ebay.de/mye/myebay/watchlist?...     (label first)
        1. Objektive https://www.ebay.de/mye/myebay/...      (number + label)
    The label becomes the item's category in the dataset."""
    if not path.exists():
        sys.exit(f"error: file not found: {path}")
    watchlists: list[tuple[str, str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        line = re.sub(r"^\s*(\d+[.)]\s*|[-*]\s*)", "", line).strip()
        tokens = line.split()
        if not tokens:
            continue
        url = next((t for t in tokens if t.startswith("http")), None)
        if url is None or "watchlist" not in url:
            print(f"warning: skipping, not a watchlist URL: {line}", file=sys.stderr)
            continue
        label = line[: line.find(url)].strip() or None
        watchlists.append((label, url))
    if not watchlists:
        sys.exit(f"error: no valid watchlist URLs in {path}")
    return watchlists


def load_existing_ids(out_dir: Path) -> set[str]:
    """Item ids that have a complete record (CSV row) on disk."""
    if not out_dir.exists():
        return set()
    ids = set()
    for path in out_dir.rglob("items.csv"):
        try:
            with path.open(newline="", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    if row.get("item_id"):
                        ids.add(row["item_id"])
        except Exception:
            continue
    return ids


def parse_seller(page_data: dict) -> dict:
    seller = {"username": None, "feedback": None, "profile_url": None}
    name = page_data.get("sellerName")
    if name:
        seller["username"] = name
    url = page_data.get("sellerUrl")
    if url:
        seller["profile_url"] = url
        m = re.search(r"/(?:usr|str)/([^/?]+)", url)
        if m and not seller["username"]:
            seller["username"] = m.group(1)
    card = page_data.get("sellerCard") or ""
    m = re.search(r"\((\d{1,3}(?:\.\d{3})*|\d+)\)", card)
    if m:
        seller["feedback"] = int(m.group(1).replace(".", ""))
    return seller


def clean_condition(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    lines = []
    for line in raw.splitlines():
        line = line.strip()
        if line and line not in lines and line.lower() != "artikelzustand:":
            lines.append(line)
    return " ".join(lines) or None


GENERIC_CATEGORIES = {
    "sonstige", "sonstiges", "other", "others", "weitere", "weitere artikel",
    "various", "uncategorized", "more", "allgemein", "andere", "anderes",
    "misc", "miscellaneous", "diverses", "div", "mehr ansehen", "mehr anzeigen",
    "see more", "alle ansehen", "view more",
}


def slugify(name: str) -> str:
    umlauts = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss",
                             "Ä": "Ae", "Ö": "Oe", "Ü": "Ue"})
    name = name.translate(umlauts)
    slug = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_")
    return slug or "uncategorized"


def pick_category(breadcrumb: Optional[list[str]]) -> str:
    """Choose the most specific, meaningful breadcrumb entry as folder name."""
    def is_generic(name: str) -> bool:
        low = name.strip().lower()
        if not low or low == "ebay":
            return True
        if low in GENERIC_CATEGORIES:
            return True
        # entries like "Mehr ansehen Tokina AT-X ..." are navigation links
        return any(low.startswith(g + " ") for g in GENERIC_CATEGORIES)

    if not breadcrumb:
        return "uncategorized"
    for name in reversed(breadcrumb):
        if not is_generic(name):
            return slugify(name.strip())
    # everything generic -> use the last real one anyway
    for name in reversed(breadcrumb):
        if name.strip() and name.lower() != "ebay":
            return slugify(name.strip())
    return "uncategorized"


def category_dir(out_dir: Path, record: dict) -> Path:
    return out_dir / pick_category(record.get("category"))


def product_summary(prod: dict) -> dict:
    offers = prod.get("offers") or {}
    images = prod.get("image") or []
    price = offers.get("price")
    try:
        price = float(price)
    except (TypeError, ValueError):
        pass
    return {
        "price": price,
        "currency": offers.get("priceCurrency"),
        "condition_schema": offers.get("itemCondition"),
        "image_urls": images if isinstance(images, list) else [images],
    }


def chrome_profile_in_use(profile_dir: Path) -> bool:
    """Chrome locks a profile with a SingletonLock symlink (may dangle)."""
    lock = profile_dir / "SingletonLock"
    if not os.path.lexists(lock):
        return False
    if os.path.islink(lock):
        pid = os.readlink(lock).rsplit("-", 1)[-1]
        if pid.isdigit():
            try:
                os.kill(int(pid), 0)
                return True  # locking process is alive
            except (ProcessLookupError, PermissionError):
                return False  # stale lock from a dead process
    return True


_PROFILE_EXCLUDE = {
    "Cache", "Code Cache", "GPUCache", "GrShaderCache", "ShaderCache",
    "GraphiteDawnCache", "DawnGraphiteCache", "DawnWebGPUCache", "DawnCache",
    "Crashpad", "component_crx_cache", "Media Cache", "AutofillRegex",
}


def _profile_ignore(directory: str, names: list[str]) -> list[str]:
    return [n for n in names if n in _PROFILE_EXCLUDE or n.startswith("Singleton") or n.endswith(".log")]


def copy_chrome_profile(source: Path, dest: Path) -> None:
    """Copy a Chrome user-data dir (minus caches) so automation can use it."""
    if not source.exists():
        sys.exit(f"error: profile not found: {source}")
    if chrome_profile_in_use(source):
        sys.exit(f"error: close Chrome first (profile {source} is locked)")
    if dest.exists():
        sys.exit(f"error: {dest} already exists — remove it first, then retry")
    print(f"copying {source} -> {dest} (this can take a minute)...")
    shutil.copytree(source, dest, ignore=_profile_ignore, symlinks=True)
    print(f"done. login state copied to {dest}/")


async def open_context(p: async_playwright, profile_dir: Path, headful: bool) -> BrowserContext:
    if chrome_profile_in_use(profile_dir):
        raise RuntimeError(
            f"Chrome is currently using profile {profile_dir} — close Chrome first"
        )
    if profile_dir.resolve() == CHROME_USER_DATA.resolve():
        raise RuntimeError(
            f"Chrome blocks automation on its default profile ({CHROME_USER_DATA}). "
            f"Run: python ebay_scraper.py --copy-profile"
        )
    try:
        return await p.chromium.launch_persistent_context(
            str(profile_dir),
            channel="chrome",
            headless=not headful,
            args=["--disable-blink-features=AutomationControlled"],
            ignore_default_args=["--use-mock-keychain", "--password-store=basic"],
            locale="de-DE",
            user_agent=USER_AGENT,
            viewport={"width": 1440, "height": 900},
        )
    except Exception as e:
        if "ProcessSingleton" in str(e) or "profile is already in use" in str(e):
            raise RuntimeError(
                f"Chrome is currently using profile {profile_dir} — close Chrome first"
            ) from None
        raise


async def login(profile_dir: Path, site: str) -> None:
    """Open real Chrome with a persistent profile, let the user log in."""
    require_playwright()
    print(f"Opening real Chrome on {site}. Log in to your eBay account.")
    print("After logging in, come back here and press Enter. (q = abort)")
    if profile_dir == CHROME_USER_DATA:
        print(f"note: using your normal Chrome profile {profile_dir}")
    async with async_playwright() as p:
        ctx = await open_context(p, profile_dir, headful=True)
        await ctx.add_init_script(STEALTH_JS)
        page = await ctx.new_page()
        await page.goto(f"https://{site}/mye/myebay/watchlist", wait_until="domcontentloaded", timeout=60000)
        while True:
            answer = await asyncio.to_thread(
                input, "\n[login] logged in? Press Enter to save / q to abort: "
            )
            if answer.strip().lower() == "q":
                await ctx.close()
                sys.exit("aborted — any login you did is already saved in the profile")
            # find a tab that is past the sign-in/challenge pages on ebay
            ok_page = None
            for pg in ctx.pages:
                u = pg.url
                if "signin" in u or "challenge" in u or "splashui" in u:
                    continue
                if urlsplit(u).netloc.endswith("ebay.de"):
                    ok_page = pg
                    break
            if ok_page is None:
                print("  not logged in yet — log in (or open ebay.de in the window) and press Enter again.", file=sys.stderr)
                continue
            # verify by opening the watchlist on the right marketplace
            try:
                await ok_page.goto(f"https://{site}/mye/myebay/watchlist", wait_until="domcontentloaded", timeout=60000)
                await ok_page.wait_for_timeout(4000)
            except Exception as e:
                print(f"  failed to open watchlist: {e}", file=sys.stderr)
                continue
            if "signin" in ok_page.url or "challenge" in ok_page.url or "splashui" in ok_page.url:
                print("  eBay still shows sign-in/challenge — finish logging in first.", file=sys.stderr)
                continue
            break
        # ok_page has already opened and verified the watchlist. Do not reuse
        # the original login tab here: eBay can close that tab while opening a
        # post-login tab, even though the persistent session is valid.
        await ctx.close()
        print(f"login state saved in {profile_dir}/ — every future run reuses it automatically")


async def collect_watchlist_ids(
    ctx: BrowserContext, watchlist_url: str, max_pages: int, delay: float,
    capture_ajax: bool = False, debug_dir: Optional[Path] = None,
) -> list[str]:
    """Paginate through a watchlist page and return all raw item ids found."""
    def page_url(base: str, page_num: int) -> str:
        parts = urlparse(base)
        qs = [(k, v) for k, v in parse_qsl(parts.query) if k != "page"]
        qs.append(("page", str(page_num)))
        return urlunparse(parts._replace(query=urlencode(qs)))

    page = await ctx.new_page()
    ids: list[str] = []
    seen: set[str] = set()

    captured: list[tuple[str, str]] = []
    if capture_ajax:
        async def on_response(resp):
            url = resp.url
            if "ebayimg" in url or url.endswith((".jpg", ".png", ".css", ".js", ".woff2")):
                return
            try:
                body = await resp.text()
            except Exception:
                return
            if '"itemId"' in body or 'itemId' in body:
                captured.append((url, body))
        page.on("response", on_response)

    try:
        for p in range(1, max_pages + 1):
            captured.clear()
            url = page_url(watchlist_url, p)
            log(f"watchlist page {p}: loading {url}")
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=60000)
            if resp is None or resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status if resp else 'n/a'} for watchlist page {p}")
            log(f"watchlist page {p}: HTTP {resp.status}, final url: {page.url[:120]}")
            if "signin" in page.url:
                raise RuntimeError(
                    "session expired or not logged in — run --login again and retry"
                )
            if "challenge" in page.url or "splashui" in page.url:
                raise RuntimeError(
                    "eBay security challenge encountered — run --login first "
                    "(or retry; --headful may help)"
                )
            # scroll every scrollable container so lazy-loaded item cards render
            log(f"watchlist page {p}: scrolling to trigger lazy loading...")
            for _ in range(12):
                await page.evaluate(SCROLL_ALL_JS)
                await page.wait_for_timeout(900)
            await page.wait_for_timeout(2000)
            page_ids = await extract_watchlist_ids(page)
            new = [i for i in page_ids if i not in seen]
            log(f"watchlist page {p}: found {len(page_ids)} item id(s), {len(new)} new ({len(ids)} total so far)")
            if captured:
                d = (debug_dir or Path("debug")) / "ajax"
                d.mkdir(parents=True, exist_ok=True)
                for n, (u, body) in enumerate(captured):
                    f = d / f"watchlist_p{p}_{n}.json"
                    f.write_text(body if body else f"// empty body: {u}\n", encoding="utf-8")
                    log(f"  captured ajax: {u[:120]}")
            if not new:
                if p == 1 and not page_ids:
                    log("watchlist page 1: zero item ids found — try --headful to see the browser, "
                        "or send the page HTML via --dump-watchlist")
                else:
                    log(f"watchlist page {p}: no new items (end of list)")
                break
            seen.update(new)
            ids.extend(new)
            await asyncio.sleep(delay)
    finally:
        await page.close()
    return ids


EXTRACT_GALLERY = """
() => {
  const out = [];
  const seen = new Set();
  const nodes = document.querySelectorAll(
    '.ux-image-carousel-item img, [data-testid="ux-image-carousel"] img, .x-photos-min-view img'
  );
  for (const img of nodes) {
    const src = img.src || img.getAttribute('data-src') || img.getAttribute('data-zoom-src') || '';
    const m = src.match(/\\/images\\/g\\/([A-Za-z0-9~-]+)\\/s-l\\d+/);
    if (!m) continue;
    if (seen.has(m[1])) continue;
    seen.add(m[1]);
    const ext = src.includes('.webp') ? 'webp' : src.includes('.png') ? 'png' : 'jpg';
    out.push('https://i.ebayimg.com/images/g/' + m[1] + '/s-l1600.' + ext);
  }
  return out;
}
"""


def gallery_key(url: str) -> Optional[str]:
    m = re.search(r"/images/g/([A-Za-z0-9~-]+)/", url)
    return m.group(1) if m else None


async def extract_gallery(page: Page) -> list[str]:
    """All full-resolution gallery images in order (carousel) with an
    s-l1600 regex fallback. Never touches recommendation thumbnails."""
    urls: list[str] = []
    try:
        urls = await page.evaluate(EXTRACT_GALLERY) or []
    except Exception:
        urls = []
    if not urls:
        try:
            html = await page.content()
            for u in re.findall(
                r"https://i\.ebayimg\.com/images/g/[A-Za-z0-9~-]+/s-l1600\.(?:jpg|png|webp)", html
            ):
                if gallery_key(u) not in {gallery_key(x) for x in urls}:
                    urls.append(u)
        except Exception:
            pass
    return urls


async def extract_description(page: Page) -> Optional[dict]:
    # description lives in the cross-origin iframe #desc_ifr (itm.ebaydesc.com)
    frame = page.frame(name="desc_ifr") or next(
        (f for f in page.frames if "ebaydesc.com" in f.url), None
    )
    if frame:
        for selector in ('#ds_div', '[data-testid="x-item-description-child"]', '.x-item-description-child'):
            try:
                await frame.wait_for_selector(selector, timeout=15000)
                return await frame.evaluate(EXTRACT_DESC)
            except PWTimeoutError:
                continue
    # some layouts render the description inline
    try:
        return await page.evaluate(EXTRACT_DESC)
    except Exception:
        return None
    return None


def _to_utc_iso(value: Optional[str]) -> Optional[str]:
    """Normalize an eBay timestamp to UTC ISO 8601, or None."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat()
    except ValueError:
        return value


async def extract_times(page: Page) -> dict[str, Optional[str]]:
    """Auction countdown end and listing end (UTC ISO 8601), or None each.

    eBay renders only a countdown ("Endet in 5 T 4 Std") plus weekday and
    time in the DOM, but embeds the absolute UTC end timestamps in inline
    JSON. ``auction_end`` is only set for timed listings (auction countdown
    present; for finished auctions the countdown area says "Beendet" and the
    lifecycle end date is used). ``listing_end`` is the current listing's
    expiry date and also exists on time-limited fixed-price offers.
    """
    try:
        data = await page.evaluate(EXTRACT_TIMES)
    except Exception:
        data = {}
    auction = data.get("auctionEnd") or (data.get("listingEnd") if data.get("ended") else None)
    return {
        "auction_end": _to_utc_iso(auction),
        "listing_end": _to_utc_iso(data.get("listingEnd")),
    }


async def scrape_item(
    ctx: BrowserContext, url: str, out_dir: Path, max_images: Optional[int],
    label: Optional[str] = None,
) -> dict:
    item_id = normalize_url(url).rsplit("/", 1)[-1]
    page = await ctx.new_page()
    record: dict[str, Any] = {
        "item_id": item_id,
        "url": url,
        "site": urlsplit(url).netloc,
        "title": None,
        "price": None,
        "currency": None,
        "condition": None,
        "condition_schema": None,
        "category": None,
        "seller": {"username": None, "feedback": None, "profile_url": None},
        "image_urls": [],
        "images": [],
        "description_html": None,
        "description_text": None,
        "auction_end": None,
        "listing_end": None,
        "scraped_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        if resp is not None and resp.status == 403:
            # eBay bot protection intermittently fires; give it a beat and reload
            await page.wait_for_timeout(5000)
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        if resp is None or resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status if resp else 'n/a'} for {url}")
        await page.wait_for_selector("h1", state="attached", timeout=20000)
        await page.wait_for_timeout(2500)

        # trigger lazy loading of the description iframe
        try:
            await page.mouse.wheel(0, 4000)
            await page.wait_for_timeout(1500)
            await page.mouse.wheel(0, 4000)
        except Exception:
            pass

        page_data = await page.evaluate(EXTRACT_PAGE)

        record["title"] = page_data.get("title") or (
            page_data.get("product") or {}).get("name")
        if page_data.get("product"):
            record.update(product_summary(page_data["product"]))
        record["seller"] = parse_seller(page_data)
        record["condition"] = clean_condition(page_data.get("condition"))
        record.update(await extract_times(page))

        # category: watchlist label if given, else breadcrumb ld+json
        if label:
            record["category"] = [label]
        else:
            breadcrumb = await page.evaluate(
                """() => {
                  const scripts = [...document.querySelectorAll('script[type="application/ld+json"]')]
                    .map(s => { try { return JSON.parse(s.textContent); } catch (e) { return null; } })
                    .filter(Boolean);
                  const bc = scripts.find(x => x['@type'] === 'BreadcrumbList');
                  return bc ? bc.itemListElement.map(e => e.name) : null;
                }"""
            )
            record["category"] = breadcrumb

        images = record["image_urls"]
        gallery = await extract_gallery(page)
        merged: list[str] = []
        seen: set[str] = set()
        # gallery order (carousel) first, then JSON-LD extras, then leftovers
        for u in gallery + images:
            key = gallery_key(u)
            if key and key not in seen:
                seen.add(key)
                merged.append(u)
        record["image_urls"] = merged
        if max_images:
            record["image_urls"] = record["image_urls"][:max_images]

        desc = await extract_description(page)
        if desc:
            record["description_html"] = desc["html"][:5_000_000]
            record["description_text"] = desc["text"][:1_000_000]

        img_dir = category_dir(out_dir, record) / "images" / item_id
        if img_dir.exists():
            shutil.rmtree(img_dir, ignore_errors=True)
        img_dir.mkdir(parents=True, exist_ok=True)
        record["images"] = await download_images(record["image_urls"], img_dir)
    finally:
        await page.close()
    return record


async def download_images(urls: list[str], target: Path) -> list[str]:
    require_requests()

    def fetch(url: str, path: Path) -> Optional[Path]:
        try:
            r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=30)
            if r.status_code == 200 and r.content:
                path.write_bytes(r.content)
                return path
        except Exception:
            pass
        return None

    saved: list[str] = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = []
        for i, u in enumerate(urls):
            ext = ".jpg"
            if ".png" in u:
                ext = ".png"
            elif ".webp" in u:
                ext = ".webp"
            futures.append(pool.submit(fetch, u, target / f"{i + 1:03d}{ext}"))
        for fut in futures:
            p = fut.result()
            if p:
                saved.append(str(p))
    return saved


DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
  item_id TEXT PRIMARY KEY,
  url TEXT NOT NULL,
  site TEXT,
  title TEXT,
  price REAL,
  currency TEXT,
  condition TEXT,
  condition_schema TEXT,
  category TEXT,
  category_slug TEXT,
  seller_username TEXT,
  seller_feedback INTEGER,
  seller_profile_url TEXT,
  description_text TEXT,
  description_html TEXT,
  image_urls TEXT,
  num_images INTEGER,
  scraped_at TEXT,
  auction_end TEXT,
  listing_end TEXT,
  updated_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS images (
  item_id TEXT NOT NULL,
  position INTEGER NOT NULL,
  path TEXT NOT NULL,
  url TEXT,
  PRIMARY KEY (item_id, position),
  FOREIGN KEY (item_id) REFERENCES listings(item_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_listings_scraped_at ON listings(scraped_at);
"""


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.executescript(DB_SCHEMA)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(listings)")}
        for column in ("auction_end", "listing_end"):
            if column not in cols:
                conn.execute(f"ALTER TABLE listings ADD COLUMN {column} TEXT")


def upsert_listing(db_path: Path, record: dict) -> None:
    """Insert/update one scraped listing (and its images) in SQLite."""
    if db_path is None:
        return
    db_path.parent.mkdir(parents=True, exist_ok=True)
    seller = record.get("seller") or {}
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO listings (
              item_id, url, site, title, price, currency, condition,
              condition_schema, category, category_slug,
              seller_username, seller_feedback, seller_profile_url,
              description_text, description_html, image_urls, num_images,
              scraped_at, auction_end, listing_end
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(item_id) DO UPDATE SET
              url=excluded.url, site=excluded.site, title=excluded.title,
              price=excluded.price, currency=excluded.currency,
              condition=excluded.condition, condition_schema=excluded.condition_schema,
              category=excluded.category, category_slug=excluded.category_slug,
              seller_username=excluded.seller_username,
              seller_feedback=excluded.seller_feedback,
              seller_profile_url=excluded.seller_profile_url,
              description_text=excluded.description_text,
              description_html=excluded.description_html,
              image_urls=excluded.image_urls, num_images=excluded.num_images,
              scraped_at=excluded.scraped_at, auction_end=excluded.auction_end,
              listing_end=excluded.listing_end,
              updated_at=datetime('now')
            """,
            (
                record.get("item_id"),
                record.get("url"),
                record.get("site"),
                record.get("title"),
                record.get("price"),
                record.get("currency"),
                record.get("condition"),
                record.get("condition_schema"),
                json.dumps(record.get("category") or [], ensure_ascii=False),
                pick_category(record.get("category")),
                seller.get("username"),
                seller.get("feedback"),
                seller.get("profile_url"),
                record.get("description_text"),
                record.get("description_html"),
                json.dumps(record.get("image_urls") or [], ensure_ascii=False),
                len(record.get("image_urls") or []),
                record.get("scraped_at"),
                record.get("auction_end"),
                record.get("listing_end"),
            ),
        )
        conn.execute("DELETE FROM images WHERE item_id = ?", (record.get("item_id"),))
        for i, url in enumerate(record.get("image_urls") or [], start=1):
            path = None
            images = record.get("images") or []
            if i - 1 < len(images):
                path = str(Path(images[i - 1]).resolve())
            conn.execute(
                "INSERT OR REPLACE INTO images (item_id, position, path, url) VALUES (?,?,?,?)",
                (record.get("item_id"), i, path, url),
            )


def write_dataset(records: list[dict], out_dir: Path) -> list[Path]:
    """Write records, one items.jsonl + items.csv per category folder.
    Re-scraped items replace existing rows (dedupe by item_id)."""
    fieldnames = [
        "item_id", "url", "site", "title", "price", "currency", "condition",
        "condition_schema", "category", "seller_username", "seller_feedback",
        "seller_profile_url", "num_images", "images", "description_text",
        "description_html", "scraped_at", "auction_end", "listing_end",
    ]
    dirs: list[Path] = []
    for r in records:
        cdir = category_dir(out_dir, r)
        cdir.mkdir(parents=True, exist_ok=True)
        if cdir not in dirs:
            dirs.append(cdir)

        jsonl_path = cdir / "items.jsonl"
        csv_path = cdir / "items.csv"

        # CSV first: a record is only marked "scraped" once its CSV row exists,
        # so a crash mid-write gets retried on the next run
        existing_rows: list[dict] = []
        if csv_path.exists() and csv_path.stat().st_size > 0:
            with csv_path.open(newline="", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    if row.get("item_id") != r.get("item_id"):
                        existing_rows.append(row)
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            for row in [dict(r), *existing_rows]:
                row["seller_username"] = (row.get("seller") or {}).get("username")
                row["seller_feedback"] = (row.get("seller") or {}).get("feedback")
                row["seller_profile_url"] = (row.get("seller") or {}).get("profile_url")
                cat = row.get("category")
                if isinstance(cat, list):
                    row["category"] = " > ".join(cat)
                else:
                    row["category"] = cat or ""
                imgs = row.get("images")
                if isinstance(imgs, list):
                    row["num_images"] = len(imgs)
                    row["images"] = " | ".join(imgs)
                else:
                    imgs_str = imgs or ""
                    row["images"] = imgs_str
                    row["num_images"] = imgs_str.count(" | ") + 1 if imgs_str else 0
                writer.writerow(row)

        rows: list[dict] = [r]
        if jsonl_path.exists():
            for line in jsonl_path.read_text(encoding="utf-8").splitlines():
                try:
                    old = json.loads(line)
                except Exception:
                    continue
                if old.get("item_id") != r.get("item_id"):
                    rows.append(old)
        with jsonl_path.open("w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return dirs


async def run(
    targets: list[tuple[str, Optional[str]]],
    out_dir: Path,
    delay: float,
    max_images: Optional[int],
    headful: bool,
    retries: int,
    profile_dir: Path,
    skip_existing: bool,
    db_path: Optional[Path] = None,
) -> list[dict]:
    require_playwright()
    existing = load_existing_ids(out_dir) if skip_existing else set()
    if existing:
        print(f"found {len(existing)} already-scraped item(s) under {out_dir}/")
    if db_path is not None:
        init_db(db_path)

    records: list[dict] = []

    async with async_playwright() as p:
        ctx = await open_context(p, profile_dir, headful)
        await ctx.add_init_script(STEALTH_JS)
        try:
            for i, (url, label) in enumerate(targets, 1):
                item_id = normalize_url(url).rsplit("/", 1)[-1]
                if item_id in existing:
                    log(f"[{i}/{len(targets)}] skipping (already scraped): {url}")
                    continue
                log(f"[{i}/{len(targets)}] scraping {url}" + (f"  [{label}]" if label else ""))
                record = None
                for attempt in range(1, retries + 1):
                    try:
                        record = await scrape_item(ctx, url, out_dir, max_images, label)
                        break
                    except Exception as e:
                        print(f"  attempt {attempt} failed: {e}", file=sys.stderr)
                        await asyncio.sleep(delay * attempt)
                if record is None:
                    print(f"  giving up on {url}", file=sys.stderr)
                    continue
                records.append(record)
                existing.add(item_id)
                write_dataset([record], out_dir)
                if db_path is not None:
                    upsert_listing(db_path, record)
                log(f"  -> {record['title']!r} | seller={record['seller']['username']} "
                    f"| {len(record['image_urls'])} images | desc={'yes' if record['description_html'] else 'no'}"
                    f" | auction_end={record['auction_end'] or '-'}"
                    f" | listing_end={record['listing_end'] or '-'}")
                if i < len(targets):
                    await asyncio.sleep(delay)
        finally:
            await ctx.close()
    return records


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape eBay listings into a dataset.")
    parser.add_argument("urls", nargs="*", help="eBay item URLs")
    parser.add_argument("--file", help="text file with one eBay URL per line")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output directory (default: data)")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB,
                        help="SQLite database for scraped listings (default: data/ebay.db; use 'none' to disable)")
    parser.add_argument("--delay", type=float, default=3.0, help="seconds between pages/listings (default: 3)")
    parser.add_argument("--max-images", type=int, default=None, help="cap images per listing")
    parser.add_argument("--retries", type=int, default=2, help="attempts per listing (default: 2)")
    parser.add_argument("--headful", action="store_true", help="show a real browser window")
    parser.add_argument("--force", action="store_true", help="re-scrape items already in the dataset")
    parser.add_argument("--login", action="store_true", help="open real Chrome, log in once, save state and exit")
    parser.add_argument("--profile", type=Path, default=DEFAULT_PROFILE,
                        help="Chrome profile dir used for login state (default: browser_profile/)")
    parser.add_argument("--copy-profile", action="store_true",
                        help="copy your normal Chrome profile (with its eBay login) into --profile and exit")
    parser.add_argument("--dump-watchlist", type=Path, metavar="FILE",
                        help="save the first watchlist page HTML to FILE for debugging, then exit")
    parser.add_argument("--capture-ajax", action="store_true",
                        help="save watchlist AJAX responses to debug/ajax/ for debugging")
    parser.add_argument("--watchlist", metavar="URL", help="watchlist URL; scrape every item in it")
    parser.add_argument("--label", metavar="NAME", help="category name to use for --watchlist items")
    parser.add_argument("--watchlists", nargs="?", const="watchlists.txt", metavar="FILE",
                        help="file with watchlist URLs, one per line, optional label before the URL (default file: watchlists.txt)")
    parser.add_argument("--max-pages", type=int, default=50, help="max watchlist pages to walk (default: 50)")
    args = parser.parse_args()

    if args.copy_profile:
        copy_chrome_profile(CHROME_USER_DATA, args.profile)
        return

    if args.dump_watchlist:
        if args.watchlist:
            wurl = args.watchlist
        else:
            wurl = parse_watchlists_file(Path(args.watchlists or "watchlists.txt"))[0][1]
        try:
            asyncio.run(_dump(args, wurl))
        except RuntimeError as e:
            sys.exit(f"error: {e}")
        return

    if args.login:
        site = MARKETPLACE
        if args.watchlist:
            site = urlsplit(args.watchlist).netloc
        elif args.urls:
            site = urlsplit(args.urls[0]).netloc
        try:
            asyncio.run(login(args.profile, site))
        except KeyboardInterrupt:
            sys.exit("\ninterrupted")
        return

    watchlists: list[tuple[Optional[str], str]] = []
    if args.watchlist:
        watchlists.append((args.label, args.watchlist))
    if args.watchlists is not None:
        watchlists += parse_watchlists_file(Path(args.watchlists))

    if watchlists:
        try:
            targets = asyncio.run(_collect(args, watchlists))
        except RuntimeError as e:
            sys.exit(f"error: {e}")
        except KeyboardInterrupt:
            sys.exit("\ninterrupted — nothing was scraped, collection will restart cleanly next run")
        if not targets:
            print("nothing to scrape: watchlists are empty or all items already collected")
            return
    else:
        targets = [(u, args.label) for u in parse_input_urls(args)]

    db_path = None if str(args.db).lower() == "none" else args.db
    try:
        records = asyncio.run(run(targets, args.out, args.delay, args.max_images, args.headful, args.retries, args.profile, skip_existing=not args.force, db_path=db_path))
    except KeyboardInterrupt:
        sys.exit("\ninterrupted — already-scraped items are saved; rerun to continue")
    except RuntimeError as e:
        sys.exit(f"error: {e}")

    if records:
        cats = {pick_category(r.get("category")) for r in records}
        print(f"\ndone: {len(records)} new listing(s) in {len(cats)} category folder(s): "
              + ", ".join(f"{args.out / c}" for c in sorted(cats)))


async def _dump(args: argparse.Namespace, wurl: str) -> None:
    require_playwright()
    async with async_playwright() as p:
        ctx = await open_context(p, args.profile, args.headful)
        await ctx.add_init_script(STEALTH_JS)
        page = await ctx.new_page()
        await page.goto(wurl, wait_until="domcontentloaded", timeout=60000)
        for _ in range(8):
            await page.mouse.wheel(0, 4000)
            await page.wait_for_timeout(700)
        await page.wait_for_timeout(4000)
        html = await page.content()
        out = args.dump_watchlist
        out.write_text(html, encoding="utf-8")
        print(f"saved {out} ({len(html)} bytes), final url: {page.url}")
        await ctx.close()


async def _collect(
    args: argparse.Namespace, watchlists: list[tuple[Optional[str], str]]
) -> list[tuple[str, Optional[str]]]:
    require_playwright()
    async with async_playwright() as p:
        ctx = await open_context(p, args.profile, args.headful)
        await ctx.add_init_script(STEALTH_JS)
        result: list[tuple[str, Optional[str]]] = []
        seen: set[str] = set()
        try:
            for label, wurl in watchlists:
                log(f"collecting watchlist [{label or 'no label'}]: {wurl}")
                ids = await collect_watchlist_ids(
                    ctx,
                    wurl,
                    args.max_pages,
                    args.delay,
                    args.capture_ajax,
                    getattr(args, "debug_dir", None),
                )
                new = [i for i in ids if i not in seen]
                seen.update(new)
                result.extend((f"https://{urlsplit(wurl).netloc}/itm/{i}", label) for i in new)
        finally:
            await ctx.close()
    return result


if __name__ == "__main__":
    main()
