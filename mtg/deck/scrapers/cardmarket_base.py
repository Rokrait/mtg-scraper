"""Shared Cardmarket fetching for the Cardmarket scrapers.

Cardmarket is protected by Cloudflare, so plain ``requests`` calls are often
rejected with HTTP 403 and a "verify you are human" challenge.  This module
centralises the two fetching strategies used by the Cardmarket scrapers:

* a plain :class:`requests.Session` (fast, but blocked on protected pages), and
* a headed Google Chrome session driven through Playwright, which leaves the
  window open long enough for a human to solve the Cloudflare challenge.

The browser can either be launched by the scraper (``launch_chrome``), attached
to an already-running debug Chrome (``chrome_cdp_url``), or launched as a
persistent Playwright context (``browser_profile``).  See
``CARDMARKET_PRECON_SCRAPER.md`` for the command-line flags that expose these
options.
"""

from __future__ import annotations

import logging
import os
import random
import re
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

_log = logging.getLogger(__name__)

DEFAULT_DELAY = 2.0
DEFAULT_JITTER = 0.5
DEFAULT_BROWSER_WAIT = 5.0
DEFAULT_CHALLENGE_WAIT = 180.0
DEFAULT_CHROME_PROFILE = "var/cardmarket-chrome-profile"
LOGIN_START_URL = "https://www.cardmarket.com/en/"
# The login form fields/box.  Detection uses the same selectors as the wants
# scraper always did, plus the "Please login and retry" text below.
LOGIN_FORM_SELECTOR = "form[action*='User_Login'], form[action*='Login'], #loginForm"
USERNAME_SELECTOR = "input[name='username'], input[name='loginUsername']"
PASSWORD_SELECTOR = "input[name='userPassword'], input[type='password']"
LOGIN_TRIGGER_SELECTOR = (
    "a[href*='User_Login'], a[href*='Login'], a[href*='login'], "
    "button[data-bs-target*='login'], button[data-target*='login'], "
    "a[data-bs-toggle='modal'][href*='login'], #loginButton"
)
ACCOUNT_SELECTOR = (
    "a[href*='Logout'], a[href*='/Account'], a[href*='/Magic/Users/'], #loggedInUser"
)
_LOGGED_OUT_TEXT = (
    "please login and retry",
    "please log in and retry",
    "login and retry",
    "log in and retry",
    "please login",
    "please log in",
    "login to continue",
    "log in to continue",
    "sign in to continue",
    "bitte einloggen",
    "bitte loggen sie sich ein",
    "bitte melden sie sich an",
    "bitte logge dich ein",
    "veuillez vous connecter",
    "veuillez vous identifier",
    "effettua il login",
    "accedi per continuare",
    "inicia sesion",
    "inicia sesión",
)
PRICE_RE = re.compile(r"(?P<amount>[\d.]+(?:,[\d]{1,2})?)\s*€")
_CHALLENGE_TERMS = (
    "access denied", "checking your browser", "captcha", "unusual traffic",
    "verify you are human", "just a moment",
)

# Chrome caches and lock files that must not be copied into the scraper profile.
_PROFILE_EXCLUDE = {
    "Cache", "Code Cache", "GPUCache", "GrShaderCache", "ShaderCache",
    "GraphiteDawnCache", "DawnGraphiteCache", "DawnWebGPUCache", "DawnCache",
    "Crashpad", "component_crx_cache", "Media Cache", "AutofillRegex",
}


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


def find_chrome_user_data() -> Path | None:
    """Return your normal Chrome user-data directory for the current platform."""
    home = Path.home()
    candidates = [
        home / "Library/Application Support/Google/Chrome",       # macOS
        home / ".config/google-chrome",                            # Linux
        home / ".config/chromium",                                 # Linux (Chromium)
        home / "AppData/Local/Google/Chrome/User Data",            # Windows
    ]
    return next((path for path in candidates if path.is_dir()), None)


def find_chrome_profiles(source: str | Path | None = None) -> list[str]:
    """The named Chrome profiles inside a user-data directory (``Default``, ...)."""
    root = Path(source).expanduser() if source else find_chrome_user_data()
    if root is None or not root.is_dir():
        return []
    return sorted(
        entry.name for entry in root.iterdir()
        if entry.is_dir()
        and not entry.name.startswith('.')
        and (entry / "Preferences").is_file())


def find_chrome_profile(
        source: str | Path | None = None,
        profile: str = "Default") -> Path:
    """The selected profile directory inside a Chrome user-data directory."""
    root = Path(source).expanduser() if source else find_chrome_user_data()
    if root is None or not root.is_dir():
        raise RuntimeError(
            "Could not find your Chrome user-data directory. Pass it with "
            "--chrome-source-profile (the directory that contains the Default profile).")
    profile_dir = root / profile
    if profile_dir.is_dir():
        return profile_dir
    available = find_chrome_profiles(root)
    names = ", ".join(available) if available else "(none found)"
    raise RuntimeError(
        f"Chrome profile {profile!r} does not exist in {root}. Available profiles: {names}. "
        "Pass another name with --chrome-profile-name (for example Profile 1).")


def chrome_profile_in_use(profile_dir: str | Path | None = None) -> bool:
    """True if a live Chrome process holds the given profile directory."""
    profile_dir = Path(profile_dir or DEFAULT_CHROME_PROFILE).expanduser()
    lock = profile_dir / "SingletonLock"
    if not os.path.lexists(lock):
        return False
    if os.path.islink(lock):
        pid = os.readlink(lock).rsplit("-", 1)[-1]
        if pid.isdigit():
            try:
                os.kill(int(pid), 0)
                return True  # the locking process is alive
            except (ProcessLookupError, PermissionError):
                return False  # stale lock from a dead process
    return True


def _profile_ignore(directory: str, names: list[str]) -> list[str]:
    return [
        name for name in names
        if name in _PROFILE_EXCLUDE or name.startswith("Singleton") or name.endswith(".log")
    ]


def copy_chrome_profile(
        source: str | Path | None = None,
        dest: str | Path | None = None,
        profile: str = "Default") -> Path:
    """Copy one profile from your normal Chrome into the scraper's user-data dir.

    Chrome 136+ refuses ``--remote-debugging-port`` for the default user-data
    directory, so automation runs on a separate directory that holds a copy of
    the selected profile (``Default`` by default, or e.g. ``Profile 1``).  It is
    copied as that directory's ``Default`` profile, so cookies, history and the
    saved Cardmarket login come along.  Quit Chrome completely before copying.
    """
    root = Path(source).expanduser() if source else find_chrome_user_data()
    dest = Path(dest or DEFAULT_CHROME_PROFILE).expanduser()
    if root is None or not root.is_dir():
        raise RuntimeError(
            "Could not find your Chrome user-data directory. Pass it with "
            "--chrome-source-profile (the directory that contains the Default profile).")
    if chrome_profile_in_use(root):
        raise RuntimeError(
            f"Chrome is currently using {root} — quit Chrome completely (Cmd+Q), "
            "or copy from another Chrome user-data directory with --chrome-source-profile.")
    source_profile = find_chrome_profile(root, profile)
    if dest.exists():
        raise RuntimeError(
            f"{dest} already exists — run --reset-chrome-profile first, then retry.")
    dest.mkdir(parents=True)
    target_profile = dest / "Default"
    _log.info(
        "Copying Chrome profile %s (%s) -> %s (this can take a minute)",
        source_profile, profile, target_profile)
    shutil.copytree(source_profile, target_profile, ignore=_profile_ignore, symlinks=True)
    local_state = root / "Local State"
    if local_state.is_file():
        shutil.copy2(local_state, dest / "Local State")
    _log.info("Profile copied to %s; use --launch-chrome to run on it", dest)
    return dest


def reset_chrome_profile(profile_dir: str | Path | None = None) -> bool:
    """Delete the scraper's persistent Chrome profile. Returns True if anything was removed."""
    profile_dir = Path(profile_dir or DEFAULT_CHROME_PROFILE).expanduser()
    if chrome_profile_in_use(profile_dir):
        raise RuntimeError(
            f"Chrome is currently using {profile_dir} — close it first.")
    if not profile_dir.exists():
        _log.info("No profile at %s — nothing to reset", profile_dir)
        return False
    shutil.rmtree(profile_dir)
    _log.info("Deleted browser profile %s", profile_dir)
    return True



def clean_text(value: str | None) -> str:
    """Collapse arbitrary whitespace in scraped text."""
    return " ".join((value or "").split())


def parse_price(value: str | None) -> float | None:
    """Parse a Cardmarket price such as ``13,00 €`` into ``13.0``."""
    if not value:
        return None
    match = PRICE_RE.search(value)
    if not match:
        return None
    amount = match.group("amount").replace(".", "").replace(",", ".")
    return float(amount)


class CardmarketLoginError(RuntimeError):
    """Cardmarket asked for a login that did not complete within the wait."""


class CardmarketChallengeError(RuntimeError):
    """Cardmarket's bot-protection page was not cleared within the wait."""


def _normalized_text(soup: BeautifulSoup) -> str:
    return " ".join(soup.get_text(" ", strip=True).casefold().split())


def looks_logged_out(soup: BeautifulSoup) -> bool:
    """Whether a page shows Cardmarket's login form or "Please login and retry".

    The text check covers the message in several site languages; the form/field
    selectors cover the ordinary logged-out header and the wants overview.
    """
    if soup.select_one(LOGIN_FORM_SELECTOR) is not None:
        return True
    if soup.select_one(USERNAME_SELECTOR) is not None:
        return True
    text = _normalized_text(soup)
    return any(term in text for term in _LOGGED_OUT_TEXT)


def has_account_marker(soup: BeautifulSoup) -> bool:
    """Whether the header shows the signed-in account (logout/account link)."""
    return soup.select_one(ACCOUNT_SELECTOR) is not None


def has_login_prompt(soup: BeautifulSoup) -> bool:
    """Whether the page still offers a login (form, message or header link)."""
    return looks_logged_out(soup) or soup.select_one(LOGIN_TRIGGER_SELECTOR) is not None


class CardmarketFetcher:
    """Fetch Cardmarket pages over HTTP or a challenge-capable Chrome session."""

    def __init__(
            self,
            base_url: str = "",
            *,
            delay: float = DEFAULT_DELAY,
            jitter: float = DEFAULT_JITTER,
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
        if delay < 0:
            raise ValueError("delay cannot be negative")
        if jitter < 0:
            raise ValueError("jitter cannot be negative")
        if browser_wait < 0:
            raise ValueError("browser_wait cannot be negative")
        if challenge_wait < 0:
            raise ValueError("challenge_wait cannot be negative")
        self.base_url = base_url
        self.delay = delay
        self.jitter = jitter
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
        self.last_url: str | None = None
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

    def _pace(self) -> None:
        """Wait out the configured delay plus a small random jitter.

        Used before every page and between 'Show more results' clicks, so a
        scraped session does not look like a burst.  A zero delay (tests) skips
        the jitter too.
        """
        if self._last_request_at is not None:
            elapsed = time.monotonic() - self._last_request_at
            if elapsed < self.delay:
                time.sleep(self.delay - elapsed)
            if self.delay > 0 and self.jitter > 0:
                time.sleep(random.uniform(0, self.jitter))

    def _fetch_once(self, url: str) -> BeautifulSoup:
        """Fetch one page without the login retry (one HTTP/browser request)."""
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
        self.last_url = response.url
        return BeautifulSoup(response.content, "lxml")

    def fetch(self, url: str, *, html: str | None = None) -> BeautifulSoup:
        """Fetch one Cardmarket page, logging in if the page asks for it.

        ``"Please login and retry"`` (and the ordinary logged-out form) triggers
        the shared login flow once; the original URL is then read again.
        """
        if html is not None:
            return BeautifulSoup(html, "lxml")
        self._pace()
        soup = self._fetch_once(url)
        if looks_logged_out(soup):
            soup = self._login_and_retry(url)
        return soup

    def _login_and_retry(self, url: str) -> BeautifulSoup:
        """Log in through the start page and read ``url`` once more."""
        if not self.use_browser or self._browser_page is None:
            raise CardmarketLoginError(
                "Cardmarket asked for a login. Run with --launch-chrome on a profile "
                "that is logged in (see --copy-chrome-profile), then retry.")
        _log.warning(
            "Cardmarket asked for a login; opening the start page and using the "
            "saved browser login")
        self._pace()
        self._login_and_wait()
        self._pace()
        soup = self._fetch_once(url)
        if looks_logged_out(soup):
            raise CardmarketLoginError(
                "Cardmarket still asks for a login after the login attempt. Log in in the "
                "open browser, or copy a logged-in profile with --copy-chrome-profile.")
        return soup

    def _login_form_visible(self) -> bool:
        """Whether the login form is in the DOM and actually visible."""
        if self._browser_page is None:
            return False
        form = self._browser_page.query_selector(LOGIN_FORM_SELECTOR)
        if form is None:
            return False
        is_visible = getattr(form, "is_visible", None)
        return bool(is_visible()) if callable(is_visible) else True

    def _open_login_form(self) -> bool:
        """Make the header login form visible; ``False`` when no trigger is found."""
        if self._browser_page is None:
            return False
        page = self._browser_page
        if self._login_form_visible():
            return True
        trigger = page.query_selector(LOGIN_TRIGGER_SELECTOR)
        if trigger is None:
            return False
        _log.info("Opening the Cardmarket login form")
        try:
            trigger.click()
        except Exception:  # noqa: BLE001 - a modal may open by a direct DOM click
            page.evaluate("(element) => element.click()", trigger)
        try:
            page.wait_for_selector(LOGIN_FORM_SELECTOR, timeout=5_000)
        except Exception:  # noqa: BLE001 - read the page below and decide
            pass
        return self._login_form_visible()

    def _auto_login(self) -> bool:
        """Submit the login form using the credentials Chrome already saved.

        Chrome's password manager pre-fills the saved username/password into the
        form, so the scraper only submits it.  The values are never read into
        Python, logged or stored.  Returns ``False`` when the fields are empty
        (no saved credentials), so the caller waits for a manual login.
        """
        if not self.use_browser or self._browser_page is None:
            return False
        page = self._browser_page
        username = page.query_selector(USERNAME_SELECTOR)
        password = page.query_selector(PASSWORD_SELECTOR)
        if username is None or password is None:
            return False
        if not username.input_value() or not password.input_value():
            return False
        _log.info("Submitting the Cardmarket login form with the saved credentials")
        try:
            password.click()
            page.keyboard.press("Enter")
        except Exception:  # noqa: BLE001 - fall back to a direct submit
            form = page.query_selector(LOGIN_FORM_SELECTOR)
            if form is not None:
                page.evaluate("(form) => form.submit()", form)
        return True

    def _login_and_wait(self) -> BeautifulSoup:
        """Open the start page, log in, and wait until the login marker clears."""
        if self._browser_page is None or not self.use_browser:
            raise CardmarketLoginError(
                "Cardmarket needs a logged-in browser. Run with --launch-chrome on a "
                "profile that is logged in (see --copy-chrome-profile), then retry.")
        page = self._browser_page
        page.goto(LOGIN_START_URL, wait_until="domcontentloaded", timeout=60_000)
        try:
            page.wait_for_selector("main", timeout=15_000)
        except Exception:  # noqa: BLE001 - a challenge/login shell may lack main
            _log.debug("Cardmarket start page has no main element yet")
        if self.browser_wait:
            page.wait_for_timeout(int(self.browser_wait * 1000))
        soup = BeautifulSoup(self._browser_content(), "lxml")
        if has_account_marker(soup) and not looks_logged_out(soup):
            _log.info("Cardmarket start page already shows a logged-in session")
            self._last_request_at = time.monotonic()
            return soup
        if not has_login_prompt(soup):
            _log.info("Cardmarket start page has no login prompt; assuming a session")
            self._last_request_at = time.monotonic()
            return soup

        if not self._open_login_form():
            _log.warning(
                "Could not find the Cardmarket login form; log in manually in the open "
                "browser window")
        submitted = self._auto_login()
        if submitted:
            _log.info("Waiting for the Cardmarket login to complete")
        else:
            wait = "indefinitely" if self.challenge_wait == 0 \
                else f"up to {self.challenge_wait:.0f}s"
            _log.warning(
                "No saved credentials were pre-filled in the Cardmarket login form. "
                "Log in in the open browser; waiting %s.", wait)

        deadline = None if self.challenge_wait == 0 \
            else time.monotonic() + self.challenge_wait
        while deadline is None or time.monotonic() < deadline:
            page.wait_for_timeout(1_000)
            soup = BeautifulSoup(self._browser_content(), "lxml")
            if not looks_logged_out(soup) and (
                    has_account_marker(soup) or not has_login_prompt(soup)):
                _log.info("Logged in to Cardmarket")
                self._last_request_at = time.monotonic()
                return soup
        raise CardmarketLoginError(
            "Timed out waiting for the Cardmarket login. Log in in the open browser, or "
            "copy a logged-in Chrome profile with --copy-chrome-profile.")

    def _browser_content(self) -> str:
        """Read browser HTML while tolerating a navigation after verification.

        Cloudflare often starts a new navigation immediately after the human
        verification succeeds. Playwright temporarily rejects ``content()``
        during that transition, so retry briefly instead of aborting the whole
        scrape.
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
                # Always open a fresh tab so scraping never hijacks the tab the
                # user is currently looking at in their own Chrome.
                _log.info("Opening a new tab in the attached Chrome instance")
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
        if any(term in title or term in body for term in _CHALLENGE_TERMS):
            if self.browser_headless:
                raise CardmarketChallengeError(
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
                if not any(term in title or term in body for term in _CHALLENGE_TERMS):
                    _log.info("Cardmarket challenge cleared; scraping the rendered page")
                    challenge_cleared = True
                    break
            if not challenge_cleared and deadline is not None:
                raise CardmarketChallengeError(
                    "Cardmarket challenge was not cleared within the configured wait. "
                    "Try a normal browser profile with --browser-profile or increase "
                    "--challenge-wait, or use --challenge-wait 0 to wait indefinitely")
        self._last_request_at = time.monotonic()
        self.last_url = self._browser_page.url
        return BeautifulSoup(html, "lxml")


__all__ = [
    "CardmarketChallengeError",
    "CardmarketFetcher",
    "CardmarketLoginError",
    "DEFAULT_BROWSER_WAIT",
    "DEFAULT_CHALLENGE_WAIT",
    "DEFAULT_CHROME_PROFILE",
    "DEFAULT_DELAY",
    "DEFAULT_JITTER",
    "LOGIN_FORM_SELECTOR",
    "LOGIN_START_URL",
    "LOGIN_TRIGGER_SELECTOR",
    "PASSWORD_SELECTOR",
    "PRICE_RE",
    "USERNAME_SELECTOR",
    "chrome_profile_in_use",
    "clean_text",
    "copy_chrome_profile",
    "find_chrome_profile",
    "find_chrome_profiles",
    "find_chrome_user_data",
    "find_installed_chrome",
    "has_account_marker",
    "has_login_prompt",
    "looks_logged_out",
    "parse_price",
    "reset_chrome_profile",
]
