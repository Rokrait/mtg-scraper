import json
import tempfile
import unittest
from pathlib import Path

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
            self.assertEqual(metadata["images"], [str(destination / "1.jpg")])

    def test_publish_record_rejects_unsafe_item_id(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaises(ValueError):
                mtg.publish_record({"item_id": "../escape"}, Path(temp_dir))


if __name__ == "__main__":
    unittest.main()
