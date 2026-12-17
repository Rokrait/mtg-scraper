"""Fixture-based tests for the EDHREC card/tag scraper (no network)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mtg.deck.scrapers.edhrec_data import (
    EXTRA_TAG_PAGES,
    Missing,
    all_tag_paths,
    fetch_json,
    parse_tag,
    scrape_extra_tag_pages,
    scrape_tag,
    status,
)

PAGES_URL = "https://json.edhrec.com/pages"


class FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.content = b"x" * 3000

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class FakeSession:
    def __init__(self, pages: dict[str, dict]) -> None:
        self.pages = pages
        self.urls: list[str] = []

    def get(self, url: str, timeout: float | None = None) -> FakeResponse:
        self.urls.append(url)
        if url not in self.pages:
            raise AssertionError(f"unexpected request: {url}")
        return FakeResponse(self.pages[url])


def page_url(path: str) -> str:
    return f"{PAGES_URL}/{path}.json"


def tag_payload(header: str, names: list[str]) -> dict:
    return {
        "header": header,
        "budget_counts": {"budget": 1, "middle": 2, "expensive": 3},
        "container": {"json_dict": {"cardlists": [{
            "tag": "topcards",
            "header": "Top Cards",
            "cardviews": [
                {"id": f"sid-{i}", "name": name, "num_decks": 10 - i,
                 "potential_decks": 100, "inclusion": 0.1}
                for i, name in enumerate(names)
            ],
        }]}},
    }


class ExtraTagPagesTest(unittest.TestCase):
    def test_extra_tag_pages_are_loaded_from_their_json_pages(self) -> None:
        self.assertIn("all-mana-rocks", EXTRA_TAG_PAGES)
        self.assertIn("game-changers", EXTRA_TAG_PAGES)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            session = FakeSession({
                page_url("top/mana-artifacts"): tag_payload("Top Mana Artifacts", ["Sol Ring"]),
                page_url("top/game-changers"): tag_payload("Top Game Changers", ["Rhystic Study"]),
            })
            for key in ("all-mana-rocks", "game-changers"):
                scrape_tag(key, root, session=session, timeout=30)
            self.assertEqual(session.urls, [
                page_url("top/mana-artifacts"),
                page_url("top/game-changers"),
            ])
            mana = json.loads((root / "tags" / "all-mana-rocks.json").read_text())
            game = json.loads((root / "tags" / "game-changers.json").read_text())
            self.assertEqual(mana["kind"], "tag")
            self.assertEqual(mana["slug"], "all-mana-rocks")
            self.assertEqual(mana["tag"]["name"], "All Mana Rocks")
            self.assertEqual(mana["source_url"], "https://edhrec.com/mana-rocks")
            self.assertEqual(mana["lists"]["topcards"]["cards"][0]["name"], "Sol Ring")
            self.assertEqual(game["tag"]["name"], "Game Changers")
            self.assertEqual(game["source_url"], "https://edhrec.com/game-changers")

    def test_parse_tag_defaults_to_the_tags_url_and_header(self) -> None:
        doc = parse_tag("tokens", tag_payload("Tokens", ["Sol Ring"]))
        self.assertEqual(doc["tag"]["name"], "Tokens")
        self.assertEqual(doc["source_url"], "https://edhrec.com/tags/tokens")

    def test_extra_tags_bulk_scrape_has_no_limit_and_refresh_rescrapes(self) -> None:
        pages = {
            page_url("top/mana-artifacts"): tag_payload("Top Mana Artifacts", ["Sol Ring"]),
            page_url("top/game-changers"): tag_payload("Top Game Changers", ["Rhystic Study"]),
        }
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            session = FakeSession(pages)
            with mock.patch("mtg.deck.scrapers.edhrec_data._session", return_value=session):
                first = scrape_extra_tag_pages(root, delay=0, timeout=30)
                second = scrape_extra_tag_pages(root, delay=0, timeout=30)
                refreshed = scrape_extra_tag_pages(root, delay=0, timeout=30, refresh=True)
                limited = scrape_extra_tag_pages(root, delay=0, timeout=30, refresh=True, limit=1)
            self.assertEqual((first["tag_pages"], first["scraped"]), (2, 2))
            self.assertEqual((second["scraped"], second["skipped"]), (0, 2))
            self.assertEqual((refreshed["scraped"], refreshed["skipped"]), (2, 0))
            self.assertEqual((limited["scraped"], limited["skipped"]), (1, 0))
            self.assertEqual(session.urls, [
                page_url("top/mana-artifacts"),
                page_url("top/game-changers"),
                page_url("top/mana-artifacts"),
                page_url("top/game-changers"),
                page_url("top/mana-artifacts"),
            ])

    def test_all_tag_paths_and_status_include_the_extra_tags(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            links = root / "links.tsv"
            links.write_text(
                "url\ttype\tsource\n"
                "https://edhrec.com/tags/tokens\ttags\tsitemap\n")
            paths = all_tag_paths(links, sitemap_only=True)
            self.assertEqual(paths[:2], ["all-mana-rocks", "game-changers"])
            self.assertIn("tokens", paths)
            (root / "tags").mkdir()
            (root / "tags" / "tokens.json").write_text("{}")
            (root / "tags" / "game-changers.json").write_text("{}")
            artdb = root / "artdb.sqlite"
            import sqlite3
            conn = sqlite3.connect(artdb)
            conn.execute("CREATE TABLE printings (oracle_id TEXT, lang TEXT, card_json TEXT)")
            conn.commit()
            conn.close()
            stats = status(artdb=artdb, links_tsv=links, output_dir=root, sitemap_only=True)
            self.assertEqual(stats["tags"]["total"], 3)
            self.assertEqual(stats["tags"]["done"], 2)
            self.assertEqual(stats["tags"]["remaining"], 1)

    def test_redirect_stub_is_a_missing_page(self) -> None:
        class RedirectSession:
            def get(self, url: str, timeout: float | None = None) -> FakeResponse:
                return FakeResponse({"redirect": "/cards/404"})

        with self.assertRaises(Missing):
            fetch_json(RedirectSession(), "cards/chaos-orb")


if __name__ == "__main__":
    unittest.main()
