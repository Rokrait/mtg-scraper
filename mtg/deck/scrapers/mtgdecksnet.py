"""

    mtg.deck.scrapers.mtgdecksnet
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
    Scrape MTGDecks.net decklists.

    @author: mazz3rr

"""
import atexit
import contextlib
import logging
import os
import re
import shutil
import signal
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import override

import dateutil.parser
from bs4 import BeautifulSoup, Tag
from selenium.common import TimeoutException
from selenium.webdriver.chrome.options import Options

from mtg import VAR_DIR, Json
from mtg.deck import COMMANDER_FORMATS, Deck
from mtg.deck.arena import normalize_decklist
from mtg.deck.scrapers import DeckScraper, DeckUrlsContainerScraper, HybridContainerScraper, \
    TagBasedDeckParser
from mtg.utils import ParsingError
from mtg.utils.scrape import ScrapingError, Throttling, find_previous_sibling_tag
from mtg.utils.scrape import strip_url_query
from mtg.utils.scrape.dynamic import SELENIUM_TIMEOUT

_log = logging.getLogger(__name__)
URL_PREFIX = "https://mtgdecks.net"

# persistent Chrome profile (login cookies + Cloudflare clearance) shared by all
# MTGDecks scrapers; Cloudflare challenge-loops headless browsers, so the scraper
# runs a visible Chrome window by default (set HEADLESS to True to hide it)
CHROME_PROFILE_DIR = VAR_DIR / "mtgdecks_profile"
HEADLESS = False
LOGIN_URL = f"{URL_PREFIX}/users/users/login"
CHROME_USER_DATA = Path.home() / "Library/Application Support/Google/Chrome"
WARMUP_URLS = (
    "https://www.google.com",
    "https://en.wikipedia.org",
    "https://www.youtube.com",
    "https://www.reddit.com",
    "https://github.com",
    "https://www.tagesspiegel.de",
    "https://www.welt.de",
    "https://www.deutschlandfunk.de",
    "https://www.n-tv.de",
)
WARMUP_DWELL = 6  # seconds spent on each warm-up site


def chrome_options(headless: bool | None = None) -> Options:
    """Chrome options bound to the persistent MTGDecks profile."""
    headless = HEADLESS if headless is None else headless
    CHROME_PROFILE_DIR.parent.mkdir(parents=True, exist_ok=True)
    options = Options()
    options.add_argument(f"--user-data-dir={CHROME_PROFILE_DIR}")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--disable-gpu")
    options.add_argument("--window-size=1440,900")
    options.add_argument("--no-first-run")
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    options.add_experimental_option("useAutomationExtension", False)
    if headless:
        options.add_argument("--headless=new")
    return options


def chrome_profile_in_use(profile_dir: Path | None = None) -> bool:
    """Chrome locks a profile with a SingletonLock symlink (may dangle)."""
    profile_dir = profile_dir or CHROME_PROFILE_DIR
    lock = Path(profile_dir) / "SingletonLock"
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


def reset_profile(profile_dir: Path | None = None) -> None:
    """Delete the stored browser profile so a fresh browser identity is used next time."""
    profile_dir = profile_dir or CHROME_PROFILE_DIR
    if chrome_profile_in_use(profile_dir):
        sys.exit(f"error: Chrome is currently using profile {profile_dir} — close Chrome first")
    if not Path(profile_dir).exists():
        print(f"no profile found at {profile_dir}/ — nothing to reset")
        return
    shutil.rmtree(profile_dir)
    print(f"profile deleted: {profile_dir}/ — the next run starts with a fresh browser identity")


_PROFILE_EXCLUDE = {
    "Cache", "Code Cache", "GPUCache", "GrShaderCache", "ShaderCache",
    "GraphiteDawnCache", "DawnGraphiteCache", "DawnWebGPUCache", "DawnCache",
    "Crashpad", "component_crx_cache", "Media Cache", "AutofillRegex",
}


def _profile_ignore(directory: str, names: list[str]) -> list[str]:
    return [
        n for n in names
        if n in _PROFILE_EXCLUDE or n.startswith("Singleton") or n.endswith(".log")]


def copy_chrome_profile(source: Path | None = None, dest: Path | None = None) -> None:
    """Copy a Chrome user-data dir (minus caches) so automation can reuse its login state.

    Log in to mtgdecks.net in your normal Chrome first (it passes Cloudflare there),
    then copy the profile — the scraper will run with your real cookies and history.
    """
    source = source or CHROME_USER_DATA
    dest = dest or CHROME_PROFILE_DIR
    if not source.exists():
        sys.exit(f"error: profile not found: {source}")
    if chrome_profile_in_use(source):
        sys.exit(f"error: close Chrome first (profile {source} is locked)")
    if dest.exists():
        sys.exit(f"error: {dest} already exists — run --reset-profile first, then retry")
    print(f"copying {source} -> {dest} (this can take a minute)...")
    shutil.copytree(source, dest, ignore=_profile_ignore, symlinks=True)
    print(f"done. login state copied to {dest}/")


# JS run in every page to hide the automation fingerprint (like the eBay scraper)
STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
Object.defineProperty(navigator, 'connection', {get: () => ({effectiveType: '4g', rtt: 50, downlink: 10, saveData: false})});
"""


def _warmup(page) -> None:
    """Visit benign sites so the profile gains browsing history and cookies."""
    print("Warming up the browser on regular sites (makes the profile look human)...")
    for url in WARMUP_URLS:
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(WARMUP_DWELL * 1000)
        except Exception:
            continue
    print("Warm-up done — opening the MTGDecks login page...")


def _page_logged_in(page) -> bool:
    """True if the page shows MTGDecks.net logged-in UI."""
    url = (page.url or "").lower()
    if "/login" in url or "blocked" in page.title().lower():
        return False
    logged_in = page.evaluate(
        """() => [...document.querySelectorAll('a')].some(a => {
               const href = (a.getAttribute('href') || '').toLowerCase();
               const text = (a.innerText || '').toLowerCase();
               return href.includes('logout') || text.includes('log out');
           })"""
    )
    return bool(logged_in)


def _page_challenged(page) -> bool:
    """True if the page shows a Cloudflare-like bot challenge."""
    try:
        title = page.title().lower()
    except Exception:
        return False
    if "just a moment" in title or "attention required" in title:
        return True
    try:
        return page.locator("iframe[src*='challenges.cloudflare.com']").count() > 0
    except Exception:
        return False


def _page_blocked(page) -> bool:
    """True if the page shows the Cloudflare "you have been blocked" page."""
    if "blocked" in page.title().lower():
        return True
    try:
        body = page.evaluate(
            "() => document.body ? document.body.innerText.toLowerCase() : ''")
    except Exception:
        return False
    return "you have been blocked" in body or "unable to access" in body


def _wait_for_challenge(page) -> None:
    """Wait (up to ~60s) for a Cloudflare challenge on ``page`` to pass."""
    _log.info("Challenge page detected. Waiting for it to pass...")
    for _ in range(12):
        page.wait_for_timeout(5000)
        if not _page_challenged(page):
            break
    else:
        raise TimeoutException("Challenge page did not pass")


# one persistent real-Chrome context per process (like the eBay scraper)
_pw = None
_ctx = None
_page = None


def _minimize_window(ctx) -> None:
    """Best-effort: minimize the Chrome window so scraping doesn't steal focus."""
    with contextlib.suppress(Exception):
        cdp = ctx.browser.new_browser_cdp_session()
        targets = cdp.send("Target.getTargets")["targetInfos"]
        page_target = next(t["targetId"] for t in targets if t.get("type") == "page")
        win = cdp.send("Browser.getWindowForTarget", {"targetId": page_target})
        cdp.send("Browser.setWindowBounds", {
            "windowId": win["windowId"],
            "bounds": {"windowState": "minimized"},
        })


def _get_browser_context():
    """Launch (once) and return the persistent real-Chrome context on the profile."""
    global _pw, _ctx
    if _ctx is None:
        if chrome_profile_in_use(CHROME_PROFILE_DIR):
            raise RuntimeError(
                f"Chrome is currently using profile {CHROME_PROFILE_DIR} — another scrape or "
                f"Chrome window is open. Close it first.")
        from playwright.sync_api import sync_playwright

        _pw = sync_playwright().start()
        _ctx = _pw.chromium.launch_persistent_context(
            str(CHROME_PROFILE_DIR),
            channel="chrome",
            headless=HEADLESS,
            args=["--disable-blink-features=AutomationControlled"],
            ignore_default_args=["--use-mock-keychain", "--password-store=basic"],
            viewport={"width": 1440, "height": 900},
        )
        _ctx.add_init_script(STEALTH_JS)
        atexit.register(_close_browser_context)
        if not HEADLESS:
            _minimize_window(_ctx)
    return _ctx


def _get_page():
    """Return the single reused page (one tab — new tabs would steal macOS focus)."""
    global _page
    ctx = _get_browser_context()
    if _page is None or _page.is_closed():
        _page = ctx.new_page()
    return _page


def _close_browser_context() -> None:
    global _pw, _ctx, _page
    if _ctx is not None:
        with contextlib.suppress(Exception, KeyboardInterrupt):
            _ctx.close()
    if _pw is not None:
        with contextlib.suppress(Exception, KeyboardInterrupt):
            _pw.stop()
    _pw = _ctx = _page = None


def _chrome_pid(profile_dir: Path | None = None) -> int | None:
    """Return the Chrome main-process PID from the profile's SingletonLock symlink."""
    lock = Path(profile_dir or CHROME_PROFILE_DIR) / "SingletonLock"
    try:
        if os.path.islink(lock):
            pid = os.readlink(lock).rsplit("-", 1)[-1]
            if pid.isdigit():
                return int(pid)
    except OSError:
        pass
    return None


def close_browser() -> None:
    """Close the persistent browser and Playwright connection, robustly.

    A Ctrl+C delivered mid-Playwright-call kills the sync dispatcher fiber, after
    which a graceful close() can hang forever — so the graceful close runs in a
    helper thread and, if it stalls, Chrome is killed via its profile lock PID.
    Idempotent and safe to call from anywhere (incl. interrupt handlers).
    """
    global _pw, _ctx, _page
    if _ctx is None and _pw is None:
        return
    thread = threading.Thread(target=_close_browser_context, daemon=True)
    thread.start()
    thread.join(timeout=10)
    if thread.is_alive():
        _log.warning("Graceful browser close stalled (interrupted driver) — killing Chrome")
        if pid := _chrome_pid():
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
    _pw = _ctx = _page = None


def _wait_for_deck_hydration(page, url: str, timeout: float = 15.0) -> None:
    """Wait until a decklist page's card list is fully drawn and stable.

    MTGDecks deck pages hydrate their card list via JS *after* ``DOMContentLoaded``.
    ``domcontentloaded`` + ``wait_for_selector(.., state='attached')`` can therefore
    snapshot a pre-hydration DOM in which the main deck is empty (``Maindeck (0)``)
    or only a stray sideboard table is present — which is how decks got scraped as
    "60 Mountain" or with an unrelated card list. Poll the live DOM until the deck
    block shows real cards, and confirm the render has settled across two samples.
    """
    deadline = time.monotonic() + timeout
    prev_key, stable = None, 0
    while time.monotonic() < deadline:
        try:
            info = page.evaluate(
                """() => {
                    const ta = document.getElementById('arena_deck');
                    const label = document.querySelector('.wholeDeck b.text-uppercase');
                    const cards = document.querySelectorAll('.wholeDeck tr.cardItem').length;
                    return { ta: ta ? ta.innerText || '' : '',
                             label: label ? label.innerText : '', cards: cards };
                }""")
        except Exception:
            return  # page navigated away/closed — let the caller handle it
        cards = info.get("cards") or 0
        key = (info["label"], cards, len(info["ta"]))
        if cards > 0 and key == prev_key:
            stable += 1
            if stable >= 2:
                return
        else:
            stable = 0
        prev_key = key
        time.sleep(0.3)
    _log.warning(f"Deck hydration did not stabilize in time: {url!r} — continuing with current DOM")


def fetch_playwright_soup(
        url: str, xpath: str, *halt_xpaths: str, wait_for_all: bool = False,
        timeout=SELENIUM_TIMEOUT, options=None, retry_on_challenge: bool = False,
        **kwargs) -> tuple[BeautifulSoup, None, None]:
    """Playwright-based drop-in replacement for ``fetch_dynamic_soup``.

    Uses real Chrome (channel="chrome") on the persistent MTGDecks profile, which
    passes Cloudflare where ChromeDriver's fingerprint does not. Decklist pages are
    additionally waited on for their JS hydration (see ``_wait_for_deck_hydration``).
    """
    from playwright.sync_api import TimeoutError as PWTimeoutError

    page = _get_page()
    last_error = None
    for attempt in range(2):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            if _page_blocked(page):
                raise TimeoutException("Cloudflare blocked the page")
            if retry_on_challenge and _page_challenged(page):
                _wait_for_challenge(page)
            page.wait_for_selector(f"xpath={xpath}", state="attached", timeout=timeout * 1000)
            if "-decklist-" in url:
                _wait_for_deck_hydration(page, url)
            return BeautifulSoup(page.content(), "lxml"), None, None
        except PWTimeoutError as e:
            # transient stall (e.g. display sleep throttles Chrome's renderer) — retry once
            last_error = e
            _log.warning(f"Page did not render in time: {url!r} — retrying...")
            continue
    raise TimeoutException(f"Element(s) specified by {xpath!r} not present") from last_error


def _is_target_closed(e: Exception) -> bool:
    """True if ``e`` is playwright's TargetClosedError (not exported publicly)."""
    return type(e).__name__ == "TargetClosedError" or "has been closed" in str(e)


def _goto(ctx, url: str, prefer_page=None):
    """Navigate a live page to ``url``, retrying if an extension closed the tab."""
    for _ in range(3):
        page = prefer_page if prefer_page is not None and not prefer_page.is_closed() else None
        prefer_page = None
        if page is None:
            page = next((pg for pg in ctx.pages if not pg.is_closed()), None)
        if page is None:
            page = ctx.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.bring_to_front()
            return page
        except Exception as e:
            if not _is_target_closed(e):
                raise
            continue
    return None


def _login_flow(profile_dir: Path) -> None:
    """Playwright login flow driving real Chrome (ChromeDriver is fingerprint-blocked)."""
    from playwright.sync_api import sync_playwright

    def launch(warmup: bool = True):
        ctx = p.chromium.launch_persistent_context(
            str(profile_dir),
            channel="chrome",
            headless=False,
            args=["--disable-blink-features=AutomationControlled"],
            ignore_default_args=["--use-mock-keychain", "--password-store=basic"],
            viewport={"width": 1440, "height": 900},
        )
        ctx.add_init_script(STEALTH_JS)
        page = ctx.new_page()
        if warmup:
            _warmup(page)
        if _goto(ctx, LOGIN_URL, prefer_page=page) is None:
            print("  could not open the login page automatically — open it manually in the "
                  "window.", file=sys.stderr)
        return ctx

    with sync_playwright() as p:
        ctx = launch()
        while True:
            answer = input("\n[login] logged in? Enter to verify / r to reset / q to abort: ")
            answer = answer.strip().lower()
            if answer == "q":
                print("aborted — any login you did is already saved in the profile")
                ctx.close()
                return
            if answer == "r":
                ctx.close()
                reset_profile(profile_dir)
                print("reopening Chrome with a fresh browser identity...")
                ctx = launch()
                continue
            try:
                ok_page, blocked = None, False
                for pg in ctx.pages:
                    if "mtgdecks.net" not in (pg.url or "").lower():
                        continue
                    if "blocked" in pg.title().lower() or _page_blocked(pg):
                        blocked = True
                        continue
                    if _page_logged_in(pg):
                        ok_page = pg
                        break
            except Exception as e:
                if not _is_target_closed(e):
                    raise
                print("  the browser window was closed — reopening Chrome...", file=sys.stderr)
                ctx = launch(warmup=False)
                continue
            if ok_page is None:
                if blocked:
                    print("  Cloudflare blocked this browser. Wait a few minutes for the block "
                          "to expire and press Enter, or press r to reset the profile.",
                          file=sys.stderr)
                else:
                    print("  not logged in yet — log in (or open mtgdecks.net in the window) "
                          "and press Enter again.", file=sys.stderr)
                continue
            # open the site on a logged-in tab to make sure the session survives navigation
            try:
                ok_page.goto(URL_PREFIX, wait_until="domcontentloaded", timeout=60000)
            except Exception as e:
                if _is_target_closed(e):
                    print("  the browser window was closed — reopening Chrome...",
                          file=sys.stderr)
                    ctx = launch(warmup=False)
                    continue
                print(f"  failed to open {URL_PREFIX}: {e}", file=sys.stderr)
                continue
            ok_page.wait_for_timeout(4000)
            if not _page_logged_in(ok_page):
                print("  mtgdecks.net still shows sign-in/challenge — finish logging in first.",
                      file=sys.stderr)
                continue
            break
        ctx.close()


def login(profile_dir: Path | None = None) -> None:
    """Open real Chrome with the persistent profile and let the user log in once."""
    profile_dir = profile_dir or CHROME_PROFILE_DIR
    if chrome_profile_in_use(profile_dir):
        sys.exit(f"error: Chrome is currently using profile {profile_dir} — close Chrome first")
    print(f"Opening real Chrome on {LOGIN_URL}. Log in with your MTGDecks account and solve "
          "any Cloudflare check.")
    print("If the page says 'you have been blocked': press r to reset the profile (fresh "
          "browser identity) or wait for the block to expire, then press Enter to retry.")
    try:
        _login_flow(profile_dir)
    except ImportError as e:
        sys.exit(f"error: playwright is not installed — run: pip install playwright ({e})")
    print(f"login state saved in {profile_dir}/ — every future run reuses it automatically")


def check_auth(profile_dir: Path | None = None) -> bool:
    """Check (visible real Chrome, same browser as scraping) whether the session is valid."""
    profile_dir = profile_dir or CHROME_PROFILE_DIR
    if not Path(profile_dir).exists():
        print(f"no login state found in {profile_dir}/ — run --login first")
        return False
    if chrome_profile_in_use(profile_dir):
        print(f"error: Chrome is currently using profile {profile_dir} — close Chrome first")
        return False
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                str(profile_dir),
                channel="chrome",
                headless=False,
                args=["--disable-blink-features=AutomationControlled"],
                ignore_default_args=["--use-mock-keychain", "--password-store=basic"],
                viewport={"width": 1440, "height": 900},
            )
            try:
                ctx.add_init_script(STEALTH_JS)
                page = ctx.new_page()
                page.goto(URL_PREFIX, wait_until="domcontentloaded", timeout=60000)
                if _page_blocked(page):
                    print("browser is blocked by Cloudflare — wait for the block to expire or "
                          "run --reset-profile for a fresh identity")
                    return False
                if _page_challenged(page):
                    print("Cloudflare challenge shown — waiting for it to pass (up to ~60s)...")
                    try:
                        _wait_for_challenge(page)
                    except TimeoutException:
                        print("session blocked by a Cloudflare challenge — run --login and "
                              "solve it")
                        return False
                if _page_logged_in(page):
                    print(f"session OK — {profile_dir}/ is logged in")
                else:
                    print(f"browser passes Cloudflare ({profile_dir}/) — the MTGDecks login "
                          f"expired; run --login for a logged-in session (optional for scraping)")
                return True
            finally:
                ctx.close()
    except ImportError as e:
        sys.exit(f"error: playwright is not installed — run: pip install playwright ({e})")


def _parse_float(text: str | None) -> float | None:
    if not text:
        return None
    text = text.strip().lstrip("$").replace(",", "")
    with contextlib.suppress(ValueError):
        return float(text)
    return None


def _parse_price_cell(text: str) -> tuple[float | None, float | None, str | None]:
    parts = text.split()
    paper = _parse_float(parts[0]) if parts and parts[0].startswith("$") else None
    mtgo = _parse_float(parts[1]) if len(parts) > 1 and "$" in parts[1] else None
    rarity = parts[2] if len(parts) > 2 and len(parts[2]) == 1 else None
    return paper, mtgo, rarity


def _parse_price_tables(soup) -> dict:
    """Parse decklist tables (type-categorized, with per-card prices) into sections."""
    sections = {}
    for table in soup.find_all("table"):
        header_tr = table.find("tr")
        if not header_tr:
            continue
        header_cells = [c.get_text(" ", strip=True) for c in header_tr.find_all(["td", "th"])]
        if not header_cells or "[" not in header_cells[0]:
            continue
        section = header_cells[0].split("[")[0].strip().lower()
        for tr in table.find_all("tr")[1:]:
            cells = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
            if len(cells) < 3:
                continue
            quantity, _, name = cells[0].partition(" ")
            if not quantity.isdigit():
                continue
            paper, mtgo, rarity = _parse_price_cell(cells[2])
            sections.setdefault(section, []).append({
                "name": name.strip(), "quantity": int(quantity),
                "price_paper": paper, "price_mtgo": mtgo, "rarity": rarity,
            })
    return sections


def _declared_main_count(soup) -> int:
    """Return the page-declared ``Maindeck (N)`` count (0 if not labelled)."""
    label = soup.select_one(".wholeDeck b.text-uppercase")
    if not label:
        return 0
    match = re.search(r"Maindeck\s*\((\d+)\)", label.get_text(" ", strip=True))
    return int(match.group(1)) if match else 0


def _parse_deck_header(soup) -> dict:
    """Parse deck metadata from the decklist page header.

    e.g. "Boros. Builder: Alfredo Obregón — 1st (3 - 1) 75% — Mont Weekly Modern
    @Mont CardShop [13 Players] — 27-Aug-2026"
    """
    tag = soup.select_one("div.deckHeader")
    if not tag:
        return {}
    text = tag.get_text(" ", strip=True)
    for noise in ("Suggest Archetype", "Visual View", "List View"):
        text = text.split(noise)[0]
    data = {}
    if ". Builder:" in text:
        name_part, rest = text.split(". Builder:", maxsplit=1)
        data["name"] = name_part.strip()
        author_part, _, rest = rest.partition("—")
        data["author"] = author_part.strip()
    if match := re.search(r"(?:MTG\s+)?(\d+\w{2}|Top\d+)\s*\(([\d\s\-]*)\)\s*(\d+)%", text):
        data["rank"], data["record"], data["win_pct"] = match.groups()
        data["record"] = re.sub(r"[\u00a0\u2009]", " ", data["record"])
        data["win_pct"] = int(data["win_pct"])
    if match := re.search(r"\bW/L\s*\(([\d\s\-]*)\)\s*(\d+)%", text):
        data["w_l"] = True  # win/loss record only — no ranked finish
        data["record"] = re.sub(r"[\u00a0\u2009]", " ", match.group(1))
        data["win_pct"] = int(match.group(2))
    if players_match := re.search(r"\[(\d+) Players\]", text):
        data["event_players"] = int(players_match.group(1))
    if date_match := re.search(r"(\d{1,2}-[A-Za-z]{3}-\d{4})", text):
        with contextlib.suppress(ValueError):
            data["date"] = datetime.strptime(date_match.group(1), "%d-%b-%Y").date()
    if event_match := re.search(r"(\d+)% — (.+?) \[", text):
        data["event_name"] = event_match.group(2).strip()
    elif event_match := re.search(r"— ([^—]+?) \[(\d+) Players\]", text):
        data["event_name"] = event_match.group(1).strip()
    return data


# Tiered per-tournament deck cap: how many top decks to scrape, based on the
# tournament's total deck count. Sizes are grouped into generous ranges (the
# requested +-%), so the cap stays stable for similarly sized events:
#   16 or fewer decks -> all decks
#   17-32 decks        -> 16 decks
#   33-80 decks        -> 32 decks
#   81-180 decks       -> 64 decks
#   181-380 decks      -> 128 decks
#   381-800 decks      -> 256 decks
#   801-1500 decks     -> 512 decks
#   more than 1500     -> 1024 decks (cap for 2048+ deck events)
DECK_CAP_TIERS = (
    (32, 16),
    (80, 32),
    (180, 64),
    (380, 128),
    (800, 256),
    (1500, 512),
)
DECK_CAP_FLOOR = 16
DECK_CAP_CEILING = 1024


def scrape_cap_for_size(total_decks: int) -> int:
    """Return how many of a tournament's ``total_decks`` decks should be scraped."""
    if total_decks <= DECK_CAP_FLOOR:
        return max(total_decks, 0)
    for max_total, cap in DECK_CAP_TIERS:
        if total_decks <= max_total:
            return cap
    return DECK_CAP_CEILING


def _parse_standings(soup) -> dict:
    """Parse the tournament standings table into a mapping of deck URL -> row metadata."""
    rows = {}
    for tr in soup.select("table tr"):
        a_tag = tr.find("a", href=lambda h: h and "-decklist-" in h)
        if not a_tag:
            continue
        rank_cell = tr.find("td")
        rank_text = rank_cell.get_text(" ", strip=True) if rank_cell else ""
        match = re.search(r"([\w\d]+).*?\(([\d\s\-]*)\)\s*(\d+)%", rank_text)
        rank, record, win_pct = (
            match.groups() if match
            else (rank_text.split()[0] if rank_text else None, None, None))
        w_l = rank == "W"  # truncated "W/L" — win/loss record only, no ranked finish
        if w_l:
            rank = None
        if record:
            record = re.sub(r"[\u00a0\u2009]", " ", record)
        player_tag = tr.find("span", class_="text-capitalize")
        player = player_tag.text.strip().removeprefix("by ").strip() if player_tag else None
        archetype_tag = tr.select_one("td.hidden-xs span.small")
        archetype = archetype_tag.text.strip() if archetype_tag and "%" not in archetype_tag.text \
            else None
        spiciness = None
        for span in tr.find_all("span"):
            text = span.text.strip()
            if text.endswith("%") and span.get("style", "").find("10px") != -1:
                with contextlib.suppress(ValueError):
                    spiciness = int(text.removesuffix("%"))
                break
        paper_tag, mtgo_tag = tr.select_one("span.paper.option"), tr.select_one("span.mtgo.option")
        rows[URL_PREFIX + a_tag["href"]] = {
            "name": a_tag.text.strip(),
            "rank": rank,
            "w_l": w_l,
            "record": record,
            "win_pct": int(win_pct) if win_pct else None,
            "author": player,
            "archetype": archetype,
            "spiciness": spiciness,
            "price_paper": _parse_float(paper_tag.text if paper_tag else None),
            "price_mtgo": _parse_float(mtgo_tag.text if mtgo_tag else None),
        }
    return rows


def _find_source_link(soup) -> str | None:
    """Return the original tournament source link (melee.gg etc.) if present."""
    for a_tag in soup.find_all("a", href=True):
        href = a_tag["href"].lower()
        if any(d in href for d in ("melee.gg", "topdeck.gg", "f2ftour", "unityleague",
                                    "sidequest", "edhtop16")):
            return a_tag["href"]
    return None


class MtgDecksNetDeckTagParser(TagBasedDeckParser):
    """Parser of MTGDecks.net decklist HTML tag.
    """
    def _find_title_tag(self) -> Tag | None:
        tries, tag = 3, self._deck_tag
        while tries:
            previous = find_previous_sibling_tag(tag)
            if not previous:
                return None
            if previous.name.startswith("h"):
                return previous
            tries -= 1
            tag = previous
        return None

    @override
    def _parse_metadata(self) -> None:
        info_tag = self._deck_tag.find("div", class_=lambda c: c and "deckHeader" in c)
        info = info_tag.text.strip()
        name_author_part, *event_parts, date_part = info.split("—")
        name, author = name_author_part.split("Builder:")
        self._metadata["name"] = name.strip().removesuffix(".")
        self._metadata["author"] = author.strip()
        self._metadata["event"] = "—".join(event_parts).strip().replace("\n", " ")
        if date_part and "\n" in date_part:
            date_part, *_ = date_part.split("\n")
            self._metadata["date"] = dateutil.parser.parse(date_part.strip()).date()
        # format
        if title_tag := self._find_title_tag():
            if fmt := self.derive_format_from_text(title_tag.text):
                self._update_fmt(fmt)
        if not self.fmt:
            if fmt := self.derive_format_from_text(
                    self._metadata["name"] + self._metadata["event"]):
                self._update_fmt(fmt)

    @override
    def _parse_deck(self) -> None:
        decklist_tag = self._deck_tag.find("textarea", id="arena_deck")
        if not decklist_tag:
            raise ParsingError("Decklist tag not found")
        self._decklist = normalize_decklist(decklist_tag.text.strip(), self.fmt)


# TODO: scrape the meta
@DeckScraper.registered
class MtgDecksNetDeckScraper(DeckScraper):
    """Scraper of MTGDecks.net decklist page.
    """
    SELENIUM_PARAMS = {  # override
        "xpath": "//textarea[@id='arena_deck']"
    }
    SELENIUM_OPTIONS = chrome_options  # override
    FETCHER = staticmethod(fetch_playwright_soup)  # override
    THROTTLING = Throttling(5.0, 0.15)  # override: ~5s between deck fetches
    RETRY_ON_CHALLENGE = True  # override
    _FORMATS = {
        "brawl": "standardbrawl",
        "historic-brawl": "brawl",
    }

    @staticmethod
    @override
    def is_valid_url(url: str) -> bool:
        return "mtgdecks.net/" in url.lower() and "-decklist-" in url.lower()

    @staticmethod
    @override
    def on_scrape_interrupt() -> None:
        # a Ctrl+C mid-Playwright-call leaves the dispatcher fiber dead — tear the
        # browser down so the retry attempt launches a fresh, working connection
        close_browser()

    @staticmethod
    @override
    def sanitize_url(url: str) -> str:
        url = strip_url_query(url)
        return url.removesuffix("/visual")

    def _get_sub_parser(self) -> MtgDecksNetDeckTagParser:
        if getattr(self, "_parse_via_tables", False):
            return None  # deck data already parsed from the priced tables
        deck_tag = self._soup.select_one("div.deck.shadow")
        if deck_tag is None:
            raise ScrapingError("Deck tag not found", scraper=type(self), url=self.url)
        return MtgDecksNetDeckTagParser(deck_tag, self._metadata)

    @override
    def _parse_metadata(self) -> None:
        with contextlib.suppress(AttributeError, ValueError):
            fmt_tag = self._soup.select_one("div.breadcrumbs")
            if fmt_tag and len(fmt_tag.find_all("a")) >= 2:
                fmt = fmt_tag.find_all("a")[1].text.strip().removeprefix("MTG ").lower()
                self._update_fmt(self._FORMATS.get(fmt, fmt))
        header = _parse_deck_header(self._soup)
        if header:
            if name := header.get("name"):
                self._metadata["name"] = name
            if author := header.get("author"):
                self._metadata["author"] = author
            for key in ("rank", "w_l", "record", "win_pct"):
                if header.get(key) is not None:
                    self._metadata[key] = header[key]
            event = dict(self._metadata.get("event") or {})
            if ev_name := header.get("event_name"):
                event["name"] = ev_name
            if players := header.get("event_players"):
                event["players"] = players
            if date := header.get("date"):
                event["date"] = date
            if event:
                self._metadata["event"] = event

    @override
    def _parse_deck(self) -> None:
        sections = _parse_price_tables(self._soup)
        if not sections:
            return  # fall back to the tag-based sub-parser (textarea decklist)
        self._parse_via_tables = True
        _build_deck_from_sections(self, sections)
        # Guard against a pre-hydration / sideboard-only render (e.g. the page
        # declared a real Maindeck but nothing landed there). Storing such a deck
        # corrupts the DB, so fail and let it be re-fetched instead.
        declared = _declared_main_count(self._soup)
        if declared and not self._maindeck and not self._commander:
            raise ParsingError(
                f"Deck render incomplete: declared Maindeck ({declared}) but parsed an empty deck")


def _build_deck_from_sections(parser, sections: dict) -> None:
    """Fill parser deck data (maindeck/sideboard/commander/companion + price map)."""
    maindeck, sideboard, commander, companion = [], [], None, None
    price_map = {}
    for section, cards in sections.items():
        if section in ("commander", "companion"):
            for data in cards:
                card = parser.find_card(data["name"])
                price_map[data["name"]] = data
                if section == "commander":
                    if commander:
                        sideboard.append(card)  # partner commander backup
                    else:
                        commander = card
                else:
                    companion = card
            continue
        target = sideboard if section == "sideboard" else maindeck
        for data in cards:
            card = parser.find_card(data["name"])
            price_map[data["name"]] = data
            target += parser.get_playset(card, data["quantity"])

    if parser.fmt in COMMANDER_FORMATS and not commander and len(sideboard) in (1, 2) and all(
            c.commander_suitable for c in sideboard):
        commander, sideboard = sideboard[0], []

    parser._maindeck = maindeck
    parser._sideboard = sideboard
    parser._commander = commander
    parser._companion = companion
    parser._metadata["price_map"] = price_map


@DeckUrlsContainerScraper.registered
class MtgDecksNetTournamentScraper(DeckUrlsContainerScraper):
    """Scraper of MTGDecks.net tournament page.
    """
    SELENIUM_PARAMS = {  # override
        "xpath": '//a[contains(@href, "-decklist-")]'
    }
    SELENIUM_OPTIONS = chrome_options  # override
    FETCHER = staticmethod(fetch_playwright_soup)  # override
    THROTTLING = Throttling(5.0, 0.15)  # override: ~5s between deck fetches
    RETRY_ON_CHALLENGE = True  # override
    CONTAINER_NAME = "MTGDecks.net tournament"  # override
    DECK_SCRAPERS = MtgDecksNetDeckScraper,  # override
    DECK_URL_PREFIX = URL_PREFIX  # override
    MAX_DECKS = None  # override: None = auto tiered cap by size; int = fixed max decks

    def __init__(self, url: str, metadata: Json | None = None) -> None:
        super().__init__(url, metadata)
        self._standings = {}
        self._deck_count = 0

    @staticmethod
    @override
    def is_valid_url(url: str) -> bool:
        return "mtgdecks.net/" in url.lower() and "-tournament-" in url.lower()

    @staticmethod
    @override
    def sanitize_url(url: str) -> str:
        return url.removesuffix("/").removesuffix("/winrates")

    @override
    def _parse_metadata(self) -> None:
        event = dict(self._metadata.get("event") or {})
        if source := _find_source_link(self._soup):
            event["source"] = source
        if event:
            self._metadata["event"] = event

    @override
    def _collect(self) -> list[str]:
        deck_tags = [
            tag for tag in self._soup.find_all("a", href=lambda h: h and "-decklist-" in h)]
        if not deck_tags:
            raise ScrapingError("Deck tags not found", scraper=type(self), url=self.url)
        self._standings = _parse_standings(self._soup)
        # standings order == rank order, so truncating keeps the top decks
        urls = [deck_tag.attrs["href"] for deck_tag in deck_tags]
        self._deck_count = len(urls)
        cap = min(self.MAX_DECKS, len(urls)) if self.MAX_DECKS is not None \
            else scrape_cap_for_size(len(urls))
        if cap < len(urls):
            _log.info(f"Tournament has {len(urls)} deck(s) — scraping the top {cap}")
        return urls[:cap]

    @override
    def _dispatch_deck_scraper(
            self, url: str, metadata: Json | None = None) -> DeckScraper | None:
        metadata = dict(metadata or {})
        for key, value in self._standings.get(url.removesuffix("/"), {}).items():
            if value is not None:
                metadata[key] = value
        return MtgDecksNetDeckScraper(url, metadata)


@HybridContainerScraper.registered
class MtgDecksNetArticleScraper(HybridContainerScraper):
    """Scraper of MTGDecks.net article page.
    """
    SELENIUM_PARAMS = {  # override
        "xpath": "//div[@class='framed']",
        "wait_for_all": True
    }
    SELENIUM_OPTIONS = chrome_options  # override
    FETCHER = staticmethod(fetch_playwright_soup)  # override
    THROTTLING = Throttling(5.0, 0.15)  # override: ~5s between deck fetches
    RETRY_ON_CHALLENGE = True  # override
    CONTAINER_NAME = "MTGDecks.net article"  # override
    TAG_BASED_DECK_PARSER = MtgDecksNetDeckTagParser  # override
    CONTAINER_SCRAPERS = MtgDecksNetTournamentScraper,  # override
    CONTAINER_URL_PREFIX = URL_PREFIX  # override

    def __init__(self, url: str, metadata: Json | None = None) -> None:
        super().__init__(url, metadata)
        self._article_tag: Tag | None = None

    @staticmethod
    @override
    def is_valid_url(url: str) -> bool:
        tokens = ("/guides/", "/meta/", "/spoilers/", "/theory/", "/news/", "/profiles/")
        tokens = {f"mtgdecks.net{t}" for t in tokens}
        return any(t in url.lower() for t in tokens)

    @staticmethod
    @override
    def sanitize_url(url: str) -> str:
        return strip_url_query(url)

    def _parse_article_metadata(self) -> None:
        if title_tag := self._article_tag.find("h1"):
            if fmt := self.derive_format_from_text(title_tag.text):
                self._update_fmt(fmt)
                return
        tags = [
            *self._article_tag.find_all("p"), *self._article_tag.find_all("h2"),
            *self._article_tag.find_all("h3"), *self._article_tag.find_all("h4")]
        text = "".join(tag.text for tag in tags)
        if fmt := self.derive_format_from_text(text):
            self._update_fmt(fmt)

    @override
    def _collect(self) -> tuple[list[str], list[Tag], list[Json], list[str]]:
        deck_tags = [
            t for t in self._soup.select("div.framed") if t.select_one("textarea#arena_deck")]
        self._article_tag = self._soup.select_one("div#articleBody")
        if not self._article_tag:
            err = ScrapingError("Article tag not found", scraper=type(self), url=self.url)
            _log.warning(f"Scraping failed with: {err!r}")
            return [], deck_tags, [], []
        self._parse_article_metadata()
        deck_urls, container_urls = self._find_links_in_tags(*self._article_tag.find_all("p"))
        return deck_urls, deck_tags, [], container_urls
