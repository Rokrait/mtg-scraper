"""
    mtg.deck.scrapers.sidequest
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~
    Basic scraper for SideQuest (sidequest.pl) league decklists.

    URL shapes seen in the tournament catalog:
        https://sidequest.pl/liga-mtg#section_MOD

    NOTE: scaffold — verify the league page's decklist links/selectors on the site first.
"""
import logging
from typing import override

from mtg.deck.scrapers import DeckScraper, DeckUrlsContainerScraper
from mtg.utils.scrape import ScrapingError

_log = logging.getLogger(__name__)

URL_PREFIX = "https://sidequest.pl"


@DeckScraper.registered
class SideQuestDeckScraper(DeckScraper):
    """Scraper of an individual SideQuest decklist page."""

    @staticmethod
    @override
    def is_valid_url(url: str) -> bool:
        return "sidequest.pl/deck" in url.lower()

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
class SideQuestLeagueScraper(DeckUrlsContainerScraper):
    """Scraper of a SideQuest league page (container of decklists, often via a hash section)."""
    CONTAINER_NAME = "SideQuest league"  # override
    DECK_SCRAPERS = SideQuestDeckScraper,  # override
    DECK_URL_PREFIX = URL_PREFIX  # override

    @staticmethod
    @override
    def is_valid_url(url: str) -> bool:
        return "sidequest.pl/" in url.lower()

    @override
    def _collect(self) -> list[str]:
        # TODO: find decklist links on the league/event page
        raise ScrapingError("Event links not discovered", scraper=type(self), url=self.url)
