"""Local browser fixtures; opt in with EBAY_BROWSER_TESTS=1.

Install the eBay requirements and run `python -m playwright install chromium`
first. These tests never contact eBay or use the real browser profile.
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from ebay import ebay_scraper as ebay


@unittest.skipUnless(os.environ.get("EBAY_BROWSER_TESTS") == "1" and ebay.async_playwright,
                     "set EBAY_BROWSER_TESTS=1 to run local Chromium fixtures")
class EbayBrowserTests(unittest.IsolatedAsyncioTestCase):
    engine_name = "chromium"

    async def asyncSetUp(self):
        self.playwright = await ebay.async_playwright().start()
        self.browser = await getattr(self.playwright, self.engine_name).launch()
        self.ctx = await self.browser.new_context()

    async def asyncTearDown(self):
        await self.browser.close()
        await self.playwright.stop()

    async def test_virtual_cards_and_client_side_next(self):
        html = """
        <div id="list" style="height:220px;overflow-y:auto">
          <div style="height:800px"><div id="cards"></div></div>
        </div>
        <a href="/itm/999999999999">Recommendation</a>
        <button class="pagination__next">Next</button>
        <script>
          let pageNumber = 0;
          const list = document.querySelector('#list');
          function render() {
            const start = Math.min(9, Math.round(list.scrollTop /
                (list.scrollHeight - list.clientHeight) * 9));
            document.querySelector('#cards').innerHTML = [0,1,2].map(i =>
              '<input item-id="' + (100000000000 + pageNumber * 100 + start + i) + '">'
            ).join('');
          }
          list.addEventListener('scroll', render);
          document.querySelector('button').onclick = event => {
            setTimeout(() => {
              pageNumber++;
              list.scrollTop = 0;
              render();
              event.target.disabled = true;
            }, 100);
          };
          render();
        </script>
        """
        await self.ctx.route("https://watchlist.test/**", lambda route: route.fulfill(body=html))
        result = await ebay.collect_watchlist_ids(self.ctx, "https://watchlist.test/watchlist", 5, 0)
        expected = [str(100000000000 + p * 100 + i) for p in range(2) for i in range(12)]
        self.assertEqual(result, expected)

    async def test_403_page_that_becomes_a_listing(self):
        html = """
        <h1>Please wait</h1><script>
          setTimeout(() => { document.body.innerHTML =
            '<h1 class="x-item-title__mainTitle">Magic collection</h1>'; }, 100);
        </script>
        """
        await self.ctx.route("https://listing.test/**", lambda route: route.fulfill(status=403, body=html))
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(ebay, "extract_times", AsyncMock(return_value={})), \
                patch.object(ebay, "extract_gallery", AsyncMock(return_value=[])), \
                patch.object(ebay, "extract_description", AsyncMock(return_value=None)), \
                patch.object(ebay, "download_images", AsyncMock(return_value=[])):
            result = await ebay.scrape_item(self.ctx, "https://listing.test/itm/336898444197",
                                            Path(temp), None, "TCG")
        self.assertEqual(result["title"], "Magic collection")

    async def test_login_verifies_cookies_after_original_tab_closes(self):
        requests = []

        async def watchlist(route):
            cookie = route.request.headers.get("cookie", "")
            requests.append(cookie)
            if "fixture_session=signedin" in cookie:
                await route.fulfill(body='<title>Watchlist</title><input item-id="336898444197">')
            else:
                await route.fulfill(body='<title>Sign in</title><input type="password">')

        async def finish_login(*_args):
            await self.ctx.add_cookies([{"name": "fixture_session", "value": "signedin",
                                        "url": "https://www.ebay.de"}])
            await self.ctx.pages[0].close()
            return ""

        await self.ctx.route("https://www.ebay.de/**", watchlist)
        with patch.object(ebay, "async_playwright", MagicMock(return_value=AsyncMock())), \
                patch.object(ebay, "open_context", AsyncMock(return_value=self.ctx)), \
                patch.object(ebay.asyncio, "to_thread", side_effect=finish_login):
            await ebay.login(Path("unused-fixture-profile"), "www.ebay.de")
        self.assertEqual(len(requests), 2)
        self.assertNotIn("fixture_session", requests[0])
        self.assertIn("fixture_session=signedin", requests[1])


@unittest.skipUnless(os.environ.get("EBAY_FIREFOX_TESTS") == "1", "set EBAY_FIREFOX_TESTS=1 for Firefox")
class EbayFirefoxTests(EbayBrowserTests):
    engine_name = "firefox"

    async def test_persistent_firefox_profile_keeps_session_and_native_properties(self):
        with tempfile.TemporaryDirectory() as temp:
            profile = Path(temp) / "firefox"
            ctx = await ebay.open_context(self.playwright, profile, False, browser="firefox")
            try:
                await ctx.add_cookies([{"name": "fixture_session", "value": "signedin",
                                       "url": "https://www.ebay.de", "expires": 4102444800}])
                page = await ctx.new_page()
                properties = await page.evaluate("() => ({ua: navigator.userAgent, chrome: !!window.chrome})")
                self.assertIn("Firefox/", properties["ua"])
                self.assertFalse(properties["chrome"])
            finally:
                await ctx.close()
            ctx = await ebay.open_context(self.playwright, profile, False, browser="firefox")
            try:
                cookies = await ctx.cookies("https://www.ebay.de")
                self.assertTrue(any(c["name"] == "fixture_session" and c["value"] == "signedin" for c in cookies))
            finally:
                await ctx.close()


if __name__ == "__main__":
    unittest.main()
