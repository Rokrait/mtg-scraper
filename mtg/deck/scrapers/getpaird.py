"""
    mtg.deck.scrapers.getpaird
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~
    Basic scraper for Paird (getpaird.io) tournament decklists.

    URL shapes seen in the tournament catalog:
        https://getpaird.io/tournaments/rebound-cdf-modern-VzBcY4

    NOTE: scaffold — verify the tournament page's decklist links/selectors first.
"""
import logging
from typing import override

from mtg.deck.scrapers import DeckScraper, DeckUrlsContainerScraper
from mtg.utils.scrape import ScrapingError

_log = logging.getLogger(__name__)

URL_PREFIX = "https://getpaird.io"


@DeckScraper.registered
class GetPairdDeckScraper(DeckScraper):
    """Scraper of an individual Paird decklist page."""

    @staticmethod
    @override
    def is_valid_url(url: str) -> bool:
        return "getpaird.io" in url.lower() and "deck" in url.lower()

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
class GetPairdTournamentScraper(DeckUrlsContainerScraper):
    """Scraper of a Paird tournament page (container of decklists)."""
    CONTAINER_NAME = "Paird tournament"  # override
    DECK_SCRAPERS = GetPairdDeckScraper,  # override
    DECK_URL_PREFIX = URL_PREFIX  # override

    @staticmethod
    @override
    def is_valid_url(url: str) -> bool:
        return "getpaird.io/tournaments/" in url.lower() or "getpaird.io/tournament/" in url.lower()

    @override
    def _collect(self) -> list[str]:
        raise ScrapingError("Event links not discovered", scraper=type(self), url=self.url)
