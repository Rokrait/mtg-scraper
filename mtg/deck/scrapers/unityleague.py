"""
    mtg.deck.scrapers.unityleague
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
    Basic scraper for Unity League (unityleague.gg) event decklists.

    URL shapes seen in the tournament catalog:
        https://unityleague.gg/events/34100/

    NOTE: this is a scaffold — verify the event page's decklist links/selectors
    against a real event page before relying on it.
"""
import logging
from typing import override

from mtg.deck.scrapers import DeckScraper, DeckUrlsContainerScraper
from mtg.utils.scrape import ScrapingError

_log = logging.getLogger(__name__)

URL_PREFIX = "https://unityleague.gg"


@DeckScraper.registered
class UnityLeagueDeckScraper(DeckScraper):
    """Scraper of an individual Unity League decklist page."""

    @staticmethod
    @override
    def is_valid_url(url: str) -> bool:
        return "unityleague.gg/event/" in url.lower()

    @staticmethod
    @override
    def sanitize_url(url: str) -> str:
        return url.removesuffix("/")

    @override
    def _parse_metadata(self) -> None:
        # TODO: inspect the decklist page — name/author/format/date
        pass

    @override
    def _parse_deck(self) -> None:
        # TODO: parse the deck lines (maindeck / sideboard / commander)
        textarea = self._soup.find("textarea")
        if textarea:
            self._decklist = textarea.text.strip()
            return
        raise ScrapingError("Decklist not found", scraper=type(self), url=self.url)


@DeckUrlsContainerScraper.registered
class UnityLeagueEventScraper(DeckUrlsContainerScraper):
    """Scraper of a Unity League event page (container of decklists)."""
    CONTAINER_NAME = "Unity League event"  # override
    DECK_SCRAPERS = UnityLeagueDeckScraper,  # override
    DECK_URL_PREFIX = URL_PREFIX  # override

    @staticmethod
    @override
    def is_valid_url(url: str) -> bool:
        return "unityleague.gg/events/" in url.lower() or "unityleague.gg/event/" in url.lower()

    @override
    def _collect(self) -> list[str]:
        # TODO: find the decklist links on the event page
        raise ScrapingError("Event links not discovered", scraper=type(self), url=self.url)
