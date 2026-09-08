"""
    mtg.deck.scrapers.spicerack
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~
    Basic scraper for SpiceRack (spicerack.gg) event decklists.

    URL shapes seen in the tournament catalog:
        https://www.spicerack.gg/events/3106717

    NOTE: scaffold — verify the event page's decklist links/selectors first.
"""
import logging
from typing import override

from mtg.deck.scrapers import DeckScraper, DeckUrlsContainerScraper
from mtg.utils.scrape import ScrapingError

_log = logging.getLogger(__name__)

URL_PREFIX = "https://www.spicerack.gg"


@DeckScraper.registered
class SpiceRackDeckScraper(DeckScraper):
    """Scraper of an individual SpiceRack decklist page."""

    @staticmethod
    @override
    def is_valid_url(url: str) -> bool:
        return "spicerack.gg/deck" in url.lower()

    @override
    def _parse_metadata(self) -> None:
        pass

    @override
    def _parse_deck(self) -> None:
        textarea = self._soup.find("textarea")
        if textarea:
            self._decklist = textarea.text.strip()
            return
        raise ScrapingError("Decklist not found", scraper=type(self), url=self.url)


@DeckUrlsContainerScraper.registered
class SpiceRackEventScraper(DeckUrlsContainerScraper):
    """Scraper of a SpiceRack event page (container of decklists)."""
    CONTAINER_NAME = "SpiceRack event"  # override
    DECK_SCRAPERS = SpiceRackDeckScraper,  # override
    DECK_URL_PREFIX = URL_PREFIX  # override

    @staticmethod
    @override
    def is_valid_url(url: str) -> bool:
        return "spicerack.gg/events/" in url.lower() or "spicerack.gg/event/" in url.lower()

    @override
    def _collect(self) -> list[str]:
        raise ScrapingError("Event links not discovered", scraper=type(self), url=self.url)
