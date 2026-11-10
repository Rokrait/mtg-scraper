"""Scrape the signed-in user's Cardmarket wants lists.

Cardmarket keeps your wants lists at::

    https://www.cardmarket.com/en/Magic/Wants

That overview page shows every saved list (its name, id and card counts) and
links each one to ``https://www.cardmarket.com/en/Magic/Wants/<id>``.  An
individual list page holds a ``#WantsListTable`` section whose amount cell
carries ``data-amount`` and whose name cell links to the card.

The pages need a login.  The scraper reuses the same challenge-capable Chrome
session as the other Cardmarket scrapers and logs in by itself: Chrome's password
manager has already filled the saved username/password into the login form, so
the scraper just submits it.  If the fields are not pre-filled (no saved
credentials) it falls back to leaving the window open for a manual login.

The report carries, per list, a decklist (``<qty> <name>`` per line, sorted by
name) plus the tab-separated wants form; both feed
``scrape_cardmarket_user_offers.py --wants-file``.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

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
LIST_HREF_RE = re.compile(r"/Magic/Wants/(\d+)(?:[/?#]|$)")
_LOGIN_FORM_SELECTOR = "form[action*='User_Login']"
_USERNAME_SELECTOR = "input[name='username']"
_PASSWORD_SELECTOR = "input[name='userPassword'], input[type='password']"
_LOGIN_SELECTOR = (
    "input[name='loginUsername'], input[name='username'], form[action*='Login'], #loginForm"
)


@dataclass(frozen=True)
class WantedEntry:
    """One entry of a Cardmarket wants list."""

    name: str
    quantity: int
    # Expansions the want is restricted to; empty means "Any" (every printing).
    expansions: tuple[str, ...] = ()


@dataclass(frozen=True)
class WantsList:
    """A named Cardmarket wants list shown on the wants overview page."""

    name: str
    id: str | None
    url: str
    wants_count: int | None = None
    cards_count: int | None = None


def _expansion_names(tag) -> tuple[str, ...]:
    """The expansions of a wants row; one per line/element, ``Any`` means none.

    A want can be limited to several expansions at once.  Joining the cell's
    text with spaces would run them together ("Masters 25 Time Spiral"), so the
    text nodes are kept apart and split on line breaks.
    """
    attribute = tag.get("data-expansion-name")
    parts = [attribute] if attribute else tag.get_text("\n").splitlines()
    names: list[str] = []
    for part in parts:
        name = clean_text(part)
        if name and name.casefold() != "any" and name not in names:
            names.append(name)
    return tuple(names)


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
            link = row.select_one("a[href*='/Magic/Cards/'], a[href*='/Products/Cards/'], a[href*='/Products/Singles/']")
            if link is None:
                continue
            name_cell = link
        link = (
            name_cell.select_one("a[href*='/Magic/Cards/'], a[href*='/Products/Cards/'], a[href*='/Products/Singles/']")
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

        expansion_tag = row.select_one("[data-expansion-name], td.expansion, [class*='expansion']")
        expansions = _expansion_names(expansion_tag) if expansion_tag is not None else ()

        entries.append(WantedEntry(name, quantity, expansions))
    return entries


def parse_wants_lists(soup: BeautifulSoup, base_url: str = WANTS_URL) -> list[WantsList]:
    """Parse the wants overview page into its named lists."""
    lists: list[WantsList] = []
    seen: set[str] = set()
    cards = soup.select(".article-teaser-portrait") or soup.select(".card")
    for card in cards:
        title = card.select_one("h3.card-title") or card.select_one("h3")
        link = card.select_one("a[href*='/Magic/Wants/']")
        if title is None or link is None:
            continue
        match = LIST_HREF_RE.search(link.get("href", ""))
        if match is None:
            continue
        list_id = match.group(1)
        if list_id in seen:
            continue
        seen.add(list_id)

        name = clean_text(title.get_text(" ", strip=True))
        if not name:
            continue

        wants_count = cards_count = None
        subtitle = card.select_one("h4")
        if subtitle is not None:
            text = clean_text(subtitle.get_text(" ", strip=True))
            wants_match = re.search(r"(\d+)\s*Wants?", text)
            cards_match = re.search(r"(\d+)\s*Cards?", text)
            wants_count = int(wants_match.group(1)) if wants_match else None
            cards_count = int(cards_match.group(1)) if cards_match else None

        lists.append(WantsList(
            name=name,
            id=list_id,
            url=urljoin(base_url, link.get("href", "")),
            wants_count=wants_count,
            cards_count=cards_count))
    return lists


def entry_report(entry: WantedEntry) -> dict:
    """An entry for the JSON report: ``expansions`` plus the legacy joined ``expansion``."""
    card = asdict(entry)
    card["expansions"] = list(entry.expansions)
    card["expansion"] = " | ".join(entry.expansions) or None
    return card


def decklist_text(entries: list[WantedEntry]) -> str:
    """Render entries as a decklist (``qty name``), one card per line, sorted by name."""
    return "".join(
        f"{entry.quantity} {entry.name}\n"
        for entry in sorted(entries, key=lambda entry: entry.name.casefold()))


def _looks_logged_out(soup: BeautifulSoup) -> bool:
    return soup.select_one(_LOGIN_SELECTOR) is not None


class CardmarketWantsScraper(CardmarketFetcher):
    """Read the signed-in user's Cardmarket wants lists."""

    def __init__(
            self,
            url: str = WANTS_URL,
            *,
            filters: dict[str, str | list[str]] | None = None,
            list_names: list[str] | None = None,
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
        self.list_names = list_names or []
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

    @staticmethod
    def _is_list_url(url: str) -> bool:
        return bool(LIST_HREF_RE.search(urlsplit(url).path))

    @staticmethod
    def _list_page_url(url: str, page: int) -> str:
        if page <= 1:
            return url
        separator = "&" if urlsplit(url).query else "?"
        return f"{url}{separator}{urlencode({'site': page})}"

    def _dump(self, url: str, soup: BeautifulSoup) -> None:
        if self.dump_dir is None:
            return
        self.dump_dir.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", url)[-120:].strip("_")
        (self.dump_dir / f"{slug}.html").write_text(soup.prettify(), encoding="utf-8")

    def _auto_login(self) -> bool:
        """Submit the login form using the credentials Chrome already saved.

        Chrome's password manager pre-fills the saved username/password into the
        form, so the scraper only has to submit it.  Returns ``True`` when it
        triggered the submit, ``False`` when the fields are empty (no saved
        credentials) so the caller should wait for a manual login.
        """
        if not self.use_browser or self._browser_page is None:
            return False
        page = self._browser_page
        username = page.query_selector(_USERNAME_SELECTOR)
        password = page.query_selector(_PASSWORD_SELECTOR)
        if username is None or password is None:
            return False
        if not username.input_value() or not password.input_value():
            return False
        _log.info("Submitting the Cardmarket login form with the saved credentials")
        form = page.query_selector(_LOGIN_FORM_SELECTOR)
        try:
            password.click()
            page.keyboard.press("Enter")
        except Exception:  # noqa: BLE001 - fall back to a direct submit
            if form is not None:
                page.evaluate("(form) => form.submit()", form)
        return True

    def _login_and_wait(self) -> BeautifulSoup:
        if self._browser_page is None or not self.use_browser:
            raise RuntimeError(
                "Cardmarket wants need a logged-in session. Run with --launch-chrome on a "
                "profile that is logged in (see --copy-chrome-profile), then retry.")
        if not self._auto_login():
            wait = "indefinitely" if self.challenge_wait == 0 else f"up to {self.challenge_wait:.0f}s"
            _log.warning(
                "Cardmarket wants page shows a login form and no saved credentials were "
                "pre-filled. Log in in the open browser; waiting %s.", wait)
        else:
            _log.info("Waiting for the Cardmarket login to complete")
        deadline = None if self.challenge_wait == 0 else time.monotonic() + self.challenge_wait
        while deadline is None or time.monotonic() < deadline:
            self._browser_page.wait_for_timeout(1_000)
            soup = BeautifulSoup(self._browser_content(), "lxml")
            if not _looks_logged_out(soup):
                _log.info("Logged in to Cardmarket")
                return soup
        raise RuntimeError(
            "Timed out waiting for the Cardmarket login. Log in in the open browser, or copy "
            "a logged-in Chrome profile with --copy-chrome-profile.")

    def _fetch_page(self, url: str) -> BeautifulSoup:
        soup = self.fetch(url)
        if _looks_logged_out(soup):
            soup = self._login_and_wait()
        self._dump(url, soup)
        return soup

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

    def resolve_lists(self) -> list[WantsList]:
        """Return the wants lists to scrape (all lists, or the requested names)."""
        if self._is_list_url(self.base_url):
            soup = self._fetch_page(self.wants_url())
            title = soup.select_one("h1, h2")
            name = clean_text(title.get_text(" ", strip=True)) if title else self.base_url
            return [WantsList(name=name, id=urlsplit(self.base_url).path.rsplit("/", 1)[-1],
                              url=self.base_url)]

        overview = self._fetch_page(self.wants_url())
        found = parse_wants_lists(overview, self.base_url)
        if self.list_names:
            wanted = [name.casefold() for name in self.list_names]
            by_name = {lst.name.casefold(): lst for lst in found}
            missing = [name for name in wanted if name not in by_name]
            if missing:
                _log.warning(
                    "No wants list named %s. Available lists: %s",
                    ", ".join(missing), ", ".join(lst.name for lst in found) or "(none)")
            found = [by_name[name] for name in wanted if name in by_name]
        if not found:
            raise RuntimeError(
                "No Cardmarket wants lists were found. Is the account logged in and are the "
                "lists non-empty?")
        return found

    def _scrape_list(self, wants_list: WantsList) -> list[WantedEntry]:
        entries: list[WantedEntry] = []
        seen: set[tuple] = set()
        page = 1
        total_pages: int | None = None
        while True:
            if self.max_pages and page > self.max_pages:
                break
            soup = self._fetch_page(self._list_page_url(wants_list.url, page))
            for entry in parse_wants_table(soup):
                key = (normalize_card_name(entry.name), entry.quantity, entry.expansions)
                if key not in seen:
                    seen.add(key)
                    entries.append(entry)
            total_pages = total_pages or self._total_pages(soup)
            if total_pages is None or page >= total_pages:
                break
            page += 1
        return entries

    def scrape(self, *, close: bool = False) -> dict:
        """Read every wants list and return a JSON-serializable report."""
        try:
            targets = self.resolve_lists()
            reports: list[dict] = []
            combined_cards: list[dict] = []
            for wants_list in targets:
                entries = self._scrape_list(wants_list)
                text = "".join(f"{entry.quantity}\t{entry.name}\n" for entry in entries)
                _log.info(
                    "List %r: %d wants (%d cards) from %s",
                    wants_list.name, len(entries), sum(e.quantity for e in entries), wants_list.url)
                for entry in entries:
                    card = entry_report(entry)
                    card["list"] = wants_list.name
                    combined_cards.append(card)
                reports.append({
                    **asdict(wants_list),
                    "count": len(entries),
                    "total_cards": sum(entry.quantity for entry in entries),
                    "text": text,
                    "decklist": decklist_text(entries),
                    "cards": [entry_report(entry) for entry in entries],
                })

            if not reports:
                if not self.use_browser:
                    raise RuntimeError(
                        "No wants were found. The wants lists need a logged-in browser session; "
                        "use --launch-chrome with a copied profile.")
                _log.warning(
                    "No wants found on %s. Is the account logged in and the lists non-empty?",
                    self.base_url)

            return {
                "source": self.base_url,
                "scraped_at": datetime.now(timezone.utc).isoformat(),
                "lists": reports,
                "count": sum(report["count"] for report in reports),
                "total_cards": sum(report["total_cards"] for report in reports),
                "text": "".join(report["text"] for report in reports),
                "cards": combined_cards,
            }
        finally:
            if close:
                self.close()


__all__ = [
    "WANTS_URL",
    "WantedEntry",
    "WantsList",
    "CardmarketWantsScraper",
    "decklist_text",
    "entry_report",
    "parse_wants_table",
    "parse_wants_lists",
]
