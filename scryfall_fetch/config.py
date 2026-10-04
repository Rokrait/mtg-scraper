"""Paths and URLs for the Scryfall fetcher.

Everything is written into the centralized mtg-db data tree (``$MTG_DATA_DIR``
or the sibling ``../mtg-db/data``); mtg-db then ingests it. The fetcher does not
own the schema; the only migration it performs is a defensive
``ALTER TABLE printings ADD COLUMN normal_path`` so the ``printing`` image kind
can record per-printing full-card paths (mtg-db also adds this column).
"""

from __future__ import annotations

import os
from pathlib import Path

_HERE = Path(__file__).resolve()
# .../mtg-scraper/scryfall_fetch/config.py -> mtg-scraper, then the mtg root.
REPO_ROOT = _HERE.parents[1]
MTG_ROOT = _HERE.parents[2]
_SIBLING_DATA_DIR = MTG_ROOT / "mtg-db" / "data"


def data_dir() -> Path:
    """Centralized mtg-db data root: $MTG_DATA_DIR, else the sibling repo."""
    env = os.environ.get("MTG_DATA_DIR")
    if env:
        return Path(env).expanduser()
    return _SIBLING_DATA_DIR


DATA_DIR = data_dir()
# Base dir of downloaded Scryfall images (<IMAGES_DIR>/art, /normal).
IMAGES_DIR = Path(os.environ.get("MTG_ARTDB_IMAGES", str(DATA_DIR / "scryfall-images")))
# The art/printings DB whose artworks we fill with local image paths.
DB_PATH = Path(os.environ.get("MTG_ARTDB_DB", str(IMAGES_DIR / "artdb.sqlite")))
# Cached Scryfall bulk-data manifest.
MANIFEST_PATH = DATA_DIR / "bulk-manifest.json"

BULK_API_URL = "https://api.scryfall.com/bulk-data"

BULK_TYPES = (
    "unique_artwork",
    "default_cards",
    "all_cards",
    "oracle_tags",
    "art_tags",
)

USER_AGENT = "mtg-scraper/0.1 (local MTG data fetcher; +https://scryfall.com/docs/api)"
