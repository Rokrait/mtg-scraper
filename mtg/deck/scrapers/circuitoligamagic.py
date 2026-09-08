"""
    mtg.deck.scrapers.circuitoligamagic
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
    Basic scraper for Circuito Liga Magic (circuitoligamagic.com.br) stage/event decklists.

    URL shapes seen in the tournament catalog:
        https://www.circuitoligamagic.com.br/stage-profile/9217

    NOTE: scaffold — verify the stage-profile page's decklist links/selectors first.
"""
import logging
from typing import override

from mtg.deck.scrapers import DeckScraper, DeckUrlsContainerScraper
from mtg.utils.scrape import ScrapingError

_log = logging.getLogger(__name__)

URL_PREFIX = "https://www.circuitoligamagic.com.br"


@DeckScraper.registered
class CircuitoLigaMagicDeckScraper(DeckScraper):
    """Scraper of an individual Circuito Liga Magic decklist page."""

    @staticmethod
    @override
    def is_valid_url(url: str) -> bool:
        return "circuitoligamagic.com.br/stage-profile" in url.lower()

    @override
    def _parse_metadata(self) -> None:
        # TODO: deck name / author / format / date
        pass

    @override
    def _parse_deck(self) -> None:
        # TODO: parse the deck lines
        textarea = self._soup.find("textarea")
        if textarea:
            self._decklist = textarea.text.strip()
            return
        raise ScrapingError("Decklist not found", scraper=type(self), url=self.url)


@DeckUrlsContainerScraper.registered
class CircuitoLigaMagicStageScraper(DeckUrlsContainerScraper):
    """Scraper of a Circuito Liga Magic stage-profile page (container of decklists)."""
    CONTAINER_NAME = "Circuito Liga Magic stage"  # override
    DECK_SCRAPERS = CircuitoLigaMagicDeckScraper,  # override
    DECK_URL_PREFIX = URL_PREFIX  # override

    @staticmethod
    @override
    def is_valid_url(url: str) -> bool:
        return "circuitoligamagic.com.br" in url.lower()

    @override
    def _collect(self) -> list[str]:
        # TODO: find decklist links on the stage-profile page
        raise ScrapingError("Event links not discovered", scraper=type(self), url=self.url)
