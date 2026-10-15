"""SQLite store for Cardmarket offer scraping (the Shopping Wizard data).

One DB file holds every wanted card, every expansion product page and every
offer found on it, so the later optimisation step can ask "who sells this card,
for how much, and how many copies do they have" without touching the network.

Tables:
    cards     — one row per searched card name
    products  — one row per card/expansion Singles page (``products.url``)
    offers    — one row per offer on a product page: seller, seller country,
                seller reputation, condition, language, available copies and
                price.  Re-scraping a product replaces its offers.

The DB is keyed by the product URL, so a run is resumable: products already
scraped can be skipped and only new or refreshed pages are fetched.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    normalized_name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id INTEGER NOT NULL REFERENCES cards(id),
    card_name TEXT NOT NULL,
    expansion TEXT NOT NULL,
    url TEXT NOT NULL UNIQUE,
    offer_count INTEGER NOT NULL DEFAULT 0,
    scraped_at TEXT
);

CREATE TABLE IF NOT EXISTS offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    seller TEXT,
    seller_country TEXT,
    seller_reputation TEXT,
    condition TEXT,
    condition_text TEXT,
    language TEXT,
    quantity INTEGER,
    price_eur REAL,
    price_text TEXT
);

CREATE INDEX IF NOT EXISTS idx_products_card ON products(card_id);
CREATE INDEX IF NOT EXISTS idx_offers_product ON offers(product_id);
CREATE INDEX IF NOT EXISTS idx_offers_seller ON offers(seller);
"""


def connect(path: str | Path) -> sqlite3.Connection:
    """Open (creating if needed) the offers DB and ensure the schema exists."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def upsert_card(conn: sqlite3.Connection, name: str, normalized_name: str) -> int:
    """Insert the card if new and return its id."""
    conn.execute(
        "INSERT INTO cards(name, normalized_name) VALUES(?, ?) "
        "ON CONFLICT(name) DO UPDATE SET normalized_name=excluded.normalized_name",
        (name, normalized_name))
    row = conn.execute("SELECT id FROM cards WHERE name = ?", (name,)).fetchone()
    return int(row["id"])


def product_scraped(conn: sqlite3.Connection, url: str) -> bool:
    """True if the product page already has stored offers."""
    row = conn.execute("SELECT scraped_at FROM products WHERE url = ?", (url,)).fetchone()
    return row is not None and row["scraped_at"] is not None


def save_offers(
        conn: sqlite3.Connection,
        *,
        card_id: int,
        card_name: str,
        expansion: str,
        url: str,
        offers) -> tuple[int, int]:
    """Replace a product's offers and return ``(product_id, offer_count)``."""
    row = conn.execute("SELECT id FROM products WHERE url = ?", (url,)).fetchone()
    if row is not None:
        product_id = int(row["id"])
        conn.execute("DELETE FROM offers WHERE product_id = ?", (product_id,))
        conn.execute(
            "UPDATE products SET card_id = ?, card_name = ?, expansion = ? WHERE id = ?",
            (card_id, card_name, expansion, product_id))
    else:
        cursor = conn.execute(
            "INSERT INTO products(card_id, card_name, expansion, url) VALUES(?, ?, ?, ?)",
            (card_id, card_name, expansion, url))
        product_id = int(cursor.lastrowid)

    conn.executemany(
        "INSERT INTO offers(product_id, seller, seller_country, seller_reputation, "
        "condition, condition_text, language, quantity, price_eur, price_text) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(
            product_id, offer.seller, offer.seller_country, offer.seller_reputation,
            offer.condition, offer.condition_text, offer.language, offer.quantity,
            offer.price_eur, offer.price_text,
        ) for offer in offers])
    conn.execute(
        "UPDATE products SET offer_count = ?, scraped_at = ? WHERE id = ?",
        (len(offers), _now(), product_id))
    conn.commit()
    return product_id, len(offers)


def stats(conn: sqlite3.Connection) -> dict:
    """Return row counts plus the cheapest offer per card, for a quick summary."""
    cards = conn.execute("SELECT COUNT(*) AS n FROM cards").fetchone()["n"]
    products = conn.execute("SELECT COUNT(*) AS n FROM products").fetchone()["n"]
    offers = conn.execute("SELECT COUNT(*) AS n FROM offers").fetchone()["n"]
    sellers = conn.execute("SELECT COUNT(DISTINCT seller) AS n FROM offers").fetchone()["n"]
    return {
        "cards": cards,
        "products": products,
        "offers": offers,
        "sellers": sellers,
    }


__all__ = [
    "SCHEMA",
    "connect",
    "product_scraped",
    "save_offers",
    "stats",
    "upsert_card",
]
