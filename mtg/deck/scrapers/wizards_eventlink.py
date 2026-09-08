"""
    mtg.deck.scrapers.wizards_eventlink
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
    Basic scraper for Wizards EventLink (eventlink.wizards.com) store-event decklists.

    URL shapes seen in the tournament catalog:
        https://eventlink.wizards.com/stores/14702/events/11656925/rounds/3/standings

    NOTE: scaffold — EventLink is a JS app; decklists may need its API. Verify first.
"""
import logging
from typing import override

from mtg.deck.scrapers import DeckScraper, DeckUrlsContainerScraper
from mtg.utils.scrape import ScrapingError

_log = logging.getLogger(__name__)

URL_PREFIX = "https://eventlink.wizards.com"


@DeckScraper.registered
class EventLinkDeckScraper(DeckScraper):
    """Scraper of an individual EventLink decklist page."""

    @staticmethod
    @override
    def is_valid_url(url: str) -> bool:
        return "eventlink.wizards.com" in url.lower() and "deck" in url.lower()

    @override
    def _parse_metadata(self) -> None:
        pass

    @override
    def _parse_deck(self) -> None:
        raise ScrapingError("Decklist parse not implemented", scraper=type(self), url=self.url)


@DeckUrlsContainerScraper.registered
class EventLinkEventScraper(DeckUrlsContainerScraper):
    """Scraper of an EventLink store-event page (container of decklists)."""
    CONTAINER_NAME = "Wizards EventLink event"  # override
    DECK_SCRAPERS = EventLinkDeckScraper,  # override
    DECK_URL_PREFIX = URL_PREFIX  # override

    @staticmethod
    @override
    def is_valid_url(url: str) -> bool:
        return "eventlink.wizards.com" in url.lower()

    @override
    def _collect(self) -> list[str]:
        raise ScrapingError("Event links not discovered", scraper=type(self), url=self.url)
