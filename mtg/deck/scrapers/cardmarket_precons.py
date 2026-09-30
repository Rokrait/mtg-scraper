"""Scrape the Cardmarket Magic preconstructed-deck product catalog.

This is deliberately separate from :mod:`cardmarket`, which parses decklists
embedded in Cardmarket Insight articles.  The product catalog is useful for
availability and sealed-product prices, and does not contain card lists.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

_log = logging.getLogger(__name__)

BASE_URL = "https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks"
CATEGORY_ID = "18"
DEFAULT_PER_SITE = 30
DEFAULT_DELAY = 1.0
DEFAULT_BROWSER_WAIT = 5.0
DEFAULT_CHALLENGE_WAIT = 180.0
PAGE_RE = re.compile(r"\bPage\s+(\d+)\s+of\s+(\d+)\b", re.IGNORECASE)
PRICE_RE = re.compile(r"(?P<amount>[\d.]+(?:,[\d]{1,2})?)\s*€")


def find_installed_chrome() -> str | None:
    """Return an installed Google Chrome executable without using Playwright Chromium."""
    candidates = [
        shutil.which("google-chrome"),
        shutil.which("google-chrome-stable"),
        shutil.which("chromium"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        str(Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    ]
    return next((path for path in candidates if path and Path(path).is_file()), None)


@dataclass(frozen=True)
class Expansion:
    """A Cardmarket expansion option that can be used as a filter."""

    id: str
    name: str


@dataclass(frozen=True)
class Product:
    """An available sealed preconstructed product shown by Cardmarket."""

    name: str
    display_name: str
    expansion_id: str
    expansion_name: str
    url: str
    price_from: str | None
    price_eur: float | None
    available: bool = True


def _clean_text(value: str | None) -> str:
    return " ".join((value or "").split())


def _parse_price(value: str | None) -> float | None:
    if not value:
        return None
    match = PRICE_RE.search(value)
    if not match:
        return None
    amount = match.group("amount").replace(".", "").replace(",", ".")
    return float(amount)


def _without_expansion_prefix(display_name: str, expansion_name: str) -> str:
    prefix = f"{expansion_name}:"
    if display_name.casefold().startswith(prefix.casefold()):
        return display_name[len(prefix):].strip()
    return display_name


class CardmarketPreconstructedScraper:
    """Discover expansions and scrape all available products in each one.

    Cardmarket uses ``site`` as a one-based page number.  The first page has no
    ``site`` parameter in the supplied URLs; subsequent pages use
    ``site=2``, ``site=3``, and so on.
    """

    def __init__(
            self,
            base_url: str = BASE_URL,
            *,
            delay: float = DEFAULT_DELAY,
            per_site: int = DEFAULT_PER_SITE,
            session: requests.Session | None = None,
            use_browser: bool = False,
            browser_headless: bool = False,
            browser_profile: str | None = None,
            browser_wait: float = DEFAULT_BROWSER_WAIT,
            challenge_wait: float = DEFAULT_CHALLENGE_WAIT,
            chrome_executable: str | None = None,
            chrome_cdp_url: str | None = None,
            launch_chrome: bool = False,
            chrome_user_data_dir: str | None = None) -> None:
        if per_site < 1:
            raise ValueError("per_site must be positive")
        if delay < 0:
            raise ValueError("delay cannot be negative")
        if browser_wait < 0:
            raise ValueError("browser_wait cannot be negative")
        if challenge_wait < 0:
            raise ValueError("challenge_wait cannot be negative")
        self.base_url = base_url
        self.delay = delay
        self.per_site = per_site
        self.use_browser = use_browser
        self.browser_headless = browser_headless
        self.browser_profile = browser_profile
        self.browser_wait = browser_wait
        self.challenge_wait = challenge_wait
        self.chrome_executable = chrome_executable
        self.chrome_cdp_url = chrome_cdp_url
        self.launch_chrome = launch_chrome
        self.chrome_user_data_dir = chrome_user_data_dir
        self.session = session or requests.Session()
        self.session.headers.update({
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-GB,en;q=0.9",
            "User-Agent": "Mozilla/5.0 (compatible; mtg-scraper/1.0; +https://github.com/)"
        })
        self._last_request_at: float | None = None
        self._playwright = None
        self._browser = None
        self._browser_page = None
        self._connected_over_cdp = False
        self._launched_chrome = None

    def close(self) -> None:
        """Close a browser session created by this scraper, if any."""
        if self._browser and not self._connected_over_cdp:
            self._browser.close()
        if self._playwright:
            self._playwright.stop()
        if self._launched_chrome:
            _log.info("Closing Chrome launched by the scraper")
            self._launched_chrome.terminate()
            try:
                self._launched_chrome.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._launched_chrome.kill()
                self._launched_chrome.wait(timeout=5)
        self._browser = self._playwright = self._browser_page = None
        self._connected_over_cdp = False
        self._launched_chrome = None

    def _start_chrome(self) -> None:
        """Launch installed Chrome and wait until its CDP endpoint is ready."""
        if not self.chrome_cdp_url:
            self.chrome_cdp_url = "http://127.0.0.1:9222"
        endpoint = f"{self.chrome_cdp_url.rstrip('/')}/json/version"
        try:
            self.session.get(endpoint, timeout=1).raise_for_status()
            _log.info("Using an already-running Chrome CDP endpoint: %s", self.chrome_cdp_url)
            return
        except requests.RequestException:
            pass

        chrome_executable = self.chrome_executable or find_installed_chrome()
        if not chrome_executable:
            raise RuntimeError(
                "Installed Google Chrome was not found. Pass its executable path with "
                "--chrome-executable.")
        profile = Path(self.chrome_user_data_dir or "var/cardmarket-chrome-profile").expanduser()
        profile.mkdir(parents=True, exist_ok=True)
        cdp_port = urlsplit(self.chrome_cdp_url).port or 9222
        _log.info("Launching installed Chrome with profile: %s", profile)
        self._launched_chrome = subprocess.Popen([
            chrome_executable,
            f"--remote-debugging-port={cdp_port}",
            f"--user-data-dir={profile}",
            "--no-first-run",
            "--no-default-browser-check",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                self.session.get(endpoint, timeout=1).raise_for_status()
                _log.info("Chrome CDP endpoint is ready: %s", self.chrome_cdp_url)
                return
            except requests.RequestException:
                time.sleep(0.5)
        raise RuntimeError(
            f"Chrome launched but CDP did not become ready at {self.chrome_cdp_url}")

    @staticmethod
    def discover_expansions(soup: BeautifulSoup) -> list[Expansion]:
        """Read every non-``All`` option from Cardmarket's expansion select."""
        select = soup.select_one("select[id^='idExpansion'], select[name='idExpansion']")
        if not select:
            raise ValueError("Cardmarket expansion selector was not found")

        expansions: list[Expansion] = []
        seen: set[str] = set()
        for option in select.select("option"):
            expansion_id = (option.get("value") or "").strip()
            name = _clean_text(option.get_text(" ", strip=True))
            if not expansion_id or expansion_id == "0" or not name or name.casefold() == "all":
                continue
            if expansion_id in seen:
                continue
            seen.add(expansion_id)
            expansions.append(Expansion(expansion_id, name))
        return expansions

    def expansion_url(self, expansion: Expansion, page: int = 1) -> str:
        """Build a stable available-products URL for one expansion page."""
        params = {
            "searchMode": "v2",
            "idCategory": CATEGORY_ID,
            "idExpansion": expansion.id,
            "onlyAvailable": "on",
            "sortBy": "date_asc",
            "perSite": str(self.per_site),
        }
        if page > 1:
            params["site"] = str(page)
        return f"{self.base_url}?{urlencode(params)}"

    def _fetch(self, url: str, *, html: str | None = None) -> BeautifulSoup:
        if html is not None:
            return BeautifulSoup(html, "lxml")
        if self._last_request_at is not None:
            elapsed = time.monotonic() - self._last_request_at
            if elapsed < self.delay:
                time.sleep(self.delay - elapsed)
        if self.use_browser:
            return self._fetch_browser(url)
        _log.info("Fetching Cardmarket: %s", url)
        response = self.session.get(url, timeout=30)
        self._last_request_at = time.monotonic()
        if response.status_code in (403, 429):
            raise RuntimeError(
                f"Cardmarket rejected the request with HTTP {response.status_code}. "
                "Retry with --browser, or use --browser-profile with a normal browser "
                "profile that can open Cardmarket.")
        response.raise_for_status()
        if not response.text:
            raise RuntimeError(f"Cardmarket returned an empty page: {url}")
        return BeautifulSoup(response.content, "lxml")

    def _browser_content(self) -> str:
        """Read browser HTML while tolerating a navigation after verification.

        Cloudflare often starts a new navigation immediately after the human
        verification succeeds. Playwright temporarily rejects ``content()``
        during that transition, so retry briefly instead of aborting the whole
        checkpointed scrape.
        """
        if self._browser_page is None:
            raise RuntimeError("Browser page is not initialized")
        last_error: Exception | None = None
        for _ in range(120):
            try:
                return self._browser_page.content()
            except Exception as exc:
                last_error = exc
                message = str(exc).casefold()
                if "navigating" not in message and "changing the content" not in message:
                    raise
                self._browser_page.wait_for_timeout(500)
        raise RuntimeError("The Cardmarket page kept navigating while reading its HTML") from last_error

    def _fetch_browser(self, url: str) -> BeautifulSoup:
        """Fetch one page through a persistent Playwright Chromium session."""
        if self._browser_page is None:
            from playwright.sync_api import sync_playwright

            if self.launch_chrome:
                self._start_chrome()
            self._playwright = sync_playwright().start()
            if self.chrome_cdp_url:
                _log.info("Attaching to the existing Chrome instance: %s", self.chrome_cdp_url)
                try:
                    self._browser = self._playwright.chromium.connect_over_cdp(
                        self.chrome_cdp_url)
                except Exception as exc:
                    if "ECONNREFUSED" in str(exc):
                        raise RuntimeError(
                            "Could not connect to Chrome at the CDP URL. Chrome was likely "
                            "already running when --remote-debugging-port was passed, so "
                            "the flag was ignored, or Chrome requires a non-default data "
                            "directory. Quit Chrome completely and relaunch it with both "
                            "--remote-debugging-port=9222 and --user-data-dir. Retry with "
                            "the plain URL http://127.0.0.1:9222 (without Markdown brackets).") from exc
                    raise
                self._connected_over_cdp = True
                contexts = self._browser.contexts
                if not contexts:
                    raise RuntimeError("The remote Chrome instance has no browser context")
                pages = contexts[0].pages
                if pages:
                    self._browser_page = next(
                        (page for page in pages if not page.url.startswith("chrome://")),
                        pages[0])
                else:
                    self._browser_page = contexts[0].new_page()
            else:
                chrome_executable = self.chrome_executable or find_installed_chrome()
                if not chrome_executable:
                    raise RuntimeError(
                        "Installed Google Chrome was not found. Pass its executable path with "
                        "--chrome-executable.")
                _log.info("Using installed Chrome executable: %s", chrome_executable)
                if self.browser_profile:
                    self._browser = self._playwright.chromium.launch_persistent_context(
                        self.browser_profile,
                        headless=self.browser_headless,
                        executable_path=chrome_executable,
                        locale="en-GB",
                        extra_http_headers={"Accept-Language": "en-GB,en;q=0.9"})
                    self._browser_page = self._browser.pages[0] if self._browser.pages \
                        else self._browser.new_page()
                else:
                    self._browser = self._playwright.chromium.launch(
                        headless=self.browser_headless,
                        executable_path=chrome_executable)
                    self._browser_page = self._browser.new_page(
                        extra_http_headers={
                            "Accept-Language": "en-GB,en;q=0.9",
                        })
        _log.info("Fetching Cardmarket in browser: %s", url)
        self._browser_page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        # Cardmarket may return the shell first and populate the product grid
        # shortly afterwards. Waiting for the shell plus an explicit delay is
        # intentional: waiting only for DOMContentLoaded can capture an empty
        # result before Cloudflare/client-side rendering has finished.
        try:
            self._browser_page.wait_for_selector("main", timeout=15_000)
        except Exception:
            # A Cloudflare challenge may not have the normal Cardmarket main
            # element. Read the page below so we can leave it open for manual
            # verification instead of failing before the challenge is visible.
            _log.debug("Cardmarket main element not ready yet: %s", url)
        if self.browser_wait:
            self._browser_page.wait_for_timeout(int(self.browser_wait * 1000))
        html = self._browser_content()
        title = self._browser_page.title().casefold()
        body = BeautifulSoup(html, "lxml").get_text(" ", strip=True).casefold()
        challenge_terms = (
            "access denied", "checking your browser", "captcha", "unusual traffic",
            "verify you are human", "just a moment")
        if any(term in title or term in body for term in challenge_terms):
            if self.browser_headless:
                raise RuntimeError(
                    "Cardmarket returned a bot-protection page; use headed --browser mode "
                    "so the challenge can be completed manually")
            wait_description = (
                "indefinitely" if self.challenge_wait == 0
                else f"up to {self.challenge_wait:.0f} seconds")
            _log.warning(
                "Cardmarket challenge detected. Complete the verification in the open "
                "browser; waiting %s before scraping %s",
                wait_description, url)
            deadline = None if self.challenge_wait == 0 else time.monotonic() + self.challenge_wait
            challenge_cleared = False
            while deadline is None or time.monotonic() < deadline:
                self._browser_page.wait_for_timeout(1_000)
                html = self._browser_content()
                title = self._browser_page.title().casefold()
                body = BeautifulSoup(html, "lxml").get_text(" ", strip=True).casefold()
                if not any(term in title or term in body for term in challenge_terms):
                    _log.info("Cardmarket challenge cleared; scraping the rendered page")
                    challenge_cleared = True
                    break
            if not challenge_cleared and deadline is not None:
                raise RuntimeError(
                    "Cardmarket challenge was not cleared within the configured wait. "
                    "Try a normal browser profile with --browser-profile or increase "
                    "--challenge-wait, or use --challenge-wait 0 to wait indefinitely")
        self._last_request_at = time.monotonic()
        return BeautifulSoup(html, "lxml")

    @staticmethod
    def _page_count(soup: BeautifulSoup) -> int | None:
        match = PAGE_RE.search(_clean_text(soup.get_text(" ", strip=True)))
        return int(match.group(2)) if match else None

    @staticmethod
    def _next_page(soup: BeautifulSoup, current_page: int) -> int | None:
        candidates: list[int] = []
        for link in soup.select("a.pagination-control[href]"):
            query = parse_qs(urlsplit(link["href"]).query)
            for value in query.get("site", []):
                if value.isdigit() and int(value) > current_page:
                    candidates.append(int(value))
        return min(candidates) if candidates else None

    @staticmethod
    def parse_products(
            soup: BeautifulSoup,
            expansion: Expansion,
            *,
            source_url: str) -> list[Product]:
        """Parse available product cards from one results page."""
        products: list[Product] = []
        for card in soup.select("a.galleryBox[href]"):
            href = card.get("href", "")
            if "/Magic/Products/Preconstructed-Decks/" not in href:
                continue
            title_tag = card.select_one("h2.card-title")
            if not title_tag:
                continue
            display_name = _clean_text(title_tag.get_text(" ", strip=True))
            expansion_label = title_tag.select_one(".expansion-symbol[aria-label]")
            card_expansion_name = _clean_text(
                expansion_label.get("aria-label") if expansion_label else expansion.name)
            price_tag = card.select_one("p.card-text b")
            price_from = _clean_text(price_tag.get_text(" ", strip=True)) if price_tag else None
            products.append(Product(
                name=_without_expansion_prefix(display_name, card_expansion_name),
                display_name=display_name,
                expansion_id=expansion.id,
                expansion_name=card_expansion_name or expansion.name,
                url=urljoin(source_url, href),
                price_from=price_from,
                price_eur=_parse_price(price_from),
            ))
        return products

    def scrape_expansion(self, expansion: Expansion, *, max_pages: int = 0) -> dict:
        """Scrape every available product for one expansion, including empty ones."""
        products: list[Product] = []
        seen_urls: set[str] = set()
        page = 1
        total_pages: int | None = None
        pages_scraped = 0

        while True:
            if max_pages and page > max_pages:
                break
            url = self.expansion_url(expansion, page)
            soup = self._fetch(url)
            page_products = self.parse_products(soup, expansion, source_url=url)
            for product in page_products:
                if product.url not in seen_urls:
                    seen_urls.add(product.url)
                    products.append(product)
            pages_scraped += 1
            total_pages = total_pages or self._page_count(soup)

            next_page = self._next_page(soup, page)
            if total_pages is not None:
                next_page = page + 1 if page < total_pages else None
            elif next_page is None and len(page_products) >= self.per_site:
                next_page = page + 1
            if not next_page:
                break
            page = next_page

        return {
            "id": expansion.id,
            "name": expansion.name,
            "url": self.expansion_url(expansion),
            "pages": pages_scraped,
            "scraped": True,
            "scraped_at": datetime.now(timezone.utc).isoformat(),
            "products": [asdict(product) for product in products],
        }

    def scrape(
            self,
            *,
            expansions: Iterable[Expansion] | None = None,
            max_expansions: int = 0,
            max_pages: int = 0) -> dict:
        """Discover expansions and return a JSON-serializable availability catalog."""
        if expansions is None:
            catalog_soup = self._fetch(self.base_url)
            discovered = self.discover_expansions(catalog_soup)
        else:
            discovered = list(expansions)
        if max_expansions:
            discovered = discovered[:max_expansions]

        try:
            results = []
            total_expansions = len(discovered)
            for index, expansion in enumerate(discovered, start=1):
                result = self.scrape_expansion(expansion, max_pages=max_pages)
                results.append(result)
                _log.info(
                    "Scraped %d available decks from %s (%s) [%d/%d]",
                    len(result["products"]), expansion.name, expansion.id,
                    index, total_expansions)
            return {
                "source": self.base_url,
                "category": "Preconstructed Decks",
                "only_available": True,
                "sort": "date_asc",
                "per_site": self.per_site,
                "scraped_at": datetime.now(timezone.utc).isoformat(),
                "expansions": results,
            }
        finally:
            self.close()


__all__ = [
    "BASE_URL",
    "CATEGORY_ID",
    "CardmarketPreconstructedScraper",
    "DEFAULT_BROWSER_WAIT",
    "DEFAULT_CHALLENGE_WAIT",
    "Expansion",
    "Product",
    "find_installed_chrome",
]
