"""Cardmarket login detection, the shared login flow, and profile copying."""

from __future__ import annotations

import importlib.util
import json
import logging
import random
import time
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from mtg.deck.scrapers.cardmarket_base import (
    CardmarketChallengeError,
    CardmarketFetcher,
    CardmarketLoginError,
    LOGIN_FORM_SELECTOR,
    LOGIN_START_URL,
    LOGIN_TRIGGER_SELECTOR,
    PASSWORD_SELECTOR,
    USERNAME_SELECTOR,
    chrome_profile_in_use,
    copy_chrome_profile,
    find_chrome_profile,
    looks_logged_out,
)
from mtg.deck.scrapers.cardmarket_precon_prices import (
    CardmarketPreconPriceScraper,
    PriceTarget,
    scrape_prices,
)
from mtg.deck.scrapers.cardmarket_precons import (
    CardmarketPreconstructedScraper,
    Expansion,
)
from mtg.deck.scrapers.cardmarket_wants import CardmarketWantsScraper, parse_wants_table

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "cardmarket_login"
PRODUCT = ("https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks/"
           "Commander-Masters-Enduring-Enchantments-Commander-Deck")
OTHER = ("https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks/"
         "Commander-Wilds-of-Eldraine-Virtue-and-Valor-Commander-Deck")
WANTS_HTML = """
<table id="WantsListTable"><tbody>
  <tr><td class="name"><a href="/en/Magic/Products/Singles/New-Card">New Card</a></td>
    <td data-amount="3">3</td></tr>
</tbody></table>
"""
SECRET_USER = "saved-user-8f3a"
SECRET_PASSWORD = "saved-password-2c7d"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _script(name: str):
    path = Path(__file__).resolve().parents[1] / "scripts" / name
    spec = importlib.util.spec_from_file_location(name.replace(".py", ""), path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class FakeElement:
    def __init__(self, value: str = "", on_click=None):
        self._value = value
        self._on_click = on_click
        self.clicked = False

    def input_value(self) -> str:
        return self._value

    def click(self) -> None:
        self.clicked = True
        if self._on_click is not None:
            self._on_click()


class FakeKeyboard:
    def __init__(self, page: "FakeLoginPage"):
        self.page = page

    def press(self, key: str) -> None:
        if key == "Enter":
            self.page.submit()


class FakeLoginPage:
    """The small Playwright page surface the login flow and fetcher use."""

    def __init__(
            self,
            pages: dict[str, tuple[str, str] | str],
            *,
            prefill: tuple[str, str] = (SECRET_USER, SECRET_PASSWORD),
            manual_after: int | None = None):
        self.pages = pages
        self.prefill = prefill
        self.manual_after = manual_after
        self.current_url = ""
        self.logged_in = False
        self.form_visible = False
        self.gotos: list[str] = []
        self.content_calls = 0
        self.login_trigger_clicked = False
        self.submitted = False
        self.keyboard = FakeKeyboard(self)

    @property
    def url(self) -> str:
        return self.current_url

    def goto(self, url: str, **_kwargs) -> None:
        self.current_url = url
        self.gotos.append(url)

    def wait_for_timeout(self, _milliseconds: int) -> None:
        return None

    def wait_for_selector(self, selector: str, timeout: int | None = None) -> bool:
        if selector == "main":
            return True
        if selector == LOGIN_FORM_SELECTOR and self.form_visible:
            return True
        raise RuntimeError(f"selector not found: {selector}")

    def title(self) -> str:
        return ""

    def content(self) -> str:
        self.content_calls += 1
        if self.current_url == LOGIN_START_URL:
            if (self.manual_after is not None and not self.logged_in
                    and self.content_calls >= self.manual_after):
                self.logged_in = True
            if self.logged_in:
                return fixture("start_logged_in.html")
            if self.form_visible:
                return fixture("start_login_form.html")
            return fixture("start_logged_out.html")
        page = self.pages.get(self.current_url)
        if page is None:
            return ""
        if isinstance(page, tuple):
            return page[1] if self.logged_in else page[0]
        return page

    def query_selector(self, selector: str):
        if selector == LOGIN_FORM_SELECTOR:
            return FakeElement() if self.form_visible else None
        if selector == LOGIN_TRIGGER_SELECTOR:
            if self.current_url == LOGIN_START_URL and not self.logged_in:
                return FakeElement(on_click=self._show_form)
            return None
        if selector == USERNAME_SELECTOR:
            return FakeElement(self.prefill[0]) if self.form_visible and self.prefill[0] else None
        if selector == PASSWORD_SELECTOR:
            return FakeElement(self.prefill[1]) if self.form_visible and self.prefill[1] else None
        return None

    def _show_form(self) -> None:
        self.form_visible = True
        self.login_trigger_clicked = True

    def submit(self) -> None:
        self.logged_in = True
        self.submitted = True
        self.form_visible = False

    def evaluate(self, script: str, _element=None):
        if "buttons" in script:
            return -1  # no "Show more results" button
        return None

    def eval_on_selector_all(self, _selector: str, _script: str) -> int:
        return 0


class LoginFetcher(CardmarketFetcher):
    """Drive the base fetcher through a fake page instead of Playwright."""

    def __init__(self, page: FakeLoginPage, **kwargs):
        super().__init__(use_browser=True, delay=0, jitter=0, **kwargs)
        self._browser_page = page
        self.requested: list[str] = []

    def _fetch_browser(self, url: str) -> BeautifulSoup:
        self.requested.append(url)
        self._browser_page.goto(url)
        self._browser_page.wait_for_timeout(0)
        return BeautifulSoup(self._browser_page.content(), "lxml")


def test_detects_login_required_pages_in_two_languages_and_the_form():
    assert looks_logged_out(BeautifulSoup(fixture("please_login_en.html"), "lxml"))
    assert looks_logged_out(BeautifulSoup(fixture("please_login_de.html"), "lxml"))
    assert looks_logged_out(BeautifulSoup(fixture("logged_out_form.html"), "lxml"))


def test_a_normal_category_page_is_not_logged_out():
    soup = BeautifulSoup(fixture("normal_category.html"), "lxml")
    assert not looks_logged_out(soup)
    assert soup.select_one(LOGIN_TRIGGER_SELECTOR) is not None


def test_login_flow_opens_start_clicks_login_and_retries_once(caplog):
    page = FakeLoginPage({
        PRODUCT: (fixture("please_login_en.html"), fixture("normal_category.html")),
    })
    fetcher = LoginFetcher(page, challenge_wait=1)
    caplog.set_level(logging.DEBUG)

    soup = fetcher.fetch(PRODUCT)

    assert "Example Deck" in soup.get_text()
    assert page.gotos == [PRODUCT, LOGIN_START_URL, PRODUCT]
    assert page.login_trigger_clicked and page.submitted
    assert SECRET_USER not in caplog.text
    assert SECRET_PASSWORD not in caplog.text


def test_login_flow_without_saved_credentials_waits_for_a_manual_login(caplog):
    page = FakeLoginPage({
        PRODUCT: (fixture("please_login_en.html"), fixture("normal_category.html")),
    }, prefill=("", ""), manual_after=4)
    fetcher = LoginFetcher(page, challenge_wait=1)
    caplog.set_level(logging.DEBUG)

    soup = fetcher.fetch(PRODUCT)

    assert "Example Deck" in soup.get_text()
    assert "No saved credentials" in caplog.text
    assert not page.submitted


def test_manual_login_is_bounded_by_challenge_wait():
    page = FakeLoginPage({
        PRODUCT: (fixture("please_login_en.html"), fixture("normal_category.html")),
    }, prefill=("", ""))
    fetcher = LoginFetcher(page, challenge_wait=0.01)

    with pytest.raises(CardmarketLoginError, match="Timed out waiting"):
        fetcher.fetch(PRODUCT)


def test_login_without_a_browser_explains_the_profile_copy():
    fetcher = CardmarketFetcher(use_browser=False, delay=0)
    with pytest.raises(CardmarketLoginError, match="copy-chrome-profile"):
        fetcher._login_and_retry(PRODUCT)


def test_pace_keeps_the_delay_and_adds_jitter(monkeypatch):
    fetcher = CardmarketFetcher(delay=2.0, jitter=1.0)
    fetcher._last_request_at = 100.0
    sleeps: list[float] = []
    monkeypatch.setattr(time, "monotonic", lambda: 100.5)
    monkeypatch.setattr(time, "sleep", lambda seconds: sleeps.append(seconds))
    monkeypatch.setattr(random, "uniform", lambda _low, _high: 0.5)

    fetcher._pace()

    assert sleeps == [pytest.approx(1.5), 0.5]


def test_challenge_error_is_a_distinct_class():
    assert issubclass(CardmarketChallengeError, RuntimeError)


def test_precon_category_login_keeps_the_checkpoint(tmp_path):
    scraper = CardmarketPreconstructedScraper(
        delay=0, use_browser=True, challenge_wait=1)
    expansion = Expansion("1718", "Aether Revolt")
    url = scraper.expansion_url(expansion)
    page = FakeLoginPage({
        url: (fixture("please_login_en.html"), fixture("normal_category.html")),
    })
    scraper._browser_page = page
    output = tmp_path / "catalog.json"

    data = _script("scrape_cardmarket_precons.py")._scrape_with_checkpoint(
        scraper, [expansion], output, max_pages=0, fresh=True)

    saved = json.loads(output.read_text(encoding="utf-8"))
    assert saved["expansions"][0]["scraped"] is True
    assert len(saved["expansions"][0]["products"]) == 1
    assert data["expansions"][0]["products"] == saved["expansions"][0]["products"]
    assert LOGIN_START_URL in page.gotos


def test_precon_price_login_keeps_the_checkpoint(tmp_path):
    scraper = CardmarketPreconPriceScraper(
        delay=0, use_browser=True, challenge_wait=1)
    offers_url = scraper.offers_url(PRODUCT)
    page = FakeLoginPage({
        offers_url: (
            fixture("please_login_en.html"),
            (Path(__file__).resolve().parent / "fixtures" / "precon_prices"
             / "product_offers.html").read_text(encoding="utf-8"),
        ),
    })
    scraper._browser_page = page
    output = tmp_path / "prices.json"

    data = scrape_prices(scraper, [PriceTarget(PRODUCT)], output)

    assert data["complete"] is True
    assert data["products"][PRODUCT]["status"] == "ok"
    assert LOGIN_START_URL in page.gotos


def test_price_scrape_stops_after_a_login_failure(tmp_path):
    scraper = CardmarketPreconPriceScraper(
        delay=0, use_browser=True, challenge_wait=0.01)
    first = scraper.offers_url(PRODUCT)
    second = scraper.offers_url(OTHER)
    page = FakeLoginPage({
        first: (fixture("please_login_en.html"), fixture("normal_category.html")),
        second: (fixture("please_login_en.html"), fixture("normal_category.html")),
    }, prefill=("", ""))
    scraper._browser_page = page
    output = tmp_path / "prices.json"

    data = scrape_prices(
        scraper, [PriceTarget(PRODUCT), PriceTarget(OTHER)], output)

    assert data["complete"] is False
    assert data["products"][PRODUCT]["status"] == "error"
    assert OTHER not in data["products"]
    assert page.gotos.count(second) == 0


def test_wants_still_logs_in_through_the_shared_flow():
    scraper = CardmarketWantsScraper(delay=0, use_browser=True, challenge_wait=1)
    url = scraper.wants_url()
    page = FakeLoginPage({url: (fixture("please_login_en.html"), WANTS_HTML)})
    scraper._browser_page = page

    soup = scraper._fetch_page(url)

    entries = parse_wants_table(soup)
    assert [entry.name for entry in entries] == ["New Card"]
    assert LOGIN_START_URL in page.gotos


def test_copy_profile_copies_the_selected_profile_as_default(tmp_path):
    root = tmp_path / "Chrome"
    for name, marker in (("Default", "default-cookie"), ("Profile 1", "profile-1-cookie")):
        profile = root / name
        profile.mkdir(parents=True)
        (profile / "Preferences").write_text("{}", encoding="utf-8")
        (profile / "Cookies").write_text(marker, encoding="utf-8")
    (root / "Local State").write_text("local-state", encoding="utf-8")
    dest = tmp_path / "scraper-profile"

    assert find_chrome_profile(root, "Profile 1") == root / "Profile 1"
    copy_chrome_profile(root, dest, profile="Profile 1")

    assert (dest / "Default" / "Cookies").read_text(encoding="utf-8") == "profile-1-cookie"
    assert (dest / "Local State").read_text(encoding="utf-8") == "local-state"
    assert not (dest / "Profile 1").exists()


def test_copy_profile_rejects_an_unknown_profile(tmp_path):
    root = tmp_path / "Chrome"
    for name in ("Default", "Profile 1"):
        (root / name).mkdir(parents=True)
        (root / name / "Preferences").write_text("{}", encoding="utf-8")

    with pytest.raises(RuntimeError, match="Available profiles: Default, Profile 1"):
        copy_chrome_profile(root, tmp_path / "scraper-profile", profile="Profile 9")


def test_copy_profile_refuses_a_locked_chrome(tmp_path):
    root = tmp_path / "Chrome"
    (root / "Default").mkdir(parents=True)
    (root / "Default" / "Preferences").write_text("{}", encoding="utf-8")
    (root / "SingletonLock").write_text("locked", encoding="utf-8")
    assert chrome_profile_in_use(root)

    with pytest.raises(RuntimeError, match="quit Chrome completely"):
        copy_chrome_profile(root, tmp_path / "scraper-profile")


def test_copy_profile_refuses_an_existing_destination(tmp_path):
    root = tmp_path / "Chrome"
    (root / "Default").mkdir(parents=True)
    (root / "Default" / "Preferences").write_text("{}", encoding="utf-8")
    dest = tmp_path / "scraper-profile"
    dest.mkdir()

    with pytest.raises(RuntimeError, match="already exists"):
        copy_chrome_profile(root, dest)


def test_precon_scripts_offer_the_profile_copy_options():
    for name in ("scrape_cardmarket_precons.py", "scrape_cardmarket_precon_prices.py"):
        args = _script(name).build_parser().parse_args([])
        assert args.copy_chrome_profile is False
        assert args.chrome_source_profile is None
        assert args.chrome_profile_name == "Default"
        assert args.delay == 2.0


def test_every_cardmarket_script_uses_the_same_default_profile():
    from mtg.deck.scrapers.cardmarket_base import DEFAULT_CHROME_PROFILE
    for name in (
            "scrape_cardmarket_precons.py",
            "scrape_cardmarket_precon_prices.py",
            "scrape_cardmarket_offers.py",
            "scrape_cardmarket_wants.py",
            "scrape_cardmarket_user_offers.py"):
        module = _script(name)
        parser = getattr(module, "build_parser", None) or module._build_parser
        args = parser().parse_args([])
        assert args.chrome_user_data_dir == DEFAULT_CHROME_PROFILE
        assert args.delay == 2.0


def test_price_scrape_stops_after_two_unresolved_challenges(tmp_path):
    scraper = CardmarketPreconPriceScraper(
        delay=0, use_browser=True, challenge_wait=0.01)
    urls = [PRODUCT, OTHER,
            "https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks/Third"]
    pages = {
        scraper.offers_url(url):
            (Path(__file__).resolve().parent / "fixtures" / "precon_prices"
             / "challenge.html").read_text(encoding="utf-8")
        for url in urls
    }
    page = FakeLoginPage(pages)
    scraper._browser_page = page
    output = tmp_path / "prices.json"

    data = scrape_prices(scraper, [PriceTarget(url) for url in urls], output)

    statuses = [data["products"].get(url, {}).get("status") for url in urls]
    assert statuses[:2] == ["challenge", "challenge"]
    assert urls[2] not in data["products"]
    assert page.gotos.count(scraper.offers_url(urls[2])) == 0
