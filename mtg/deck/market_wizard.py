"""Cardmarket Shopping Wizard: pick the cheapest set of sellers for a wants list.

Given a wants list (``qty name``) and the offers DB built by
``scripts/scrape_cardmarket_offers.py``, this decides which seller to buy each
card from so the **total** end price is minimal:

    total = sum(card price x quantity) + shipping x (number of distinct sellers)

Every seller is assumed to charge a flat average shipping fee (default 3 EUR),
charged once per seller regardless of how many cards are bought there.  That
couples otherwise independent per-card choices: buying a card from its cheapest
seller is not always optimal, because adding yet another seller costs 3 EUR.

The problem is the fixed-charge transportation problem (NP-hard), so we solve it
with a fast heuristic:

1. start from the "cheapest offer per card" solution (ignores shipping, so it
   usually uses too many sellers);
2. improve it by local search: repeatedly try removing a used seller (its cards
   fall back to the next cheapest seller) or adding a candidate seller, keeping
   any change that lowers the grand total, until no single change helps.

Because the seller set is fixed while evaluating a candidate, the per-card
purchase is separable and exact: for each card we simply take the cheapest
offers among the chosen sellers, splitting across sellers/expansions when that
is cheaper, respecting each offer's available copies.
"""

from __future__ import annotations

import logging
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from mtg.deck.scrapers.cardmarket_user_offers import normalize_card_name, parse_wants

_log = logging.getLogger(__name__)

DEFAULT_SHIPPING = 3.0


@dataclass(frozen=True)
class OfferView:
    """One buyable offer: a seller's price and available copies for a card."""

    seller: str
    price: float
    quantity: int
    expansion: str | None = None
    url: str | None = None


@dataclass
class Purchase:
    card: str
    seller: str
    quantity: int
    unit_price: float
    expansion: str | None = None
    url: str | None = None

    @property
    def cost(self) -> float:
        return self.quantity * self.unit_price


@dataclass
class SellerOrder:
    seller: str
    items: list[Purchase] = field(default_factory=list)
    goods_total: float = 0.0
    shipping: float = 0.0

    @property
    def total(self) -> float:
        return self.goods_total + self.shipping


@dataclass
class Plan:
    sellers: list[SellerOrder]
    goods_total: float
    shipping_total: float
    grand_total: float
    uncovered: dict[str, int] = field(default_factory=dict)


def load_demand(wants_text: str) -> tuple[dict[str, int], dict[str, str]]:
    """Return ``({normalized_name: quantity}, {normalized_name: display_name})``."""
    demand: dict[str, int] = {}
    names: dict[str, str] = {}
    for wanted in parse_wants(wants_text):
        key = normalize_card_name(wanted.name)
        if not key:
            continue
        demand[key] = demand.get(key, 0) + wanted.quantity
        names.setdefault(key, wanted.name)
    return demand, names


def load_offers(
        conn: sqlite3.Connection,
        normalized_names: Iterable[str]) -> dict[str, list[OfferView]]:
    """Group every buyable offer in the DB by the card's normalized name."""
    names = list(normalized_names)
    if not names:
        return {}
    placeholders = ",".join("?" * len(names))
    rows = conn.execute(
        f"""SELECT c.normalized_name AS key, o.seller AS seller, o.price_eur AS price,
                   o.quantity AS quantity, p.expansion AS expansion, p.url AS url
            FROM offers o
            JOIN products p ON p.id = o.product_id
            JOIN cards c ON c.id = p.card_id
            WHERE o.price_eur IS NOT NULL AND o.seller IS NOT NULL
              AND c.normalized_name IN ({placeholders})""",
        tuple(names))
    offers: dict[str, list[OfferView]] = {name: [] for name in names}
    for row in rows:
        offers[row["key"]].append(OfferView(
            seller=row["seller"], price=row["price"], quantity=row["quantity"] or 1,
            expansion=row["expansion"], url=row["url"]))
    for card in offers:
        offers[card].sort(key=lambda offer: offer.price)
    return offers


class ShoppingWizard:
    """Minimise goods + flat per-seller shipping for a wants list."""

    def __init__(
            self,
            demand: dict[str, int],
            offers: dict[str, list[OfferView]],
            names: dict[str, str] | None = None,
            *,
            shipping: float = DEFAULT_SHIPPING,
            top_candidates: int = 10,
            anchor_min_cards: int = 5,
            max_anchors: int = 300,
            max_passes: int = 60) -> None:
        self.names = names or {}
        self.demand = {card: qty for card, qty in demand.items() if qty > 0}
        self.offers = {
            card: sorted(items, key=lambda offer: offer.price)
            for card, items in offers.items()
        }
        self.shipping = shipping
        self.top_candidates = top_candidates
        self.anchor_min_cards = anchor_min_cards
        self.max_anchors = max_anchors
        self.max_passes = max_passes
        self.cards = sorted(self.demand)
        # Large enough that an uncovered copy is never worth its price saving.
        self._penalty = 1_000.0
        self._candidate_cache: set[str] | None = None

    # -- evaluation -----------------------------------------------------------
    def _best_buy(self, card: str, sellers: set[str]) -> tuple[float, int]:
        """Cheapest way to buy ``demand[card]`` copies from ``sellers``.

        Returns ``(cost, shortfall)`` where a positive shortfall means the
        sellers cannot supply enough copies.
        """
        need = self.demand[card]
        cost = 0.0
        for offer in self.offers.get(card, ()):
            if offer.seller not in sellers:
                continue
            take = min(need, offer.quantity)
            if take <= 0:
                continue
            cost += take * offer.price
            need -= take
            if need == 0:
                break
        return cost, need

    def _objective(self, sellers: set[str]) -> float:
        """Grand total plus a heavy penalty per uncovered copy."""
        goods = 0.0
        uncovered = 0
        for card in self.cards:
            cost, shortfall = self._best_buy(card, sellers)
            goods += cost
            uncovered += shortfall
        return goods + self.shipping * len(sellers) + self._penalty * uncovered

    def _total(self, sellers: set[str]) -> float | None:
        if not sellers:
            return None
        goods = 0.0
        for card in self.cards:
            cost, shortfall = self._best_buy(card, sellers)
            if shortfall:
                return None
            goods += cost
        return goods + self.shipping * len(sellers)

    def _cheapest_sellers(self) -> set[str]:
        """The sellers used by the "cheapest offer per card" solution."""
        sellers: set[str] = set()
        for card in self.cards:
            need = self.demand[card]
            for offer in self.offers.get(card, ()):
                take = min(need, offer.quantity)
                if take <= 0:
                    continue
                sellers.add(offer.seller)
                need -= take
                if need == 0:
                    break
        return sellers

    def _candidate_sellers(self) -> set[str]:
        """Sellers worth considering.

        Two kinds are kept: the cheapest few sellers for every card, and the
        "anchors" — sellers that stock many of the wanted cards (a big shop that
        covers 50 cards is worth its 3 EUR even if it is not the single cheapest
        anywhere).
        """
        if self._candidate_cache is not None:
            return self._candidate_cache

        candidates: set[str] = set()
        for card in self.cards:
            seen: set[str] = set()
            for offer in self.offers.get(card, ()):
                if offer.seller in seen:
                    continue
                seen.add(offer.seller)
                candidates.add(offer.seller)
                if len(seen) >= self.top_candidates:
                    break

        coverage: Counter[str] = Counter()
        for card in self.cards:
            for seller in {offer.seller for offer in self.offers.get(card, ())}:
                coverage[seller] += 1
        anchors = [
            seller for seller, count in coverage.most_common(self.max_anchors)
            if count >= self.anchor_min_cards]
        candidates.update(anchors)
        self._candidate_cache = candidates
        _log.debug("Wizard candidates: %d sellers", len(candidates))
        return candidates

    # -- search ---------------------------------------------------------------
    def _greedy_add(self, candidates: set[str]) -> set[str]:
        """Open sellers one at a time, always the one that lowers the objective most.

        Starts from nothing (every copy penalised) so the first picks are the big
        shops that cover many cards; it keeps adding only while the objective
        keeps dropping.
        """
        sellers: set[str] = set()
        current = self._objective(sellers)
        while True:
            best_seller = None
            best_value = current
            for seller in candidates:
                if seller in sellers:
                    continue
                value = self._objective(sellers | {seller})
                if value < best_value - 1e-9:
                    best_value, best_seller = value, seller
            if best_seller is None:
                break
            sellers.add(best_seller)
            current = best_value
        return sellers

    def _local_search(self, sellers: set[str], candidates: set[str]) -> set[str]:
        """Drop/add single sellers while the objective improves."""
        current = sellers
        current_total = self._total(current)
        if current_total is None:
            return current
        for _ in range(self.max_passes):
            best_sellers = current
            best_total = current_total
            for seller in list(current):
                total = self._total(current - {seller})
                if total is not None and total < best_total - 1e-9:
                    best_sellers, best_total = current - {seller}, total
            for seller in candidates - current:
                total = self._total(current | {seller})
                if total is not None and total < best_total - 1e-9:
                    best_sellers, best_total = current | {seller}, total
            # swap a used seller for a candidate in one move so the search can
            # escape a local optimum that no single add/remove can leave
            for used in list(current):
                base = current - {used}
                for seller in candidates - current:
                    total = self._total(base | {seller})
                    if total is not None and total < best_total - 1e-9:
                        best_sellers, best_total = base | {seller}, total
            if best_total >= current_total - 1e-9:
                break
            current, current_total = best_sellers, best_total
            _log.debug("Wizard refined to %.2f EUR with %d seller(s)", current_total, len(current))
        return current

    def solve(self) -> Plan:
        candidates = self._candidate_sellers()
        sellers = self._greedy_add(candidates)
        sellers = self._local_search(sellers, candidates)
        _log.info(
            "Wizard plan: %d seller(s), %.2f EUR total", len(sellers),
            self._total(sellers) or 0.0)
        return self._build_plan(sellers)

    # -- result ---------------------------------------------------------------
    def _build_plan(self, sellers: set[str], *, shortfall_only: bool = False) -> Plan:
        orders: dict[str, SellerOrder] = {}
        uncovered: dict[str, int] = {}
        for card in self.cards:
            need = self.demand[card]
            for offer in self.offers.get(card, ()):
                if not shortfall_only and offer.seller not in sellers:
                    continue
                take = min(need, offer.quantity) if not shortfall_only else 0
                if take <= 0:
                    continue
                need -= take
                order = orders.setdefault(offer.seller, SellerOrder(seller=offer.seller))
                order.items.append(Purchase(
                    card=self.names.get(card, card), seller=offer.seller,
                    quantity=take, unit_price=offer.price,
                    expansion=offer.expansion, url=offer.url))
                order.goods_total += take * offer.price
                if need == 0:
                    break
            if need:
                uncovered[self.names.get(card, card)] = need

        seller_orders = sorted(orders.values(), key=lambda order: order.goods_total, reverse=True)
        for order in seller_orders:
            order.shipping = self.shipping
            order.items.sort(key=lambda item: item.unit_price, reverse=True)

        goods_total = sum(order.goods_total for order in seller_orders)
        shipping_total = self.shipping * len(seller_orders)
        return Plan(
            sellers=seller_orders,
            goods_total=round(goods_total, 2),
            shipping_total=round(shipping_total, 2),
            grand_total=round(goods_total + shipping_total, 2),
            uncovered=uncovered)


def plan_to_dict(plan: Plan) -> dict:
    """Serialise a plan to plain JSON-friendly data."""
    return {
        "grand_total_eur": plan.grand_total,
        "goods_total_eur": plan.goods_total,
        "shipping_total_eur": plan.shipping_total,
        "seller_count": len(plan.sellers),
        "uncovered": plan.uncovered,
        "sellers": [
            {
                "seller": order.seller,
                "goods_total_eur": round(order.goods_total, 2),
                "shipping_eur": round(order.shipping, 2),
                "total_eur": round(order.total, 2),
                "items": [
                    {
                        "card": item.card,
                        "quantity": item.quantity,
                        "unit_price_eur": item.unit_price,
                        "line_total_eur": round(item.cost, 2),
                        "expansion": item.expansion,
                        "url": item.url,
                    }
                    for item in order.items
                ],
            }
            for order in plan.sellers
        ],
    }


def optimize_from_db(
        db_path: str | Path,
        wants_text: str,
        *,
        shipping: float = DEFAULT_SHIPPING,
        top_candidates: int = 6) -> Plan:
    """Convenience wrapper: read the offers DB, run the wizard, return the plan."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        demand, names = load_demand(wants_text)
        offers = load_offers(conn, demand)
    finally:
        conn.close()
    return ShoppingWizard(
        demand, offers, names, shipping=shipping, top_candidates=top_candidates).solve()


__all__ = [
    "DEFAULT_SHIPPING",
    "OfferView",
    "Plan",
    "Purchase",
    "SellerOrder",
    "ShoppingWizard",
    "load_demand",
    "load_offers",
    "optimize_from_db",
    "plan_to_dict",
]
