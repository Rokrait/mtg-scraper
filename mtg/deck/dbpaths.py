"""
    mtg.deck.dbpaths
    ~~~~~~~~~~~~~~~~
    Where the centralized deck SQLite databases live.

    Deck data scraped by ``scripts/scrape_mtgdecks.py`` and
    ``scripts/scrape_mtgtop8.py`` is centralized in the sibling ``mtg-db`` repo
    (the same place Scryfall art, synthetic images and the owned-card collection
    live): one SQLite deck DB per format at ``data/decks/<format>/decks.db``.

    The data root is taken from the ``MTG_DATA_DIR`` environment variable; when
    unset it is auto-detected as the sibling ``mtg-db/data`` directory of this
    repo (the usual local layout). A single scrape run may cover several formats;
    each requested format is written to its own sub-folder DB, so
    ``--formats modern,commander`` is split into ``data/decks/modern/decks.db``
    and ``data/decks/commander/decks.db``.

    Any scraper/import script keeps the legacy behaviour when passed an explicit
    ``--sqlite <path>`` (one shared DB for every format); with no ``--sqlite``
    they default to the per-format files above.
"""
import os
from pathlib import Path

ENV_DATA_DIR = "MTG_DATA_DIR"
DECK_DB_NAME = "decks.db"

# this repo (mtg-scraper) sits next to the centralized mtg-db repo: .../mtg-db/data
_REPO_ROOT = Path(__file__).resolve().parents[2]
_SIBLING_DATA_DIR = _REPO_ROOT.parent / "mtg-db" / "data"

# Formats that don't map 1:1 onto a sub-folder: MTGDecks reports Duel Commander
# decks as "duel", but they are scraped from the Commander listing, so they are
# stored with the Commander decks.
FORMAT_ALIASES = {"duel": "commander"}


def data_root() -> Path | None:
    """The centralized data root: $MTG_DATA_DIR, else the sibling mtg-db/data dir."""
    root = os.environ.get(ENV_DATA_DIR)
    if root:
        return Path(root).expanduser()
    if _SIBLING_DATA_DIR.is_dir():
        return _SIBLING_DATA_DIR
    return None


def is_configured() -> bool:
    """True when a centralized data root is available (env var or sibling dir)."""
    return data_root() is not None


def format_folder(fmt: str) -> str:
    """Sub-folder name that stores decks requested/declared under ``fmt``."""
    return FORMAT_ALIASES.get(fmt, fmt)


def deck_db_dir(fmt: str) -> Path | None:
    """Directory holding a format's deck DB ($MTG_DATA_DIR/decks/<fmt>/), or None."""
    root = data_root()
    if root is None:
        return None
    return root / "decks" / format_folder(fmt)


def source_deck_db_dir(source: str, fmt: str) -> Path | None:
    """Directory holding a source+format's deck DB ($MTG_DATA_DIR/decks/<source>/<fmt>/).

    Unlike ``deck_db_dir`` this keeps each scraper's decks apart and normalizes the
    folder name the same way the tournament catalog does (commander/cEDH -> cedh,
    duel -> edh), so ``tournaments/mtgtop8/edh`` pairs with ``decks/mtgtop8/edh``.
    """
    root = data_root()
    if root is None:
        return None
    return root / "decks" / source / _catalog_folder(fmt)


def source_deck_db_path(source: str, fmt: str) -> Path | None:
    """Path of a source+format's deck DB ($MTG_DATA_DIR/decks/<source>/<fmt>/decks.db)."""
    folder = source_deck_db_dir(source, fmt)
    if folder is None:
        return None
    return folder / DECK_DB_NAME


def deck_db_path(fmt: str) -> Path | None:
    """Path of a format's deck DB file ($MTG_DATA_DIR/decks/<fmt>/decks.db), or None."""
    folder = deck_db_dir(fmt)
    if folder is None:
        return None
    return folder / DECK_DB_NAME


def tournament_db_path(source: str, fmt: str) -> Path | None:
    """Path of a source+format's tournament-catalog DB file ($MTG_DATA_DIR/tournaments/<source>/<fmt>/decks.db).

    The tournament catalog keeps the discovered/built tournament inventory separate
    from the live deck DB (which the mtg-builder reads). It holds the same schema, so
    tournaments can later be linked to decks scraped from each tournament's source.

    Catalog folder names are normalized (commander -> cedh, duel -> edh) so the two
    Commander channels live side by side:
        tournaments/<source>/modern/tournaments.db
        tournaments/<source>/cedh/tournaments.db
        tournaments/<source>/edh/tournaments.db
    """
    root = data_root()
    if root is None:
        return None
    folder = _catalog_folder(fmt)
    return root / "tournaments" / source / folder / "tournaments.db"


_ALIASES = {"commander": "cedh", "cEDH": "cedh", "duel": "edh"}


def _catalog_folder(fmt: str) -> str:
    return _ALIASES.get(fmt, fmt.lower())


def open_deck_dbs(formats: list[str], explicit: str | None = None) -> dict[str, object]:
    """Open (creating if needed) the SQLite deck DBs for a scrape run.

    Returns ``{fmt: sqlite3.Connection}``:
      - ``explicit`` is a path: one shared DB for every format (legacy behaviour),
      - ``explicit`` is ``"none"``: no DB at all (``{}``),
      - ``explicit`` is ``None``: one DB per format at
        ``data/decks/<fmt>/decks.db`` under the data root ($MTG_DATA_DIR, or the
        auto-detected sibling mtg-db/data).

    Raises ``RuntimeError`` when per-format mode is requested but no centralized
    data root can be found.
    """
    from mtg.deck.db import init_db

    explicit = None if explicit is None else str(explicit).strip()
    if explicit is not None and explicit.lower() == "none":
        return {}
    if explicit:
        path = Path(explicit).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = init_db(path)
        return {fmt: conn for fmt in formats}
    if not is_configured():
        raise RuntimeError(
            "No centralized deck-data root found. This repo expects a sibling "
            "mtg-db/data directory; if it lives elsewhere point MTG_DATA_DIR at it, "
            "e.g.:\n"
            "    export MTG_DATA_DIR=/path/to/mtg-db/data\n"
            "or pass --sqlite <path> for a single shared deck DB.")
    conns: dict[str, object] = {}
    for fmt in formats:
        path = deck_db_path(fmt)
        if path is None:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        conns[fmt] = init_db(path)
    return conns
