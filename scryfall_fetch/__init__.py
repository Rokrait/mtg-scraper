"""Scryfall bulk-data + card-image fetcher (mtg-scraper side).

Downloads Scryfall bulk archives, tag files and card images into the
centralized mtg-db data tree. It deliberately does **not** ingest anything:
mtg-db's ``mtg_artdb ingest`` / ``ingest-tags`` / ``ingest-precon`` read these
files and write the database.

Run it from the mtg-scraper repo root::

    python3 -m scryfall_fetch fetch-manifest
    python3 -m scryfall_fetch download-bulk --bulk default_cards --rate 8m
    python3 -m scryfall_fetch download --kind art,normal --workers 16
    python3 -m scryfall_fetch verify --kind art,normal
"""

__version__ = "0.1.0"
