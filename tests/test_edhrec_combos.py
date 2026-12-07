"""Fixture-based tests for the EDHREC combo scraper (no network)."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from mtg.deck.scrapers.edhrec_combos import (
    EXPECTED_COUNTS,
    combo_page_path,
    completeness_line,
    normalise_colors,
    parse_combo_page,
    scrape,
    summary_line,
)

FIXTURES = Path(__file__).parent / "fixtures" / "edhrec_combos"
PAGES_URL = "https://json.edhrec.com/pages"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def two_page_fixture() -> tuple[dict, dict]:
    """The saved colourless pages, trimmed to two pages of pagination."""
    first = copy.deepcopy(load_fixture("colorless.json"))
    second = copy.deepcopy(load_fixture("colorless-1.json"))
    first["container"]["json_dict"]["total_pages"] = 2
    first["container"]["json_dict"]["more"] = "combos/colorless-1.json"
    second["total_pages"] = 2
    second["more"] = None
    return first, second


class FakeResponse:
    status_code = 200

    def __init__(self, payload: dict) -> None:
        self._payload = payload
        self.content = b"x" * 3000

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class FakeSession:
    """Serves fixture payloads for exact JSON URLs and records the requests."""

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


class ParseTest(unittest.TestCase):
    def test_parses_first_wrapped_page(self) -> None:
        page = parse_combo_page(load_fixture("colorless.json"), "colorless")
        self.assertEqual(len(page["combos"]), 100)
        self.assertEqual(page["total_pages"], 9)
        self.assertEqual(page["more"], "combos/colorless-1.json")

        first = page["combos"][0]
        self.assertEqual(first["id"], "4131-4547")
        self.assertEqual(first["source_id"], "4131-4547")
        self.assertEqual(first["spellbook_id"], "4131-4547")
        self.assertEqual(first["name"], "Basalt Monolith + Forsaken Monument")
        self.assertEqual(first["color_identity"], "colorless")
        self.assertEqual(first["colors"], "")
        self.assertEqual(
            [card["name"] for card in first["cards"]],
            ["Basalt Monolith", "Forsaken Monument"],
        )
        self.assertTrue(all(card["qty"] == 1 for card in first["cards"]))
        self.assertEqual(first["results"], ["Infinite colorless mana"])
        self.assertEqual(first["decks"], 69301)
        self.assertEqual(first["rank"], 23)
        self.assertEqual(first["url"], "https://edhrec.com/combos/colorless/4131-4547")
        self.assertEqual(
            first["spellbook_url"], "https://commanderspellbook.com/combo/4131-4547/"
        )

    def test_parses_flat_later_page(self) -> None:
        page = parse_combo_page(load_fixture("colorless-1.json"), "colorless")
        self.assertEqual(len(page["combos"]), 100)
        self.assertEqual(page["total_pages"], 9)
        self.assertEqual(page["more"], "combos/colorless-2.json")
        self.assertEqual(page["combos"][0]["id"], "2034-2866-3689-5705")
        self.assertEqual(len(page["combos"][0]["cards"]), 4)
        self.assertEqual(page["combos"][0]["decks"], 2451)

    def test_page_paths(self) -> None:
        self.assertEqual(combo_page_path("colorless", 0), "combos/colorless")
        self.assertEqual(combo_page_path("azorius", 1), "combos/azorius-1")
        self.assertEqual(combo_page_path("simic", 8), "combos/simic-8")

    def test_colour_letters_are_normalised_in_wubrg_order(self) -> None:
        self.assertEqual(normalise_colors("WU", "azorius"), "W,U")
        self.assertEqual(normalise_colors("", "five-color"), "W,U,B,R,G")
        self.assertEqual(normalise_colors(["G", "U"], "simic"), "U,G")
        self.assertEqual(normalise_colors(None, "colorless"), "")

    def test_expected_counts_cover_the_32_colour_pages(self) -> None:
        self.assertEqual(len(EXPECTED_COUNTS), 32)
        self.assertEqual(sum(EXPECTED_COUNTS.values()), 72246)
        self.assertEqual(EXPECTED_COUNTS["colorless"], 825)
        self.assertEqual(EXPECTED_COUNTS["five-color"], 2929)


class CompletenessTest(unittest.TestCase):
    def test_full_colour_is_ticked(self) -> None:
        self.assertEqual(completeness_line("azorius", 2751, 2751), "azorius 2,751/2,751 ✓")

    def test_below_98_percent_warns(self) -> None:
        line = completeness_line("azorius", 2690, 2751)
        self.assertIn("2,690/2,751", line)
        self.assertIn("warning", line)
        self.assertIn("98", line)

    def test_exactly_98_percent_does_not_warn(self) -> None:
        self.assertNotIn("warning", completeness_line("azorius", 980, 1000))

    def test_partial_colour_says_it_resumes(self) -> None:
        line = completeness_line(
            "simic", 100, 4311, complete=False, pages_done=1, total_pages=44
        )
        self.assertIn("(pages 1/44, resumes)", line)

    def test_summary_line_uses_the_stored_summary(self) -> None:
        line = summary_line(
            {"slug": "dimir", "scraped": 2419, "expected": 2419, "complete": True}
        )
        self.assertEqual(line, "dimir 2,419/2,419 ✓")


class ScrapeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.output = self.root / "edhrec_combos.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_pagination_writes_checkpoint_and_summary(self) -> None:
        first, second = two_page_fixture()
        session = FakeSession(
            {
                page_url("combos/colorless"): first,
                page_url("combos/colorless-1"): second,
            }
        )
        data = scrape(
            self.output,
            colors=["colorless"],
            delay=0,
            session=session,
            expected_counts={"colorless": 825},
        )

        self.assertEqual(session.urls, [
            page_url("combos/colorless"),
            page_url("combos/colorless-1"),
        ])
        self.assertEqual(data["count"], 200)
        summary = data["color_summaries"]["colorless"]
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["pages_done"], 2)
        self.assertEqual(summary["scraped"], 200)
        self.assertIn("200/825", summary["line"])

        saved = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(saved["count"], 200)
        self.assertEqual(len({c["id"] for c in saved["combos"]}), 200)

    def test_resume_continues_after_an_interrupt(self) -> None:
        first, second = two_page_fixture()
        session = FakeSession(
            {
                page_url("combos/colorless"): first,
                page_url("combos/colorless-1"): second,
            }
        )
        partial = scrape(
            self.output,
            colors=["colorless"],
            delay=0,
            max_pages=1,
            session=session,
        )
        self.assertEqual(partial["count"], 100)
        summary = partial["color_summaries"]["colorless"]
        self.assertFalse(summary["complete"])
        self.assertEqual(summary["next_page"], 1)

        resumed_session = FakeSession(
            {page_url("combos/colorless-1"): second}
        )
        resumed = scrape(
            self.output,
            colors=["colorless"],
            delay=0,
            session=resumed_session,
        )
        self.assertEqual(resumed_session.urls, [page_url("combos/colorless-1")])
        self.assertEqual(resumed["count"], 200)
        self.assertTrue(resumed["color_summaries"]["colorless"]["complete"])

        completed = scrape(
            self.output,
            colors=["colorless"],
            delay=0,
            session=FakeSession({}),
        )
        self.assertEqual(completed["count"], 200)
        self.assertEqual(
            completed["color_summaries"]["colorless"]["pages_done"], 2
        )

    def test_fresh_refetches_the_first_page(self) -> None:
        first, second = two_page_fixture()
        pages = {
            page_url("combos/colorless"): first,
            page_url("combos/colorless-1"): second,
        }
        scrape(self.output, colors=["colorless"], delay=0, session=FakeSession(pages))
        session = FakeSession(pages)
        scrape(
            self.output,
            colors=["colorless"],
            delay=0,
            fresh=True,
            session=session,
        )
        self.assertEqual(session.urls[0], page_url("combos/colorless"))

    def test_unknown_colour_is_rejected_before_any_request(self) -> None:
        with self.assertRaises(ValueError):
            scrape(
                self.output,
                colors=["nope"],
                delay=0,
                session=FakeSession({}),
            )


if __name__ == "__main__":
    unittest.main()
