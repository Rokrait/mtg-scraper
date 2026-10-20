"""SQLite store for Cardmarket offer scraping (the Shopping Wizard data).

One DB file holds every wanted card, every expansion product page and every
offer found on it, so the later optimisation step can ask "who sells this card,
for how much, and how many copies do they have" without touching the network.

Tables:
    cards     — one row per searched card name
    products  — one row per card/expansion Singles page (``products.url``);
                ``listed`` is 0 once the card's latest search no longer
                shows the page (sold out everywhere, or a wrong old match),
                so searching by name ignores its last offers
    card_links — ``/Cards/<card>`` wants links (any printing) and the card
                they name, so the wizard can read a links file offline
    offers    — one row per offer seen on a product page: Cardmarket article
                id, seller, seller country, seller reputation, condition,
                language, available copies, price and when it was scraped.
                Re-scraping a product adds a new snapshot and keeps the old
                ones, so price and stock history stays queryable.
    seller_status — per seller, whether the logged-in buyer can buy from them
                (``buyable`` 0 when Cardmarket greys out the cart button:
                the seller does not ship to the buyer's country or is
                blacklisted), from the latest page that showed the seller
    current_offers (view) — only each product's latest snapshot, i.e. what
                is buyable now; the Shopping Wizard reads this.
    shipping_quotes — one row per shipment seen in a real Cardmarket shopping
                cart: seller, seller country, article count, articles value and
                the shipping Cardmarket charged.  These feed the per-country
                shipping estimates of the Shopping Wizard.
    cart_runs — one row per ``cardmarket_cart.py`` fill: the list, the plan
                it filled (JSON, so the plan history survives ``just plan``
                overwriting the file), planned vs real totals, the copies the
                cart is missing or has too many against the list
                (``list_problems``) and the plan lines that could not be added
                (``fill_problems``)
    cart_run_shipments — every shipment of the cart after that fill: what
                the plan expected from the seller (goods, shipping, tracked)
                next to what Cardmarket charged and which methods it offered
    cart_run_lines — every article in the cart after that fill (seller,
                card, printing, copies, price)

The DB is keyed by the product URL, so a run is resumable: products scraped
recently can be skipped and only new or stale pages are fetched.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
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
    scraped_at TEXT,
    listed INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS card_links (
    url TEXT PRIMARY KEY,
    card_id INTEGER NOT NULL REFERENCES cards(id)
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
    price_text TEXT,
    article_id INTEGER,
    scraped_at TEXT,
    buyable INTEGER
);

CREATE TABLE IF NOT EXISTS seller_status (
    seller TEXT PRIMARY KEY,
    buyable INTEGER NOT NULL,
    checked_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shipping_quotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    observed_at TEXT NOT NULL,
    seller TEXT NOT NULL,
    seller_country TEXT,
    article_count INTEGER NOT NULL,
    articles_value_eur REAL NOT NULL,
    shipping_eur REAL NOT NULL,
    shipping_method TEXT,
    source TEXT,
    shipping_options TEXT
);

CREATE TABLE IF NOT EXISTS cart_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    source TEXT,
    list_path TEXT,
    list_text TEXT,
    plan_json TEXT,
    excluded_sellers TEXT,
    planned_goods_eur REAL,
    planned_shipping_eur REAL,
    planned_total_eur REAL,
    goods_eur REAL NOT NULL,
    shipping_eur REAL NOT NULL,
    total_eur REAL NOT NULL,
    seller_count INTEGER NOT NULL,
    article_count INTEGER NOT NULL,
    missing_copies INTEGER,
    extra_copies INTEGER,
    list_problems TEXT,
    fill_problems TEXT
);

CREATE TABLE IF NOT EXISTS cart_run_shipments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES cart_runs(id) ON DELETE CASCADE,
    seller TEXT NOT NULL,
    seller_country TEXT,
    article_count INTEGER NOT NULL,
    articles_value_eur REAL NOT NULL,
    shipping_eur REAL NOT NULL,
    shipping_method TEXT,
    shipping_options TEXT,
    planned_goods_eur REAL,
    planned_shipping_eur REAL,
    planned_tracked INTEGER
);

CREATE TABLE IF NOT EXISTS cart_run_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES cart_runs(id) ON DELETE CASCADE,
    seller TEXT NOT NULL,
    article_id INTEGER,
    card TEXT,
    expansion TEXT,
    url TEXT,
    amount INTEGER NOT NULL,
    price_eur REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_products_card ON products(card_id);
CREATE INDEX IF NOT EXISTS idx_offers_product ON offers(product_id);
CREATE INDEX IF NOT EXISTS idx_offers_seller ON offers(seller);
CREATE INDEX IF NOT EXISTS idx_offers_product_time ON offers(product_id, scraped_at);
CREATE INDEX IF NOT EXISTS idx_shipping_quotes_country ON shipping_quotes(seller_country);
CREATE INDEX IF NOT EXISTS idx_cart_runs_source ON cart_runs(source);
CREATE INDEX IF NOT EXISTS idx_cart_run_shipments_run ON cart_run_shipments(run_id);
CREATE INDEX IF NOT EXISTS idx_cart_run_lines_run ON cart_run_lines(run_id);

CREATE VIEW IF NOT EXISTS current_offers AS
    SELECT o.* FROM offers o JOIN products p ON p.id = o.product_id
    WHERE o.scraped_at = p.scraped_at;
"""

# Columns added after the first release; ``connect`` adds them to older DBs.
_MIGRATIONS = (
    ("offers", "article_id", "INTEGER"),
    ("offers", "scraped_at", "TEXT"),
    ("products", "listed", "INTEGER NOT NULL DEFAULT 1"),
    ("offers", "buyable", "INTEGER"),
    ("shipping_quotes", "shipping_options", "TEXT"),
    ("cart_runs", "missing_copies", "INTEGER"),
    ("cart_runs", "extra_copies", "INTEGER"),
    ("cart_runs", "list_problems", "TEXT"),
    ("cart_runs", "fill_problems", "TEXT"),
)


def connect(path: str | Path) -> sqlite3.Connection:
    """Open (creating if needed) the offers DB and ensure the schema exists."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    for table, column, kind in _MIGRATIONS:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()
        if exists and column not in {
                row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    conn.executescript(SCHEMA)
    # offers stored before snapshots existed belong to their product's scrape
    conn.execute(
        "UPDATE offers SET scraped_at = "
        "(SELECT scraped_at FROM products WHERE products.id = offers.product_id) "
        "WHERE scraped_at IS NULL")
    conn.commit()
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


def _fresh(scraped_at: str | None, max_age: timedelta | None) -> bool:
    if scraped_at is None:
        return False
    if max_age is None:
        return True
    return datetime.fromisoformat(scraped_at) >= datetime.now(timezone.utc) - max_age


def product_scraped(
        conn: sqlite3.Connection, url: str, *, max_age: timedelta | None = None) -> bool:
    """True if the product page was scraped (within ``max_age`` when given)."""
    row = conn.execute("SELECT scraped_at FROM products WHERE url = ?", (url,)).fetchone()
    return row is not None and _fresh(row["scraped_at"], max_age)


def card_scraped(
        conn: sqlite3.Connection, normalized_name: str, *,
        max_age: timedelta | None = None) -> bool:
    """True if the card has listed products, all scraped (within ``max_age``)."""
    rows = conn.execute(
        "SELECT p.scraped_at FROM products p JOIN cards c ON c.id = p.card_id "
        "WHERE c.normalized_name = ? AND p.listed = 1", (normalized_name,)).fetchall()
    return bool(rows) and all(_fresh(row["scraped_at"], max_age) for row in rows)


def product_has_buyable_offers(conn: sqlite3.Connection, url: str) -> bool:
    """True when the product's latest snapshot has a priced, buyable offer."""
    row = conn.execute(
        "SELECT 1 FROM current_offers o JOIN products p ON p.id = o.product_id "
        "WHERE p.url = ? AND o.price_eur IS NOT NULL AND o.seller IS NOT NULL "
        "AND (o.buyable IS NULL OR o.buyable = 1) LIMIT 1", (url,)).fetchone()
    return row is not None


def card_has_buyable_offers(conn: sqlite3.Connection, normalized_name: str) -> bool:
    """True when a listed product of the card has a priced, buyable offer."""
    row = conn.execute(
        "SELECT 1 FROM current_offers o JOIN products p ON p.id = o.product_id "
        "JOIN cards c ON c.id = p.card_id "
        "WHERE c.normalized_name = ? AND p.listed = 1 "
        "AND o.price_eur IS NOT NULL AND o.seller IS NOT NULL "
        "AND (o.buyable IS NULL OR o.buyable = 1) LIMIT 1", (normalized_name,)).fetchone()
    return row is not None


def mark_listed(conn: sqlite3.Connection, card_id: int, urls) -> int:
    """Record a card's search result: its other products become unlisted.

    Returns how many of the card's stored products the search no longer lists.
    """
    urls = list(urls)
    placeholders = ",".join("?" * len(urls)) or "NULL"
    conn.execute(
        f"UPDATE products SET listed = (url IN ({placeholders})) WHERE card_id = ?",
        (*urls, card_id))
    conn.commit()
    return conn.execute(
        "SELECT COUNT(*) AS n FROM products WHERE card_id = ? AND listed = 0",
        (card_id,)).fetchone()["n"]


def cheapest_products(
        conn: sqlite3.Connection, normalized_name: str, top: int,
        *, languages=("English",)) -> list[str]:
    """URLs of the card's ``top`` listed products with the cheapest buyable offer.

    Ranked by the lowest current price in ``languages`` (``None``: any);
    products without such an offer rank last.  Used to rescrape only the
    printings that can matter instead of every expansion.
    """
    language_clause, params = "", [normalized_name]
    if languages is not None:
        languages = list(languages)
        language_clause = f"AND o.language IN ({','.join('?' * len(languages))})"
        params = [*languages, normalized_name]
    rows = conn.execute(
        f"""SELECT p.url AS url, MIN(o.price_eur) AS price
            FROM products p JOIN cards c ON c.id = p.card_id
            LEFT JOIN current_offers o ON o.product_id = p.id
                 AND o.price_eur IS NOT NULL AND (o.buyable IS NULL OR o.buyable = 1)
                 {language_clause}
            WHERE c.normalized_name = ? AND p.listed = 1
            GROUP BY p.id
            ORDER BY price IS NULL, price, p.url""", params).fetchall()
    return [row["url"] for row in rows[:top]]


def product_card(conn: sqlite3.Connection, url: str) -> int | None:
    """The card id a stored product belongs to, or ``None``."""
    row = conn.execute("SELECT card_id FROM products WHERE url = ?", (url,)).fetchone()
    return None if row is None else int(row["card_id"])


def save_card_link(conn: sqlite3.Connection, url: str, card_id: int) -> None:
    """Remember which card a ``/Cards/`` wants link names."""
    conn.execute(
        "INSERT INTO card_links(url, card_id) VALUES(?, ?) "
        "ON CONFLICT(url) DO UPDATE SET card_id = excluded.card_id", (url, card_id))
    conn.commit()


def card_link_names(conn: sqlite3.Connection) -> dict[str, tuple[str, str]]:
    """``{url: (card name, normalized name)}`` for every stored ``/Cards/`` link."""
    return {
        row["url"]: (row["name"], row["normalized_name"])
        for row in conn.execute(
            "SELECT l.url AS url, c.name AS name, c.normalized_name AS normalized_name "
            "FROM card_links l JOIN cards c ON c.id = l.card_id")
    }


def save_offers(
        conn: sqlite3.Connection,
        *,
        card_id: int,
        card_name: str,
        expansion: str,
        url: str,
        offers) -> tuple[int, int]:
    """Add a new snapshot of a product's offers; returns ``(product_id, offer_count)``.

    Earlier snapshots are kept for price history; the product's ``scraped_at``
    moves to this snapshot, which makes it the one ``current_offers`` shows.
    """
    scraped_at = _now()
    row = conn.execute("SELECT id FROM products WHERE url = ?", (url,)).fetchone()
    if row is not None:
        product_id = int(row["id"])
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
        "condition, condition_text, language, quantity, price_eur, price_text, article_id, "
        "scraped_at, buyable) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(
            product_id, offer.seller, offer.seller_country, offer.seller_reputation,
            offer.condition, offer.condition_text, offer.language, offer.quantity,
            offer.price_eur, offer.price_text, offer.article_id, scraped_at,
            _flag(getattr(offer, "buyable", None)),
        ) for offer in offers])
    save_seller_status(conn, {
        offer.seller: offer.buyable for offer in offers
        if offer.seller and getattr(offer, "buyable", None) is not None}, commit=False)
    conn.execute(
        "UPDATE products SET offer_count = ?, scraped_at = ? WHERE id = ?",
        (len(offers), scraped_at, product_id))
    conn.commit()
    return product_id, len(offers)


def _flag(value: bool | None) -> int | None:
    return None if value is None else int(bool(value))


def save_seller_status(
        conn: sqlite3.Connection, statuses: dict[str, bool], *, commit: bool = True) -> int:
    """Record whether each seller can be bought from (latest observation wins)."""
    checked_at = _now()
    conn.executemany(
        "INSERT INTO seller_status(seller, buyable, checked_at) VALUES(?, ?, ?) "
        "ON CONFLICT(seller) DO UPDATE SET buyable = excluded.buyable, "
        "checked_at = excluded.checked_at",
        [(seller, int(bool(buyable)), checked_at) for seller, buyable in statuses.items()])
    if commit:
        conn.commit()
    return len(statuses)


def unbuyable_sellers(conn: sqlite3.Connection) -> set[str]:
    """Sellers whose cart button was greyed out the last time we saw them."""
    return {row["seller"] for row in conn.execute(
        "SELECT seller FROM seller_status WHERE buyable = 0")}


def save_shipping_quotes(
        conn: sqlite3.Connection, quotes, *, source: str | None = None,
        skip_unchanged: bool = False) -> int:
    """Store shipments read from a Cardmarket shopping cart; returns how many.

    Each quote needs ``seller``, ``seller_country``, ``article_count``,
    ``articles_value_eur``, ``shipping_eur`` and ``shipping_method``.  With
    ``skip_unchanged`` a shipment equal to the seller's latest stored quote
    (same articles, value and shipping) is not stored again, so reading a cart
    twice does not count it twice in the estimates.
    """
    if skip_unchanged:
        latest = {
            row["seller"]: row for row in conn.execute(
                "SELECT seller, article_count, articles_value_eur, shipping_eur "
                "FROM shipping_quotes ORDER BY observed_at, id")}
        quotes = [
            quote for quote in quotes
            if quote.seller not in latest
            or latest[quote.seller]["article_count"] != quote.article_count
            or abs(latest[quote.seller]["articles_value_eur"] - quote.articles_value_eur) > 0.005
            or abs(latest[quote.seller]["shipping_eur"] - quote.shipping_eur) > 0.005]
    observed_at = _now()
    rows = [(
        observed_at, quote.seller, quote.seller_country, quote.article_count,
        quote.articles_value_eur, quote.shipping_eur, quote.shipping_method, source,
        json.dumps(list(getattr(quote, "shipping_options", ()) or ()), ensure_ascii=False),
    ) for quote in quotes]
    conn.executemany(
        "INSERT INTO shipping_quotes(observed_at, seller, seller_country, article_count, "
        "articles_value_eur, shipping_eur, shipping_method, source, shipping_options) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    return len(rows)


def _tracked(method: str | None) -> bool:
    return "track" in (method or "").casefold()


def shipping_estimates(
        conn: sqlite3.Connection, *, min_quotes: int = 1,
        tracked_from: float = 25.0) -> dict[str, dict]:
    """Per seller country: the letter price (``base``) and the tracked price.

    ``base`` is the median of the untracked (letter) quotes: letter prices are
    Cardmarket tariffs that barely move with the article count (a fitted
    per-article slope was mostly noise), so one quote already tells a lot and
    ``per_article`` stays 0.  ``tracked`` is the
    median over quotes of the cheapest tracked method Cardmarket offered (or
    charged), i.e. what an order above the untracked value limit (~25 EUR)
    costs.  ``tracked_only_share`` is the share of the country's carts below
    ``tracked_from`` that still went tracked (the seller offered no letter;
    common for Austria).  Countries with fewer than ``min_quotes`` letter
    quotes are left out, so callers fall back to their defaults.  Returns
    ``letter_steps`` is the letter price by copies, ``((from copies,
    price), ...)``: the median letter per article count, made non-decreasing
    (a heavier letter never costs less) and kept where the price changes —
    Germany's 1.25 EUR letter becomes 1.40 EUR from the 5th copy.
    Returns ``{country: {"base", "per_article", "tracked",
    "tracked_only_share", "letter_steps", "quotes", "mean_shipping",
    "mean_articles"}}``.
    """
    by_country: dict[str, list[tuple[int, float]]] = {}
    tracked_by_country: dict[str, list[float]] = {}
    # country -> [carts below the untracked limit, of those shipped tracked]
    small: dict[str, list[int]] = {}
    for row in conn.execute(
            "SELECT seller_country, article_count, articles_value_eur, shipping_eur, "
            "shipping_method, shipping_options FROM shipping_quotes "
            "WHERE seller_country IS NOT NULL"):
        country = row["seller_country"]
        if row["articles_value_eur"] < tracked_from:
            counts = small.setdefault(country, [0, 0])
            counts[0] += 1
            counts[1] += int(_tracked(row["shipping_method"]))
        tracked = [price for name, price in json.loads(row["shipping_options"] or "[]")
                   if _tracked(name)]
        if _tracked(row["shipping_method"]):
            tracked.append(row["shipping_eur"])
        else:
            by_country.setdefault(country, []).append(
                (row["article_count"], row["shipping_eur"]))
        if tracked:
            tracked_by_country.setdefault(country, []).append(min(tracked))

    estimates: dict[str, dict] = {}
    for country, points in by_country.items():
        if len(points) < min_quotes:
            continue
        n = len(points)
        letters = sorted(y for _, y in points)
        tracked = sorted(tracked_by_country.get(country, ()))
        below, tracked_only = small.get(country, (0, 0))
        estimates[country] = {
            "base": letters[n // 2],
            "per_article": 0.0,
            "tracked": tracked[len(tracked) // 2] if tracked else None,
            "tracked_only_share": round(tracked_only / below, 4) if below else 0.0,
            "letter_steps": _letter_steps(points),
            "quotes": n,
            "mean_shipping": round(sum(letters) / n, 4),
            "mean_articles": round(sum(x for x, _ in points) / n, 2),
        }
    return estimates


def _letter_steps(points: list[tuple[int, float]]) -> tuple[tuple[int, float], ...]:
    """``(article count, letter price)`` quotes -> non-decreasing price steps."""
    by_count: dict[int, list[float]] = {}
    for count, price in points:
        by_count.setdefault(count, []).append(price)
    steps: list[tuple[int, float]] = []
    for count in sorted(by_count):
        prices = sorted(by_count[count])
        price = max(prices[len(prices) // 2], steps[-1][1] if steps else 0.0)
        if not steps or price > steps[-1][1] + 1e-9:
            steps.append((count if steps else 1, price))
    return tuple(steps)


def seller_shipping_quotes(
        conn: sqlite3.Connection, *, tracked_from: float = 25.0) -> dict[str, float]:
    """Sellers that ship tracked even below the untracked limit: ``{seller: price}``.

    Taken from each seller's latest cart quote whose articles stayed under
    ``tracked_from`` but still went tracked, i.e. the seller offers no letter.
    """
    tracked_only: dict[str, float] = {}
    for row in conn.execute(
            "SELECT seller, shipping_eur, shipping_method, articles_value_eur "
            "FROM shipping_quotes ORDER BY observed_at"):
        if row["articles_value_eur"] >= tracked_from:
            continue
        if _tracked(row["shipping_method"]):
            tracked_only[row["seller"]] = row["shipping_eur"]
        else:
            tracked_only.pop(row["seller"], None)
    return tracked_only


def save_cart_run(
        conn: sqlite3.Connection, *, shipments, lines=(), plan: dict | None = None,
        source: str | None = None, list_path: str | None = None,
        list_text: str | None = None, excluded_sellers=(),
        list_problems: list[dict] | None = None,
        fill_problems: list[dict] | None = None) -> int:
    """Store the whole cart after a fill, next to the plan it came from.

    ``shipments`` are the cart's shipments (``CartShipment``-like), ``lines``
    its articles (``CartLine``-like).  Each shipment gets the plan's goods,
    shipping and tracked flag for that seller (``NULL`` when the seller was
    not in the plan, e.g. already in the cart from another list).
    ``list_problems`` (see ``cardmarket_cart.check_list``; ``None``: not
    checked) gives ``missing_copies`` / ``extra_copies``.  Returns the new run
    id.
    """
    planned = {order["seller"]: order for order in (plan or {}).get("sellers", ())}
    goods = round(sum(shipment.articles_value_eur for shipment in shipments), 2)
    shipping = round(sum(shipment.shipping_eur for shipment in shipments), 2)
    cursor = conn.execute(
        "INSERT INTO cart_runs(created_at, source, list_path, list_text, plan_json, "
        "excluded_sellers, planned_goods_eur, planned_shipping_eur, planned_total_eur, "
        "goods_eur, shipping_eur, total_eur, seller_count, article_count, "
        "missing_copies, extra_copies, list_problems, fill_problems) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (_now(), source, list_path, list_text,
         json.dumps(plan, ensure_ascii=False) if plan is not None else None,
         json.dumps(sorted(excluded_sellers), ensure_ascii=False),
         (plan or {}).get("goods_total_eur"), (plan or {}).get("shipping_total_eur"),
         (plan or {}).get("grand_total_eur"), goods, shipping, round(goods + shipping, 2),
         len(shipments), sum(shipment.article_count for shipment in shipments),
         None if list_problems is None else sum(
             max(p["wanted"] - p["in_cart"], 0) for p in list_problems),
         None if list_problems is None else sum(
             max(p["in_cart"] - p["wanted"], 0) for p in list_problems),
         None if list_problems is None else json.dumps(list_problems, ensure_ascii=False),
         json.dumps(fill_problems or [], ensure_ascii=False)))
    run_id = int(cursor.lastrowid)
    conn.executemany(
        "INSERT INTO cart_run_shipments(run_id, seller, seller_country, article_count, "
        "articles_value_eur, shipping_eur, shipping_method, shipping_options, "
        "planned_goods_eur, planned_shipping_eur, planned_tracked) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(run_id, shipment.seller, shipment.seller_country, shipment.article_count,
          shipment.articles_value_eur, shipment.shipping_eur, shipment.shipping_method,
          json.dumps(list(getattr(shipment, "shipping_options", ()) or ()), ensure_ascii=False),
          planned[shipment.seller]["goods_total_eur"] if shipment.seller in planned else None,
          planned[shipment.seller]["shipping_eur"] if shipment.seller in planned else None,
          _flag(planned[shipment.seller].get("tracked")) if shipment.seller in planned else None)
         for shipment in shipments])
    conn.executemany(
        "INSERT INTO cart_run_lines(run_id, seller, article_id, card, expansion, url, "
        "amount, price_eur) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
        [(run_id, line.seller, line.article_id, line.card, line.expansion, line.url,
          line.amount, line.price) for line in lines])
    conn.commit()
    return run_id


def cart_runs(conn: sqlite3.Connection, *, source: str | None = None,
              limit: int | None = None) -> list[dict]:
    """Stored cart runs, newest first (only ``source``'s when given)."""
    where, params = ("WHERE source = ?", [source]) if source else ("", [])
    if limit:
        params.append(limit)
    return [dict(row) for row in conn.execute(
        "SELECT id, created_at, source, list_path, excluded_sellers, planned_goods_eur, "
        "planned_shipping_eur, planned_total_eur, goods_eur, shipping_eur, total_eur, "
        f"seller_count, article_count, missing_copies, extra_copies "
        f"FROM cart_runs {where} ORDER BY id DESC"
        + (" LIMIT ?" if limit else ""), params)]


def cart_run(conn: sqlite3.Connection, run_id: int) -> dict | None:
    """One cart run with its ``shipments`` and ``lines``, or ``None``."""
    row = conn.execute("SELECT * FROM cart_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        return None
    run = dict(row)
    run["shipments"] = [dict(r) for r in conn.execute(
        "SELECT * FROM cart_run_shipments WHERE run_id = ? ORDER BY id", (run_id,))]
    run["lines"] = [dict(r) for r in conn.execute(
        "SELECT * FROM cart_run_lines WHERE run_id = ? ORDER BY seller, id", (run_id,))]
    return run


def shipping_history(conn: sqlite3.Connection, *, tracked_from: float = 25.0) -> dict:
    """What every seller and country charged in the stored carts.

    Reads ``shipping_quotes`` (all carts ever read).  Per country and per
    seller: how many shipments, how many of those below ``tracked_from`` had
    **no letter option** (tracked only), the letter and tracked prices seen and
    the article values they were seen at.  Returns ``{"countries": {...},
    "sellers": {...}}``, each ``{name: {"country", "shipments",
    "tracked_only", "letter", "tracked", "values"}}`` with price lists sorted.
    """
    countries: dict[str, dict] = {}
    sellers: dict[str, dict] = {}
    for row in conn.execute(
            "SELECT seller, seller_country, articles_value_eur, shipping_eur, "
            "shipping_method, shipping_options FROM shipping_quotes ORDER BY observed_at, id"):
        options = json.loads(row["shipping_options"] or "[]") or [
            [row["shipping_method"], row["shipping_eur"]]]
        letters = [price for name, price in options if not _tracked(name)]
        tracked = [price for name, price in options if _tracked(name)]
        below = row["articles_value_eur"] < tracked_from
        for key, bucket in ((row["seller_country"] or "?", countries), (row["seller"], sellers)):
            entry = bucket.setdefault(key, {
                "country": row["seller_country"], "shipments": 0, "tracked_only": 0,
                "letter": [], "tracked": [], "values": []})
            entry["shipments"] += 1
            entry["tracked_only"] += int(below and not letters)
            if letters:
                entry["letter"].append(min(letters))
            if tracked:
                entry["tracked"].append(min(tracked))
            entry["values"].append(row["articles_value_eur"])
    for bucket in (countries, sellers):
        for entry in bucket.values():
            for key in ("letter", "tracked", "values"):
                entry[key].sort()
    return {"countries": countries, "sellers": sellers}


def quoted_sellers(conn: sqlite3.Connection) -> set[str]:
    """Sellers with at least one stored cart quote (their own shipping is known)."""
    return {row["seller"] for row in conn.execute("SELECT DISTINCT seller FROM shipping_quotes")}


def seller_countries(conn: sqlite3.Connection) -> dict[str, str]:
    """Map each seller in the offers table to its country."""
    return {
        row["seller"]: row["seller_country"]
        for row in conn.execute(
            "SELECT seller, MAX(seller_country) AS seller_country FROM offers "
            "WHERE seller IS NOT NULL AND seller_country IS NOT NULL GROUP BY seller")
    }


def price_history(conn: sqlite3.Connection, normalized_name: str) -> list[dict]:
    """Per scrape and expansion of a card: cheapest price, offers and copies.

    One row per ``(scraped_at, expansion)`` snapshot, oldest first — the raw
    material for price and stock trends.
    """
    rows = conn.execute(
        """SELECT o.scraped_at AS scraped_at, p.expansion AS expansion,
                  MIN(o.price_eur) AS min_price, COUNT(*) AS offers,
                  SUM(COALESCE(o.quantity, 1)) AS copies
           FROM offers o
           JOIN products p ON p.id = o.product_id
           JOIN cards c ON c.id = p.card_id
           WHERE c.normalized_name = ?
           GROUP BY o.scraped_at, p.expansion
           ORDER BY o.scraped_at, p.expansion""", (normalized_name,))
    return [dict(row) for row in rows]


def stats(conn: sqlite3.Connection) -> dict:
    """Row counts: current (latest-snapshot) offers plus every stored snapshot row."""
    cards = conn.execute("SELECT COUNT(*) AS n FROM cards").fetchone()["n"]
    products = conn.execute("SELECT COUNT(*) AS n FROM products").fetchone()["n"]
    offers = conn.execute("SELECT COUNT(*) AS n FROM current_offers").fetchone()["n"]
    sellers = conn.execute(
        "SELECT COUNT(DISTINCT seller) AS n FROM current_offers").fetchone()["n"]
    history = conn.execute("SELECT COUNT(*) AS n FROM offers").fetchone()["n"]
    return {
        "cards": cards,
        "products": products,
        "offers": offers,
        "sellers": sellers,
        "offer_history": history,
    }


__all__ = [
    "SCHEMA",
    "card_link_names",
    "card_scraped",
    "cart_run",
    "cart_runs",
    "cheapest_products",
    "connect",
    "card_has_buyable_offers",
    "mark_listed",
    "product_card",
    "product_has_buyable_offers",
    "quoted_sellers",
    "save_card_link",
    "save_cart_run",
    "price_history",
    "product_scraped",
    "save_offers",
    "save_seller_status",
    "save_shipping_quotes",
    "seller_countries",
    "seller_shipping_quotes",
    "shipping_estimates",
    "shipping_history",
    "stats",
    "unbuyable_sellers",
    "upsert_card",
]
