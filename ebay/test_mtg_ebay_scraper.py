import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from ebay import mtg_ebay_scraper as mtg


class MtgEbayScraperTests(unittest.TestCase):
    def test_default_is_the_tcg_watchlist(self):
        args = mtg.build_parser().parse_args([])

        self.assertEqual(
            mtg.configured_watchlists(args), [("TCG", mtg.TCG_WATCHLIST_URL)]
        )
        self.assertIn("category:2536.EBAY-DE", mtg.TCG_WATCHLIST_URL)

    def test_publish_record_creates_vision_auction_folder(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source.jpg"
            source.write_bytes(b"image")
            destination = root / "open" / "123456789012"
            destination.mkdir(parents=True)
            (destination / "old.jpg").write_bytes(b"old")
            (destination / ".auction-vision").mkdir()

            published = mtg.publish_record(
                {
                    "item_id": "123456789012",
                    "images": [str(source)],
                    "title": "Example",
                },
                root / "open",
            )

            self.assertEqual(published, destination)
            self.assertEqual((destination / "1.jpg").read_bytes(), b"image")
            self.assertFalse((destination / "old.jpg").exists())
            self.assertTrue((destination / ".auction-vision").is_dir())
            metadata = json.loads((destination / "ebay.json").read_text())
            self.assertEqual(metadata["title"], "Example")
            self.assertEqual(metadata["images"], [str((destination / "1.jpg").resolve())])

    def test_publish_record_rejects_unsafe_item_id(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaises(ValueError):
                mtg.publish_record({"item_id": "../escape"}, Path(temp_dir))

    def test_partial_run_publishes_successes_and_returns_failure(self):
        success_id, failed_id = "336898444197", "137930049258"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            image = root / "source.jpg"
            image.write_bytes(b"image")

            async def scrape(*args, **kwargs):
                kwargs["failed_urls"].append(f"https://www.ebay.de/itm/{failed_id}")
                targets = [(f"https://www.ebay.de/itm/{item_id}", "TCG")
                           for item_id in (success_id, failed_id)]
                return targets, [{"item_id": success_id, "images": [str(image)]}]

            with patch.object(mtg.generic, "run_watchlists", AsyncMock(side_effect=scrape)):
                status = mtg.main(["--out", str(root / "data"), "--vision-out", str(root / "open"),
                                   "--db", "none"])
            self.assertEqual(status, 1)
            self.assertTrue((root / "open" / success_id / "1.jpg").is_file())
            self.assertFalse((root / "open" / failed_id).exists())
            self.assertEqual((root / "data" / "failed_urls.txt").read_text().strip(),
                             f"https://www.ebay.de/itm/{failed_id}")

    def test_refresh_and_force_disable_skipping(self):
        with tempfile.TemporaryDirectory() as temp:
            for flag in ("--refresh", "--force"):
                with self.subTest(flag=flag), \
                        patch.object(mtg.generic, "run_watchlists", AsyncMock(return_value=([], []))) as scrape:
                    self.assertEqual(mtg.main([flag, "--out", temp, "--db", "none"]), 0)
                    self.assertFalse(scrape.call_args.kwargs["skip_existing"])

    def test_browser_default_profiles_are_separate(self):
        for browser, expected in (("chrome", mtg.DEFAULT_PROFILE),
                                  ("firefox", mtg.EBAY_DIR / "browser_profile_firefox")):
            with self.subTest(browser=browser):
                args = mtg.build_parser().parse_args(["--browser", browser])
                mtg._normalise_args(args)
                self.assertEqual(args.profile, expected.resolve())

    def test_explicit_profile_is_preserved(self):
        args = mtg.build_parser().parse_args(["--browser", "firefox", "--profile", "custom-firefox"])
        mtg._normalise_args(args)
        self.assertEqual(args.profile, Path("custom-firefox").resolve())

    def test_firefox_login_uses_its_own_profile(self):
        with patch.object(mtg.generic, "login", new_callable=AsyncMock) as login:
            self.assertEqual(mtg.main(["--browser", "firefox", "--login"]), 0)
        self.assertEqual(login.call_args.kwargs["browser"], "firefox")
        self.assertEqual(login.call_args.args[0], (mtg.EBAY_DIR / "browser_profile_firefox").resolve())

    def test_firefox_cannot_copy_chrome_profile(self):
        with patch.object(mtg.generic, "copy_chrome_profile") as copy:
            self.assertEqual(mtg.main(["--browser", "firefox", "--copy-profile"]), 2)
        copy.assert_not_called()


if __name__ == "__main__":
    unittest.main()
