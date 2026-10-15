"""Scrape the signed-in user's Cardmarket wants list.

Cardmarket keeps your "Wants" at::

    https://www.cardmarket.com/en/Magic/Wants

The page requires a login.  The scraper reuses the same challenge-capable
Chrome session as the seller-offers scraper, so a copied Chrome profile that is
already logged in to Cardmarket will show the list.  If the page is a login
page, the scraper leaves the window open (like the Cloudflare challenge) so the
you can log in, then reads the rendered table.

The wants table is ``#WantsListTable``: each row has the card name in ``td.name``
and the wanted amount in an element with a ``data-amount`` attribute.  The output
is a wants list (``<qty>TAB<name>``) that can be fed straight into
``scrape_cardmarket_user_offers.py --wants-file``.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from bs4 import BeautifulSoup

from mtg.deck.scrapers.cardmarket_base import (
    CardmarketFetcher,
    DEFAULT_BROWSER_WAIT,
    DEFAULT_CHALLENGE_WAIT,
    DEFAULT_DELAY,
    clean_text,
)
from mtg.deck.scrapers.cardmarket_user_offers import normalize_card_name

_log = logging.getLogger(__name__)

WANTS_URL = "https://www.cardmarket.com/en/Magic/Wants"
PAGE_RE = re.compile(r"\bPage\s+(\d+)\s+of\s+(\d+)\b", re.IGNORECASE)
WANTS_TABLE_SELECTOR = "#WantsListTable"
_LOGIN_SELECTOR = (
    "input[name='loginUsername'], input[name='username'], form[action*='Login'], #loginForm"
)


@dataclass(frozen=True)
class WantedEntry:
    """One entry of a Cardmarket wants list."""

    name: str
    quantity: int
    expansion: str | None = None


def parse_wants_table(soup: BeautifulSoup) -> list[WantedEntry]:
    """Parse ``#WantsListTable`` rows into wanted entries."""
    entries: list[WantedEntry] = []
    table = soup.select_one(WANTS_TABLE_SELECTOR)
    if table is None:
        return entries
    rows = table.select("tbody tr") or table.select("tr")
    for row in rows:
        name_cell = row.select_one("td.name") or row.select_one("td[class*='name']")
        if name_cell is None:
            link = row.select_one("a[href*='/Products/Singles/']")
            if link is None:
                continue
            name_cell = link
        link = (
            name_cell.select_one("a[href*='/Products/Singles/']")
            or name_cell.select_one("a:last-of-type")
            or name_cell
        )
        name = clean_text(link.get_text(" ", strip=True))
        # Some layouts prefix the name cell text with the amount.
        name = re.sub(r"^\s*\d+\s*[x×]?\s*", "", name).strip()
        if not name:
            continue

        quantity = None
        for amount in row.select("[data-amount]"):
            raw = (amount.get("data-amount") or "").strip()
            if raw.isdigit() and int(raw) > 0:
                quantity = int(raw)
                break
        if quantity is None:
            match = re.search(r"\b(\d+)\b", name_cell.get_text(" ", strip=True))
            quantity = int(match.group(1)) if match else 1

        expansion = None
        expansion_tag = row.select_one("[data-expansion-name], td.expansion, [class*='expansion']")
        if expansion_tag is not None:
            expansion = clean_text(
                expansion_tag.get("data-expansion-name")
                or expansion_tag.get_text(" ", strip=True)) or None

        entries.append(WantedEntry(name, quantity, expansion))
    return entries


def _looks_logged_out(soup: BeautifulSoup) -> bool:
    return soup.select_one(_LOGIN_SELECTOR) is not None


class CardmarketWantsScraper(CardmarketFetcher):
    """Read the signed-in user's Cardmarket wants list."""

    def __init__(
            self,
            url: str = WANTS_URL,
            *,
            filters: dict[str, str | list[str]] | None = None,
            delay: float = DEFAULT_DELAY,
            max_pages: int = 0,
            session=None,
            dump_dir: str | Path | None = None,
            use_browser: bool = False,
            browser_headless: bool = False,
            browser_profile: str | None = None,
            browser_wait: float = DEFAULT_BROWSER_WAIT,
            challenge_wait: float = DEFAULT_CHALLENGE_WAIT,
            chrome_executable: str | None = None,
            chrome_cdp_url: str | None = None,
            launch_chrome: bool = False,
            chrome_user_data_dir: str | None = None) -> None:
        split = urlsplit(url)
        base_url = f"{split.scheme}://{split.netloc}{split.path}" if split.scheme else url
        query = parse_qs(split.query, keep_blank_values=True)
        query.pop("site", None)
        if filters:
            for key, value in filters.items():
                query[key] = [value] if isinstance(value, str) else list(value)
        super().__init__(
            base_url,
            delay=delay,
            session=session,
            use_browser=use_browser,
            browser_headless=browser_headless,
            browser_profile=browser_profile,
            browser_wait=browser_wait,
            challenge_wait=challenge_wait,
            chrome_executable=chrome_executable,
            chrome_cdp_url=chrome_cdp_url,
            launch_chrome=launch_chrome,
            chrome_user_data_dir=chrome_user_data_dir)
        self.filters = query
        self.max_pages = max_pages
        self.dump_dir = Path(dump_dir) if dump_dir else None

    def wants_url(self, page: int = 1) -> str:
        params: list[tuple[str, str]] = []
        for key, values in self.filters.items():
            params.extend((key, value) for value in values)
        if page > 1:
            params.append(("site", str(page)))
        query = urlencode(params)
        return f"{self.base_url}?{query}" if query else self.base_url

    def _dump(self, url: str, soup: BeautifulSoup) -> None:
        if self.dump_dir is None:
            return
        self.dump_dir.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", url)[-120:].strip("_")
        (self.dump_dir / f"{slug}.html").write_text(soup.prettify(), encoding="utf-8")

    def _wait_for_login(self) -> BeautifulSoup:
        if self._browser_page is None or not self.use_browser:
            raise RuntimeError(
                "Cardmarket wants need a logged-in session. Run with --launch-chrome on a "
                "profile that is logged in (see --copy-chrome-profile), then retry.")
        wait = "indefinitely" if self.challenge_wait == 0 else f"up to {self.challenge_wait:.0f}s"
        _log.warning(
            "Cardmarket wants page shows a login form. Log in in the open browser; waiting %s.",
            wait)
        deadline = None if self.challenge_wait == 0 else time.monotonic() + self.challenge_wait
        while deadline is None or time.monotonic() < deadline:
            self._browser_page.wait_for_timeout(1_000)
            soup = BeautifulSoup(self._browser_content(), "lxml")
            if soup.select_one(WANTS_TABLE_SELECTOR):
                _log.info("Wants table is available; reading it")
                return soup
        raise RuntimeError(
            "Timed out waiting for the Cardmarket wants list to load. Log in in the open "
            "browser, or copy a logged-in Chrome profile with --copy-chrome-profile.")

    @staticmethod
    def _total_pages(soup: BeautifulSoup) -> int | None:
        match = PAGE_RE.search(clean_text(soup.get_text(" ", strip=True)))
        if match:
            return int(match.group(2))
        pages: list[int] = []
        for link in soup.select("a.pagination-control[href], a[href*='site=']"):
            query = parse_qs(urlsplit(link.get("href", "")).query)
            for value in query.get("site", []):
                if value.isdigit():
                    pages.append(int(value))
        return max(pages) if pages else None

    def _fetch_wants(self, url: str) -> BeautifulSoup:
        soup = self.fetch(url)
        self._dump(url, soup)
        if soup.select_one(WANTS_TABLE_SELECTOR) is None and _looks_logged_out(soup):
            return self._wait_for_login()
        return soup

    def scrape(self, *, close: bool = False) -> dict:
        """Read the wants list (all pages) and return a JSON-serializable report."""
        entries: list[WantedEntry] = []
        seen: set[tuple] = set()
        page = 1
        total_pages: int | None = None
        try:
            while True:
                if self.max_pages and page > self.max_pages:
                    break
                soup = self._fetch_wants(self.wants_url(page))
                page_entries = parse_wants_table(soup)
                for entry in page_entries:
                    key = (normalize_card_name(entry.name), entry.quantity, entry.expansion)
                    if key not in seen:
                        seen.add(key)
                        entries.append(entry)
                total_pages = total_pages or self._total_pages(soup)
                if total_pages is None or page >= total_pages:
                    break
                page += 1

            if not entries:
                if not self.use_browser:
                    raise RuntimeError(
                        "No wants were found. The wants list needs a logged-in browser session; "
                        "use --launch-chrome with a copied profile.")
                _log.warning(
                    "No wants found on %s. Is the account logged in and the list non-empty?",
                    self.base_url)

            return {
                "source": self.base_url,
                "scraped_at": datetime.now(timezone.utc).isoformat(),
                "count": len(entries),
                "total_cards": sum(entry.quantity for entry in entries),
                "text": "".join(f"{entry.quantity}\t{entry.name}\n" for entry in entries),
                "cards": [asdict(entry) for entry in entries],
            }
        finally:
            if close:
                self.close()


__all__ = [
    "WANTS_URL",
    "WantedEntry",
    "CardmarketWantsScraper",
    "parse_wants_table",
]
