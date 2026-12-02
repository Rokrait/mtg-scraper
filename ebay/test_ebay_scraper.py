import argparse
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from contextlib import redirect_stdout, redirect_stderr

from ebay import ebay_scraper as ebay

ITEM_A, ITEM_B, ITEM_C = "336898444197", "880119576396", "137930049258"
URL = f"https://www.ebay.de/itm/{ITEM_A}"
WATCHLIST = "https://www.ebay.de/mye/myebay/watchlist?filter=listing_status:ACTIVE"


def record():
    return {
        "item_id": ITEM_A, "url": URL, "title": "Magic collection",
        "category": ["TCG"], "seller": {"username": "seller"},
        "image_urls": [], "images": [], "description_html": None,
        "auction_end": None, "listing_end": None,
    }


class WatchlistTests(unittest.IsolatedAsyncioTestCase):
    def make_page(self):
        page = AsyncMock()
        page.url = WATCHLIST
        page.goto.return_value = SimpleNamespace(status=200)
        ctx = AsyncMock()
        ctx.new_page.return_value = page
        return ctx, page

    async def test_html_fallback_preserves_order_and_excludes_recommendations(self):
        page = AsyncMock()
        page.evaluate.side_effect = RuntimeError("DOM evaluation unavailable")
        page.content.return_value = (
            f'<input item-id="{ITEM_B}"><input data-itemid=\'{ITEM_A}\'>'
            f'<input item-id={ITEM_B}><a href="/itm/{ITEM_C}">ad</a>'
        )
        self.assertEqual(await ebay.extract_watchlist_ids(page), [ITEM_B, ITEM_A])

    async def test_collects_cards_before_virtualized_nodes_disappear(self):
        page = AsyncMock()
        page.evaluate.side_effect = [0, 1, 1, 0, 0, 0, 0]
        with patch.object(ebay, "extract_watchlist_ids", new_callable=AsyncMock) as extract:
            extract.side_effect = [[ITEM_A], [ITEM_B], [ITEM_C], [ITEM_C], [ITEM_C], [ITEM_C]]
            self.assertEqual(await ebay.collect_visible_watchlist_ids(page), [ITEM_A, ITEM_B, ITEM_C])

    async def test_follows_next_without_inventing_page_parameters(self):
        ctx, page = self.make_page()
        next_control = AsyncMock()
        with patch.object(ebay, "collect_visible_watchlist_ids", new_callable=AsyncMock) as collect, \
                patch.object(ebay, "watchlist_next_control", new_callable=AsyncMock) as next_page:
            collect.side_effect = [[ITEM_A, ITEM_B], [ITEM_B, ITEM_C]]
            next_page.side_effect = [next_control, None]
            result = await ebay.collect_watchlist_ids(ctx, WATCHLIST, 50, 0)
        self.assertEqual(result, [ITEM_A, ITEM_B, ITEM_C])
        page.goto.assert_awaited_once_with(WATCHLIST, wait_until="domcontentloaded", timeout=60000)
        next_control.click.assert_awaited_once()
        page.close.assert_awaited_once()

    async def test_stuck_next_reports_incomplete_collection(self):
        ctx, page = self.make_page()
        page.wait_for_function.side_effect = ebay.PWTimeoutError("no new cards")
        with patch.object(ebay, "collect_visible_watchlist_ids", AsyncMock(return_value=[ITEM_A])), \
                patch.object(ebay, "watchlist_next_control", AsyncMock(return_value=AsyncMock())):
            with self.assertRaisesRegex(RuntimeError, "collection is incomplete"):
                await ebay.collect_watchlist_ids(ctx, WATCHLIST, 50, 0)
        page.close.assert_awaited_once()

    async def test_page_limit_does_not_silently_truncate(self):
        ctx, page = self.make_page()
        with patch.object(ebay, "collect_visible_watchlist_ids", AsyncMock(return_value=[ITEM_A])), \
                patch.object(ebay, "watchlist_next_control", AsyncMock(return_value=AsyncMock())):
            with self.assertRaisesRegex(RuntimeError, "increase --max-pages"):
                await ebay.collect_watchlist_ids(ctx, WATCHLIST, 1, 0)

    async def test_disabled_next_is_end_of_list(self):
        _, page = self.make_page()
        control = AsyncMock()
        control.is_visible.return_value = True
        control.is_enabled.return_value = True
        control.get_attribute.side_effect = ["true", "pagination__next"]
        page.locator = MagicMock()
        page.locator.return_value.all = AsyncMock(return_value=[control])
        self.assertIsNone(await ebay.watchlist_next_control(page))

    async def test_signin_redirect_reports_expired_session(self):
        ctx, page = self.make_page()
        page.url = "https://signin.ebay.de/"
        with self.assertRaisesRegex(RuntimeError, "run --login"):
            await ebay.collect_watchlist_ids(ctx, WATCHLIST, 50, 0)
        page.close.assert_awaited_once()


class ListingTests(unittest.IsolatedAsyncioTestCase):
    async def test_403_waits_without_immediately_reloading(self):
        ctx, page = AsyncMock(), AsyncMock()
        ctx.new_page.return_value = page
        page.goto.return_value = SimpleNamespace(status=403)
        page.wait_for_selector.side_effect = ebay.PWTimeoutError("blocked")
        with self.assertRaises(ebay.ListingHTTPError) as raised:
            await ebay.scrape_item(ctx, URL, Path("unused"), None)
        self.assertEqual(raised.exception.status, 403)
        page.goto.assert_awaited_once()
        page.close.assert_awaited_once()

    async def test_403_can_resolve_to_valid_listing(self):
        ctx, page = AsyncMock(), AsyncMock()
        ctx.new_page.return_value = page
        page.url = URL
        page.goto.return_value = SimpleNamespace(status=403)
        page.evaluate.return_value = {"title": "Magic collection"}
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(ebay, "extract_times", AsyncMock(return_value={})), \
                patch.object(ebay, "extract_gallery", AsyncMock(return_value=[])), \
                patch.object(ebay, "extract_description", AsyncMock(return_value=None)), \
                patch.object(ebay, "download_images", AsyncMock(return_value=[])):
            result = await ebay.scrape_item(ctx, URL, Path(temp), None, "TCG")
        self.assertEqual(result["title"], "Magic collection")
        page.goto.assert_awaited_once()

    async def test_retry_saves_success_and_rerun_skips_it(self):
        ctx, failures = AsyncMock(), []
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(ebay, "scrape_item", new_callable=AsyncMock) as scrape, \
                patch.object(ebay.asyncio, "sleep", new_callable=AsyncMock) as sleep:
            scrape.side_effect = [ebay.ListingHTTPError(403, URL), record()]
            params = ([(URL, "TCG")], Path(temp), 3, None, False, 2, Path(temp) / "profile", True)
            self.assertEqual(await ebay.run(*params, ctx=ctx, failed_urls=failures), [record()])
            self.assertEqual(failures, [])
            sleep.assert_awaited_once_with(15)
            self.assertEqual(await ebay.run(*params, ctx=ctx, failed_urls=failures), [])
            self.assertEqual(scrape.await_count, 2)
            self.assertIn(ITEM_A, ebay.load_existing_ids(Path(temp)))
        ctx.close.assert_not_awaited()

    async def test_exhausted_retries_report_failure_without_final_retry_sleep(self):
        failures = []
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(ebay, "scrape_item", AsyncMock(side_effect=ebay.ListingHTTPError(403, URL))), \
                patch.object(ebay.asyncio, "sleep", new_callable=AsyncMock) as sleep:
            result = await ebay.run([(URL, "TCG")], Path(temp), 3, None, False, 2,
                                    Path(temp) / "profile", True, ctx=AsyncMock(), failed_urls=failures)
            self.assertEqual(result, [])
            self.assertEqual(failures, [URL])
            sleep.assert_awaited_once_with(15)
            self.assertEqual(ebay.load_existing_ids(Path(temp)), set())

    async def test_watchlist_and_listing_use_one_browser_context(self):
        ctx = AsyncMock()
        args = argparse.Namespace(profile=Path("profile"), headful=False, max_pages=50,
                                  delay=0, capture_ajax=False, out=Path("unused"),
                                  max_images=None, retries=2)
        with patch.object(ebay, "async_playwright", MagicMock(return_value=AsyncMock())), \
                patch.object(ebay, "open_context", AsyncMock(return_value=ctx)) as opened, \
                patch.object(ebay, "collect_watchlist_ids", AsyncMock(return_value=[ITEM_A])), \
                patch.object(ebay, "run", AsyncMock(return_value=[record()])) as scrape:
            targets, records = await ebay.run_watchlists(
                args, [("TCG", WATCHLIST)], skip_existing=True, db_path=None, failed_urls=[])
        self.assertEqual(targets, [(URL, "TCG")])
        self.assertEqual(records, [record()])
        opened.assert_awaited_once()
        self.assertIs(scrape.call_args.kwargs["ctx"], ctx)
        ctx.close.assert_awaited_once()

    async def test_browser_uses_native_user_agent(self):
        playwright = SimpleNamespace(chromium=SimpleNamespace(launch_persistent_context=AsyncMock()))
        with tempfile.TemporaryDirectory() as temp:
            await ebay.open_context(playwright, Path(temp), False)
        self.assertNotIn("user_agent", playwright.chromium.launch_persistent_context.call_args.kwargs)

    async def test_403_closed_tab_and_failed_cleanup_preserve_http_status(self):
        ctx, page = AsyncMock(), AsyncMock()
        ctx.new_page.return_value = page
        page.goto.return_value = SimpleNamespace(status=403)
        page.wait_for_selector.side_effect = RuntimeError("Target page, context or browser has been closed")
        page.close.side_effect = RuntimeError("already closed")
        with self.assertRaises(ebay.ListingHTTPError) as raised:
            await ebay.scrape_item(ctx, URL, Path("unused"), None)
        self.assertEqual(raised.exception.status, 403)

    async def test_closed_tab_after_block_does_not_shorten_backoff(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(ebay, "scrape_item", AsyncMock(side_effect=[
                    ebay.ListingHTTPError(403, URL), RuntimeError("page closed"), record(),
                ])), patch.object(ebay.asyncio, "sleep", new_callable=AsyncMock) as sleep:
            await ebay.run([(URL, "TCG")], Path(temp), 3, None, False, 3, Path(temp),
                           True, ctx=AsyncMock())
        self.assertEqual([call.args[0] for call in sleep.await_args_list], [15, 30])


class BrowserSelectionTests(unittest.IsolatedAsyncioTestCase):
    def playwright(self):
        return SimpleNamespace(
            chromium=SimpleNamespace(launch_persistent_context=AsyncMock()),
            firefox=SimpleNamespace(launch_persistent_context=AsyncMock()),
        )

    async def test_firefox_has_native_settings_and_no_chrome_flags(self):
        p = self.playwright()
        with tempfile.TemporaryDirectory() as temp:
            await ebay.open_context(p, Path(temp), True, browser="firefox")
        p.chromium.launch_persistent_context.assert_not_awaited()
        self.assertEqual(p.firefox.launch_persistent_context.call_args.kwargs, {
            "headless": False, "locale": "de-DE", "viewport": {"width": 1440, "height": 900},
        })

    async def test_chrome_has_sandbox_enabled_and_no_custom_flags(self):
        p = self.playwright()
        with tempfile.TemporaryDirectory() as temp:
            await ebay.open_context(p, Path(temp), False)
        options = p.chromium.launch_persistent_context.call_args.kwargs
        self.assertTrue(options["chromium_sandbox"])
        self.assertNotIn("args", options)

    async def test_engine_profiles_cannot_be_mixed(self):
        for browser, marker in (("firefox", "Local State"), ("chrome", "prefs.js")):
            with self.subTest(browser=browser), tempfile.TemporaryDirectory() as temp:
                (Path(temp) / marker).touch()
                p = self.playwright()
                with self.assertRaisesRegex(RuntimeError, "cannot use"):
                    await ebay.open_context(p, Path(temp), False, browser=browser)
                p.firefox.launch_persistent_context.assert_not_awaited()
                p.chromium.launch_persistent_context.assert_not_awaited()

    async def test_missing_firefox_has_install_instruction(self):
        p = self.playwright()
        p.firefox.launch_persistent_context.side_effect = RuntimeError("Executable doesn't exist")
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(RuntimeError, "python -m playwright install firefox"):
                await ebay.open_context(p, Path(temp), False, browser="firefox")

    async def test_browser_context_does_not_inject_fake_browser_properties(self):
        ctx = AsyncMock()
        with patch.object(ebay, "async_playwright", MagicMock(return_value=AsyncMock())), \
                patch.object(ebay, "open_context", AsyncMock(return_value=ctx)) as opened:
            async with ebay.browser_context(Path("profile_firefox"), True, browser="firefox"):
                pass
        self.assertEqual(opened.call_args.kwargs["browser"], "firefox")
        ctx.add_init_script.assert_not_awaited()
        ctx.close.assert_awaited_once()

    async def test_old_firefox_on_macos_requires_upgrade_before_launch(self):
        p = self.playwright()
        with patch.object(ebay.sys, "platform", "darwin"), \
                patch.object(ebay, "version", return_value="1.62.0"):
            with self.assertRaisesRegex(RuntimeError, "playwright==1.65.2"):
                await ebay.open_context(p, Path("unused-profile"), True, browser="firefox")
        p.firefox.launch_persistent_context.assert_not_awaited()

    async def test_fixed_firefox_version_on_macos_can_launch(self):
        p = self.playwright()
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(ebay.sys, "platform", "darwin"), \
                patch.object(ebay, "version", return_value="1.65.2"):
            await ebay.open_context(p, Path(temp), False, browser="firefox")
        p.firefox.launch_persistent_context.assert_awaited_once()

    async def test_browser_startup_failure_is_actionable_runtime_error(self):
        p = self.playwright()
        p.firefox.launch_persistent_context.side_effect = Exception(
            "Failed to launch the browser process.\nBrowser logs:\nsandbox_extension_issue_file_to_process failed"
        )
        with tempfile.TemporaryDirectory() as temp, patch.object(ebay, "require_supported_firefox"):
            with self.assertRaisesRegex(RuntimeError, "Firefox could not start with profile") as raised:
                await ebay.open_context(p, Path(temp), True, browser="firefox")
        self.assertNotIn("Browser logs:", str(raised.exception))


class LoginTests(unittest.IsolatedAsyncioTestCase):
    def page(self, url=WATCHLIST, status=200, title="eBay Watchlist"):
        page = AsyncMock()
        page.url = url
        page.goto.return_value = SimpleNamespace(status=status)
        page.title.return_value = title
        page.locator = MagicMock()
        page.locator.return_value.count = AsyncMock(return_value=0)
        return page

    async def login_with_pages(self, pages, answers):
        ctx = AsyncMock()
        # A stale sign-in tab must not veto verification of the shared session.
        ctx.pages = [self.page("https://signin.ebay.de/")]
        ctx.new_page.side_effect = pages
        output = io.StringIO()
        with patch.object(ebay, "async_playwright", MagicMock(return_value=AsyncMock())), \
                patch.object(ebay, "open_context", AsyncMock(return_value=ctx)), \
                patch("builtins.input", side_effect=answers), \
                redirect_stdout(output), redirect_stderr(output):
            try:
                await ebay.login(Path("profile"), "www.ebay.de")
            except BaseException as exc:
                return ctx, output.getvalue(), exc
        return ctx, output.getvalue(), None

    async def test_verifies_session_even_with_only_stale_signin_tabs(self):
        initial, verified = self.page(), self.page()
        ctx, output, error = await self.login_with_pages([initial, verified], [""])
        self.assertIsNone(error)
        verified.goto.assert_awaited_once_with("https://www.ebay.de/mye/myebay/watchlist",
                                               wait_until="domcontentloaded", timeout=60000)
        self.assertIn("verified and saved", output)
        ctx.close.assert_awaited_once()

    async def test_original_tab_can_be_closed_during_login(self):
        initial, verified = self.page(), self.page()
        initial.is_closed = MagicMock(return_value=True)
        ctx, output, error = await self.login_with_pages([initial, verified], [""])
        self.assertIsNone(error)
        initial.goto.assert_awaited_once()
        self.assertIn("verified and saved", output)
        ctx.close.assert_awaited_once()

    async def test_query_parameters_are_not_signin_or_challenge_pages(self):
        verified = self.page(WATCHLIST + "&return=signin&token=challenge&splashui=1")
        _, output, error = await self.login_with_pages([self.page(), verified], [""])
        self.assertIsNone(error)
        self.assertIn("verified and saved", output)
        self.assertNotIn("token=", output)

    async def test_blocked_verification_is_not_reported_as_logged_out(self):
        ctx, output, error = await self.login_with_pages(
            [self.page(), self.page(status=403)], ["", "q"])
        self.assertIsInstance(error, SystemExit)
        self.assertIn("HTTP 403", output)
        self.assertIn("blocked request does not mean you are logged out", output)
        self.assertNotIn("verified and saved", output)
        ctx.close.assert_awaited_once()

    async def test_signin_redirect_can_be_completed_before_retry(self):
        ctx, output, error = await self.login_with_pages(
            [self.page(), self.page("https://signin.ebay.de/?token=secret"), self.page()], ["", ""])
        self.assertIsNone(error)
        self.assertIn("session expired or not logged in", output)
        self.assertIn("verified and saved", output)
        self.assertNotIn("token=secret", output)
        ctx.close.assert_awaited_once()

    async def test_signin_form_on_watchlist_url_is_not_verified(self):
        _, output, error = await self.login_with_pages(
            [self.page(), self.page(title="Einloggen oder neu anmelden | eBay")], ["", "q"])
        self.assertIsInstance(error, SystemExit)
        self.assertIn("still shows a sign-in form", output)
        self.assertNotIn("verified and saved", output)

    async def test_http_200_security_check_is_not_saved_as_success(self):
        ctx, output, error = await self.login_with_pages(
            [self.page(), self.page(title="Pardon Our Interruption")], ["", "q"])
        self.assertIsInstance(error, SystemExit)
        self.assertIn("security check", output)
        self.assertNotIn("verified and saved", output)
        ctx.close.assert_awaited_once()

    async def test_abort_closes_profile(self):
        ctx, _, error = await self.login_with_pages([self.page()], ["q"])
        self.assertIsInstance(error, SystemExit)
        ctx.close.assert_awaited_once()

    async def test_ctrl_c_closes_profile(self):
        ctx, _, error = await self.login_with_pages([self.page()], [KeyboardInterrupt()])
        self.assertIsInstance(error, KeyboardInterrupt)
        ctx.close.assert_awaited_once()


class SessionUrlTests(unittest.TestCase):
    def test_signin_and_challenge_paths_are_rejected(self):
        for url in ("https://signin.ebay.de/", "https://www.ebay.de/signin/",
                    "https://www.ebay.de/splashui/captcha", "https://www.ebay.de/challenge/",
                    "https://challenge.ebay.de/"):
            with self.subTest(url=url), self.assertRaises(RuntimeError):
                ebay.check_session(url)

    def test_redirect_query_does_not_mark_watchlist_as_a_challenge(self):
        ebay.check_session(WATCHLIST + "&return=signin&splashui=1&token=challenge")


if __name__ == "__main__":
    unittest.main()
