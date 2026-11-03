"""Cardmarket Shopping Wizard: pick the cheapest set of sellers for a wants list.

Given a wants list (``qty name``, any printing) or a list of Cardmarket links
(exact printings, see ``load_link_wants``) and the offers DB built by
``scripts/scrape_cardmarket_offers.py``, this decides which seller to buy each
card from so the **total** end price is minimal:

    total = sum(card price x quantity) + shipping x (number of distinct sellers)

By default every seller charges a flat average shipping fee (default 3 EUR),
charged once per seller regardless of how many cards are bought there.  A
``ShippingRate`` per seller (e.g. estimated from real cart quotes per seller
country) replaces that with ``base + per_article x copies``; the per-copy part
is simply added to that seller's prices, so the model stays the same.  A rate
can also carry a ``tracked`` price: Cardmarket only allows an untracked letter
up to ~25 EUR of goods (``tracked_from``), above that the order must go
tracked.  A seller's dearest copy that alone costs that much carries the
seller's tracked surcharge (once per seller), and every candidate plan is priced exactly at the end (an order
over the limit pays the tracked price unless moving a few copies to another
chosen seller is cheaper).  That
couples otherwise independent per-card choices: buying a card from its cheapest
seller is not always optimal, because adding yet another seller costs 3 EUR.

The problem is the fixed-charge transportation problem (NP-hard), so we solve it
with a heuristic:

1. greedy build: starting from no sellers, open the seller that lowers the total
   most until no seller helps (big shops covering many cards come first);
2. local search: repeatedly remove a seller, add one, or swap one for another,
   keeping the best change, until no single change lowers the total;
3. iterated perturbation: drop a few random sellers from the best plan, rebuild
   without them and re-run the local search, keeping any better plan.

On ``export/new.txt`` (75 cards, ~13k sellers) this reaches the proven optimum
of an exact MIP solve.

Because the seller set is fixed while evaluating a candidate, the per-card
purchase is separable and exact: for each card we simply take the cheapest
offers among the chosen sellers, splitting across sellers/expansions when that
is cheaper, respecting each offer's available copies.
"""

from __future__ import annotations

import heapq
import logging
import random
import time
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from mtg.deck import market_db
from mtg.deck.scrapers.cardmarket_shopping import WantedLink
from mtg.deck.scrapers.cardmarket_user_offers import (
    WantedCard,
    normalize_card_name,
    parse_wants,
)

_log = logging.getLogger(__name__)

DEFAULT_SHIPPING = 3.0
# Cardmarket only allows untracked shipping up to this order value (EUR).
DEFAULT_TRACKED_FROM = 25.0
DEFAULT_LANGUAGES: tuple[str, ...] = ("English",)


@dataclass(frozen=True)
class OfferView:
    """One buyable offer: a seller's price and available copies for a card."""

    seller: str
    price: float
    quantity: int
    expansion: str | None = None
    url: str | None = None
    article_id: int | None = None


@dataclass(frozen=True)
class ShippingRate:
    """Shipping for one seller: a fixed fee plus a surcharge per copy bought.

    ``tracked`` is the price once the order's goods reach the untracked limit
    (``None``: no limit known); ``tracked_from`` overrides the wizard's limit
    for this seller, e.g. lowered by what is already in the cart there.
    ``letter_steps`` replaces ``base + per_article x copies`` for letters:
    ``((from copies, price), ...)`` ascending, e.g. ``((1, 1.25), (5, 1.40))``
    for a German letter that gets dearer from the 5th copy.
    """

    base: float
    per_article: float = 0.0
    tracked: float | None = None
    tracked_from: float | None = None
    letter_steps: tuple[tuple[int, float], ...] = ()

    def letter(self, copies: int) -> float:
        """The untracked price of an order with ``copies`` copies."""
        if not self.letter_steps:
            return self.base + self.per_article * copies
        price = self.letter_steps[0][1]
        for start, step in self.letter_steps:
            if copies < start:
                break
            price = step
        return price


@dataclass
class Purchase:
    card: str
    seller: str
    quantity: int
    unit_price: float
    expansion: str | None = None
    url: str | None = None
    article_id: int | None = None

    @property
    def cost(self) -> float:
        return self.quantity * self.unit_price


@dataclass
class SellerOrder:
    seller: str
    items: list[Purchase] = field(default_factory=list)
    goods_total: float = 0.0
    shipping: float = 0.0
    tracked: bool = False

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


def demand_from_cards(cards: Iterable[WantedCard]) -> tuple[dict[str, int], dict[str, str]]:
    """Return ``({normalized_name: quantity}, {normalized_name: display_name})``."""
    demand: dict[str, int] = {}
    names: dict[str, str] = {}
    for wanted in cards:
        key = normalize_card_name(wanted.name)
        if not key:
            continue
        demand[key] = demand.get(key, 0) + wanted.quantity
        names.setdefault(key, wanted.name)
    return demand, names


def load_demand(wants_text: str) -> tuple[dict[str, int], dict[str, str]]:
    """Return ``({normalized_name: quantity}, {normalized_name: display_name})``."""
    return demand_from_cards(parse_wants(wants_text))


def load_offers(
        conn: sqlite3.Connection,
        normalized_names: Iterable[str],
        *,
        languages: Iterable[str] | None = DEFAULT_LANGUAGES) -> dict[str, list[OfferView]]:
    """Group every buyable offer in the DB by the card's normalized name.

    Only each product's latest scrape counts (``current_offers``), and only
    offers in ``languages`` (``None`` keeps all).  The scraper already asks
    Cardmarket for English, but printings that only exist in another language
    (Mystical Archive JP, Legends Italian, ...) still list their non-English
    copies, so the wizard filters again.  Products the card's latest search no
    longer listed (``products.listed = 0``) are ignored: their last offers are
    sold out or belong to a wrong old match.
    """
    names = list(normalized_names)
    if not names:
        return {}
    return _query_offers(
        conn, "c.normalized_name", names, languages, "AND p.listed = 1")


def _query_offers(
        conn: sqlite3.Connection,
        key_column: str,
        keys: list[str],
        languages: Iterable[str] | None,
        extra: str = "") -> dict[str, list[OfferView]]:
    """Current offers grouped by ``key_column`` (card name or product URL).

    Offers whose cart button was greyed out, and every offer of a seller last
    seen that way (``seller_status``: no shipping to the buyer's country or a
    blacklist), are left out.
    """
    params: list[str] = list(keys)
    language_clause = ""
    if languages is not None:
        languages = list(languages)
        # a sealed precon page may show no language icon; the scrape already
        # asked Cardmarket for English, so keep its unlabelled offers
        language_clause = (
            f"AND (o.language IN ({','.join('?' * len(languages))}) "
            f"OR (o.language IS NULL AND p.url LIKE '%/Products/Preconstructed-Decks/%'))")
        params.extend(languages)
    placeholders = ",".join("?" * len(keys))
    rows = conn.execute(
        f"""SELECT {key_column} AS key, o.seller AS seller, o.price_eur AS price,
                   o.quantity AS quantity, p.expansion AS expansion, p.url AS url,
                   o.article_id AS article_id
            FROM current_offers o
            JOIN products p ON p.id = o.product_id
            JOIN cards c ON c.id = p.card_id
            WHERE o.price_eur IS NOT NULL AND o.seller IS NOT NULL
              AND (o.buyable IS NULL OR o.buyable = 1)
              AND o.seller NOT IN (SELECT seller FROM seller_status WHERE buyable = 0)
              AND {key_column} IN ({placeholders}) {language_clause} {extra}""",
        tuple(params))
    offers: dict[str, list[OfferView]] = {key: [] for key in keys}
    for row in rows:
        offers[row["key"]].append(OfferView(
            seller=row["seller"], price=row["price"], quantity=row["quantity"] or 1,
            expansion=row["expansion"], url=row["url"], article_id=row["article_id"]))
    for card in offers:
        offers[card].sort(key=lambda offer: offer.price)
    return offers


def load_link_wants(
        conn: sqlite3.Connection,
        links: Iterable[WantedLink],
        *,
        languages: Iterable[str] | None = DEFAULT_LANGUAGES,
) -> tuple[dict[str, int], dict[str, list[OfferView]], dict[str, str]]:
    """``(demand, offers, names)`` for a links wants list (see ``parse_links``).

    An exact product link is keyed by its URL, so only that printing is
    bought; a group of alternative printings is keyed by all their URLs, with
    the offers pooled so any mix may cover the copies.  A ``/Cards/`` link is
    keyed by the card's normalized name (any printing, like a ``qty name``
    line) once the scraper has resolved it.  Unscraped links get a key without
    offers, so they show up as uncovered.
    """
    links = list(links)
    resolved = market_db.card_link_names(conn)
    demand: dict[str, int] = {}
    names: dict[str, str] = {}
    offers: dict[str, list[OfferView]] = {}
    product_links = [link for link in links if link.is_product]
    product_urls = sorted({url for link in product_links for url in link.urls})
    by_url = (_query_offers(conn, "p.url", product_urls, languages)
              if product_urls else {})
    product_names: dict[str, str] = {}
    if product_urls:
        for row in conn.execute(
                f"SELECT url, card_name FROM products "
                f"WHERE url IN ({','.join('?' * len(product_urls))})", product_urls):
            product_names[row["url"]] = row["card_name"]

    card_keys: list[str] = []
    for link in links:
        if link.is_product:
            key = link.key
            if key not in offers:
                offers[key] = sorted(
                    (offer for url in link.urls for offer in by_url.get(url, [])),
                    key=lambda offer: offer.price)
                name = next(
                    (product_names[url] for url in link.urls if url in product_names),
                    None)
                names.setdefault(key, name or link.slug_name)
        elif link.url in resolved:
            name, key = resolved[link.url]
            card_keys.append(key)
            names.setdefault(key, name)
            offers.setdefault(key, [])
        else:
            key = link.url
            names.setdefault(key, link.slug_name)
            offers.setdefault(key, [])
        demand[key] = demand.get(key, 0) + link.quantity

    if card_keys:
        offers.update(load_offers(
            conn, list(dict.fromkeys(card_keys)), languages=languages))
    return demand, offers, names


class ShoppingWizard:
    """Minimise goods + per-seller shipping for a wants list."""

    def __init__(
            self,
            demand: dict[str, int],
            offers: dict[str, list[OfferView]],
            names: dict[str, str] | None = None,
            *,
            shipping: float = DEFAULT_SHIPPING,
            seller_shipping: dict[str, ShippingRate] | None = None,
            default_tracked: float | None = None,
            tracked_from: float = DEFAULT_TRACKED_FROM,
            iterations: int = 200,
            patience: int = 50,
            seed: int = 0) -> None:
        self.names = names or {}
        self.demand = {card: qty for card, qty in demand.items() if qty > 0}
        self.offers = {
            card: sorted(items, key=lambda offer: offer.price)
            for card, items in offers.items()
        }
        self.shipping = shipping
        self.seller_shipping = seller_shipping or {}
        self.default_tracked = default_tracked
        self.tracked_from = tracked_from
        self.iterations = iterations
        self.patience = patience
        self.seed = seed
        self.cards = sorted(self.demand)
        # Large enough that an uncovered copy is never worth its price saving.
        self._penalty = 1_000.0
        # _stock[card][seller] -> that seller's (price, copies) for the card,
        # cheapest first; copies are capped at the demand since more never help.
        self._stock: dict[str, dict[str, list[tuple[float, int]]]] = {}
        # A seller's tracked surcharge is paid once per order: it rides on the
        # seller's dearest copy that alone reaches the untracked limit.
        surcharged: dict[str, OfferView] = {}
        for card in self.cards:
            for offer in self.offers.get(card, ()):
                if (self._rate(offer.seller).tracked is not None
                        and offer.price >= self._limit(offer.seller)):
                    best = surcharged.get(offer.seller)
                    if best is None or offer.price > best.price:
                        surcharged[offer.seller] = offer
        cards_of: dict[str, list[str]] = {}
        for card in self.cards:
            stock: dict[str, list[tuple[float, int]]] = {}
            for offer in self.offers.get(card, ()):
                cost = self._unit_cost(offer)
                copies = min(offer.quantity, self.demand[card])
                items = stock.setdefault(offer.seller, [])
                if surcharged.get(offer.seller) is offer:
                    items.append((cost + self._surcharge(offer.seller), 1))
                    if copies > 1:
                        items.append((cost, copies - 1))
                else:
                    items.append((cost, copies))
            for seller, items in stock.items():
                # every offer has at least one copy, so only the cheapest
                # ``demand`` offers of a seller can ever be bought
                items.sort()
                del items[self.demand[card]:]
                cards_of.setdefault(seller, []).append(card)
            self._stock[card] = stock
        self._cards_of = cards_of
        self._sellers = sorted(cards_of)
        # offers in the order the search prices them: price plus per-copy shipping
        self._by_cost = {card: sorted(self.offers.get(card, ()), key=self._unit_cost)
                         for card in self.cards}

    # -- evaluation -----------------------------------------------------------
    def _rate(self, seller: str) -> ShippingRate:
        return self.seller_shipping.get(seller) or ShippingRate(
            self.shipping, tracked=self.default_tracked)

    def _fee(self, seller: str) -> float:
        return self._rate(seller).base

    def _unit_cost(self, offer: OfferView) -> float:
        """A copy's price plus the seller's per-copy shipping surcharge."""
        return offer.price + self._rate(offer.seller).per_article

    def _surcharge(self, seller: str) -> float:
        """What shipping tracked costs ``seller``'s order on top of a letter."""
        rate = self._rate(seller)
        return max((rate.tracked or rate.base) - rate.base, 0.0)

    def _limit(self, seller: str) -> float:
        """Order value from which ``seller`` must ship tracked."""
        limit = self._rate(seller).tracked_from
        return self.tracked_from if limit is None else limit

    def _shipping(self, seller: str, goods: float, copies: int) -> tuple[float, bool]:
        """``(shipping, tracked)`` for an order of ``goods`` EUR and ``copies``."""
        rate = self._rate(seller)
        letter = rate.letter(copies)
        if rate.tracked is not None and goods >= self._limit(seller) - 1e-9:
            return max(letter, rate.tracked), True
        return letter, False

    def _card_cost(
            self, card: str, sellers: set[str],
            extra: str | None = None, without: str | None = None) -> float:
        """Cheapest way to buy ``demand[card]`` copies from ``sellers``.

        ``extra`` is treated as also chosen and ``without`` as not chosen, so
        move deltas can be priced without copying the seller set.  Copies no
        chosen seller can supply cost the uncovered penalty each.
        """
        stock = self._stock[card]
        pool: list[tuple[float, int]] = []
        if len(sellers) < len(stock):
            for seller in sellers:
                if seller != without and seller in stock:
                    pool.extend(stock[seller])
        else:
            for seller, items in stock.items():
                if seller != without and seller in sellers:
                    pool.extend(items)
        if extra is not None and extra not in sellers and extra in stock:
            pool.extend(stock[extra])
        return self._fill(card, pool)

    def _fill(self, card: str, pool: list[tuple[float, int]]) -> float:
        """Cost of buying ``demand[card]`` copies from the cheapest of ``pool``."""
        pool.sort()
        need = self.demand[card]
        cost = 0.0
        for price, copies in pool:
            take = copies if copies < need else need
            cost += take * price
            need -= take
            if need == 0:
                break
        return cost + self._penalty * need

    def _cheapest_offers(
            self, card: str, sellers: set[str],
            without: str | None = None) -> list[tuple[float, int]]:
        """The cheapest offers for ``card`` among ``sellers`` minus ``without``.

        Only as many offers as copies are wanted are kept: merging that short
        list with one more seller's offers prices a swap exactly.
        """
        stock = self._stock[card]
        pool = [item for seller in sellers if seller != without and seller in stock
                for item in stock[seller]]
        pool.sort()
        return pool[:self.demand[card]]

    def _costs(self, sellers: set[str]) -> dict[str, float]:
        return {card: self._card_cost(card, sellers) for card in self.cards}

    def _objective(self, sellers: set[str]) -> float:
        """Grand total plus a heavy penalty per uncovered copy."""
        return sum(self._costs(sellers).values()) + sum(map(self._fee, sellers))

    # -- search ---------------------------------------------------------------
    def _greedy_add(self, sellers: set[str], banned: set[str] = frozenset()) -> set[str]:
        """Open sellers one at a time, always the one that lowers the objective most.

        Starting from nothing (every copy penalised) the first picks are the big
        shops that cover many cards; it keeps adding only while the objective
        keeps dropping.  Adding a seller never makes another one more useful, so
        stale gains in the heap are upper bounds and only the top needs a recheck
        (lazy greedy).
        """
        sellers = set(sellers)
        costs = self._costs(sellers)

        def gain(seller: str) -> float:
            return self._fee(seller) + sum(
                self._card_cost(card, sellers, extra=seller) - costs[card]
                for card in self._cards_of[seller])

        heap = [(gain(seller), seller) for seller in self._sellers
                if seller not in sellers and seller not in banned]
        heapq.heapify(heap)
        while heap:
            _, seller = heapq.heappop(heap)
            delta = gain(seller)
            if delta >= -1e-9:
                continue
            if heap and delta > heap[0][0] + 1e-12:
                heapq.heappush(heap, (delta, seller))
                continue
            sellers.add(seller)
            for card in self._cards_of[seller]:
                costs[card] = self._card_cost(card, sellers)
        return sellers

    def _local_search(
            self, sellers: set[str], banned: set[str] = frozenset()) -> tuple[set[str], float]:
        """Best-improvement remove / add / swap of single sellers until none helps.

        Moves are priced from short per-card lists of the cheapest chosen offers
        instead of re-pricing whole plans.  A swap (drop ``u``, open ``s``) where
        ``s`` stocks none of ``u``'s cards is just the two single moves added up,
        so only sellers sharing a card with ``u`` need pricing one by one.
        ``banned`` sellers are never opened.
        """
        sellers = set(sellers)
        while True:
            costs = self._costs(sellers)
            total = sum(costs.values()) + sum(map(self._fee, sellers))

            # cost of each card when one used seller is dropped
            dropped: dict[str, dict[str, float]] = {}
            remaining: dict[str, dict[str, list[tuple[float, int]]]] = {}
            remove_delta: dict[str, float] = {}
            for used in sellers:
                remaining[used] = {
                    card: self._cheapest_offers(card, sellers, used)
                    for card in self._cards_of[used]}
                after = {card: self._fill(card, list(pool))
                         for card, pool in remaining[used].items()}
                dropped[used] = after
                remove_delta[used] = -self._fee(used) + sum(
                    after[card] - costs[card] for card in after)

            # cost of each card when one more seller is opened
            chosen = {card: self._cheapest_offers(card, sellers) for card in self.cards}
            opened: dict[str, dict[str, float]] = {}
            add_delta: dict[str, float] = {}
            for seller in self._sellers:
                if seller in sellers or seller in banned:
                    continue
                after = {card: self._fill(card, chosen[card] + self._stock[card][seller])
                         for card in self._cards_of[seller]}
                opened[seller] = after
                add_delta[seller] = self._fee(seller) + sum(
                    after[card] - costs[card] for card in after)

            best_delta, best_move = -1e-9, None
            for used, delta in remove_delta.items():
                if delta < best_delta:
                    best_delta, best_move = delta, ({used}, set())
            by_add = sorted(add_delta, key=add_delta.__getitem__)
            if by_add and add_delta[by_add[0]] < best_delta:
                best_delta, best_move = add_delta[by_add[0]], (set(), {by_add[0]})

            for used in sellers:
                drop_after = dropped[used]
                rest = remaining[used]
                sharing = ({seller for card in rest for seller in self._stock[card]}
                           - sellers - banned)
                # independent swap: the cheapest add among non-sharing sellers
                for seller in by_add:
                    delta = remove_delta[used] + add_delta[seller]
                    if delta >= best_delta:
                        break
                    if seller not in sharing:
                        best_delta, best_move = delta, ({used}, {seller})
                        break
                for seller in sharing:
                    delta = remove_delta[used] + self._fee(seller)
                    for card, cost in opened[seller].items():
                        if card in rest:
                            # both sellers stock it: re-price with u gone and s in
                            delta += self._fill(
                                card, rest[card] + self._stock[card][seller]) - drop_after[card]
                        else:
                            delta += cost - costs[card]
                    if delta < best_delta:
                        best_delta, best_move = delta, ({used}, {seller})

            if best_move is None:
                return sellers, total
            removed, added = best_move
            sellers = (sellers - removed) | added
            _log.debug("Wizard refined to %.2f EUR with %d seller(s)",
                       total + best_delta, len(sellers))

    def _search(self) -> set[str]:
        """Greedy build + local search, then iterated perturbation.

        Each round drops a few random sellers from the best plan, rebuilds it
        greedily without them and re-runs the local search; a result whose
        exact price (tracked shipping included) is lower becomes the new best.
        Finally every seller that ships tracked is tried out of the plan.  This escapes local optima that no single
        add/remove/swap can leave.  The RNG is seeded, so runs are repeatable.
        """
        rng = random.Random(self.seed)
        _log.info("Wizard searching: %d card(s), %d candidate seller(s)",
                  len(self.cards), len(self._sellers))
        started = last_beat = time.monotonic()
        best, _ = self._local_search(self._greedy_add(set()))
        best_total = self._exact_total(best)
        _log.info("Wizard first plan: %.2f EUR with %d seller(s); improving "
                  "(up to %d rounds)", best_total, len(best), self.iterations)
        stale = 0
        for round_no in range(1, self.iterations + 1):
            if stale >= self.patience or not best:
                break
            now = time.monotonic()
            if now - last_beat >= 5:
                last_beat = now
                _log.info("Wizard still working: round %d/%d, best %.2f EUR "
                          "with %d seller(s), %.0fs elapsed",
                          round_no, self.iterations, best_total, len(best),
                          now - started)
            stale += 1
            drop = set(rng.sample(sorted(best), rng.randint(1, min(4, len(best)))))
            sellers, _ = self._local_search(self._greedy_add(best - drop, banned=drop))
            # the local search prices letters only; compare plans exactly
            total = self._exact_total(sellers)
            if total < best_total - 1e-9:
                best, best_total, stale = sellers, total, 0
                _log.info("Wizard improved to %.2f EUR with %d seller(s) (round %d)",
                          best_total, len(best), round_no)
        _log.info("Wizard dropping tracked-shipping sellers where cheaper...")
        return self._drop_tracked(best, best_total)

    def _drop_tracked(self, best: set[str], best_total: float) -> set[str]:
        """Try the plan without each seller whose order ends up tracked.

        The local search prices letters only, so a seller that is cheap per
        card but tips over the untracked limit (e.g. one already near it in a
        filled cart) can stay in the plan; re-plan without it, banned, and
        keep whichever is cheaper.
        """
        tried: set[str] = set()
        while True:
            tracked = [order.seller for order in self._build_plan(best).sellers
                       if order.tracked and order.seller not in tried]
            if not tracked:
                return best
            seller = tracked[0]
            tried.add(seller)
            banned = {seller}
            sellers, _ = self._local_search(
                self._greedy_add(best - banned, banned=banned), banned=banned)
            total = self._exact_total(sellers)
            if total < best_total - 1e-9:
                _log.debug("Wizard without %s: %.2f EUR", seller, total)
                best, best_total = sellers, total

    def solve(self) -> Plan:
        sellers = self._search()
        plan = self._build_plan(sellers)
        _log.info("Wizard plan: %d seller(s), %.2f EUR total",
                  len(plan.sellers), plan.grand_total)
        return plan

    # -- result ---------------------------------------------------------------
    def _exact_total(self, sellers: set[str]) -> float:
        plan = self._build_plan(sellers)
        return plan.grand_total + self._penalty * sum(plan.uncovered.values())

    def _assign(self, sellers: set[str]) -> tuple[list[list], dict[str, int]]:
        """Cheapest copies among ``sellers``: ``[card, offer, copies]`` lines."""
        lines: list[list] = []
        uncovered: dict[str, int] = {}
        for card in self.cards:
            need = self.demand[card]
            for offer in self._by_cost[card]:
                if offer.seller not in sellers:
                    continue
                take = min(need, offer.quantity)
                lines.append([card, offer, take])
                need -= take
                if need == 0:
                    break
            if need:
                uncovered[self.names.get(card, card)] = need
        return lines, uncovered

    def _avoid_tracked(self, sellers: set[str], lines: list[list]) -> None:
        """Move copies off orders just over the untracked limit when it pays.

        For an order that ships tracked only because its goods reach the
        limit, move single copies to the cheapest other chosen seller (whose
        order must stay under the limit) until it fits a letter; the moves
        are kept if they cost less than the tracked surcharge.
        """
        used: dict[int, int] = {}
        for _, offer, take in lines:
            used[id(offer)] = used.get(id(offer), 0) + take
        for _ in range(len(sellers)):
            goods: dict[str, float] = {}
            copies: dict[str, int] = {}
            for _, offer, take in lines:
                goods[offer.seller] = goods.get(offer.seller, 0.0) + take * offer.price
                copies[offer.seller] = copies.get(offer.seller, 0) + take
            improved = False
            for seller in sorted(goods, key=goods.__getitem__, reverse=True):
                shipping, tracked = self._shipping(seller, goods[seller], copies[seller])
                if not tracked:
                    continue
                saving = shipping - self._rate(seller).letter(copies[seller])
                # one candidate per copy: its cheapest replacement elsewhere
                moves: list[tuple[float, list, OfferView]] = []
                spare = dict(used)
                for line in lines:
                    card, offer, take = line
                    if offer.seller != seller:
                        continue
                    for _copy in range(take):
                        for alt in self._by_cost[card]:
                            if (alt.seller != seller and alt.seller in sellers
                                    and spare.get(id(alt), 0) < alt.quantity):
                                spare[id(alt)] = spare.get(id(alt), 0) + 1
                                moves.append((alt.price - offer.price, line, alt))
                                break
                # cheapest increase per euro moved off the order first
                moves.sort(key=lambda move: move[0] / max(move[1][1].price, 0.01))
                value, extra, target_goods, chosen = goods[seller], 0.0, dict(goods), []
                for delta, line, alt in moves:
                    if value < self._limit(seller) - 1e-9:
                        break
                    have = target_goods.get(alt.seller, 0.0)
                    if (have + alt.price >= self._limit(alt.seller)
                            and not self._shipping(alt.seller, have, 1)[1]):
                        continue
                    target_goods[alt.seller] = have + alt.price
                    value -= line[1].price
                    extra += delta
                    chosen.append((line, alt))
                if value >= self._limit(seller) - 1e-9 or extra >= saving - 1e-9:
                    continue
                for line, alt in chosen:
                    line[2] -= 1
                    used[id(line[1])] -= 1
                    used[id(alt)] = used.get(id(alt), 0) + 1
                    lines.append([line[0], alt, 1])
                improved = True
                break
            if not improved:
                return

    def _build_plan(self, sellers: set[str]) -> Plan:
        lines, uncovered = self._assign(sellers)
        self._avoid_tracked(sellers, lines)
        orders: dict[str, SellerOrder] = {}
        for card, offer, take in lines:
            if take <= 0:
                continue
            order = orders.setdefault(offer.seller, SellerOrder(seller=offer.seller))
            for item in order.items:
                if item.article_id is not None and item.article_id == offer.article_id \
                        and item.url == offer.url:
                    item.quantity += take
                    break
            else:
                order.items.append(Purchase(
                    card=self.names.get(card, card), seller=offer.seller,
                    quantity=take, unit_price=offer.price,
                    expansion=offer.expansion, url=offer.url, article_id=offer.article_id))
            order.goods_total += take * offer.price

        seller_orders = sorted(orders.values(), key=lambda order: order.goods_total, reverse=True)
        for order in seller_orders:
            order.shipping, order.tracked = self._shipping(
                order.seller, order.goods_total, sum(item.quantity for item in order.items))
            order.items.sort(key=lambda item: item.unit_price, reverse=True)

        goods_total = sum(order.goods_total for order in seller_orders)
        shipping_total = sum(order.shipping for order in seller_orders)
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
                "tracked": order.tracked,
                "total_eur": round(order.total, 2),
                "items": [
                    {
                        "card": item.card,
                        "quantity": item.quantity,
                        "unit_price_eur": item.unit_price,
                        "line_total_eur": round(item.cost, 2),
                        "expansion": item.expansion,
                        "url": item.url,
                        "article_id": item.article_id,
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
        languages: Iterable[str] | None = DEFAULT_LANGUAGES) -> Plan:
    """Convenience wrapper: read the offers DB, run the wizard, return the plan."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        demand, names = load_demand(wants_text)
        offers = load_offers(conn, demand, languages=languages)
    finally:
        conn.close()
    return ShoppingWizard(demand, offers, names, shipping=shipping).solve()


__all__ = [
    "DEFAULT_LANGUAGES",
    "DEFAULT_SHIPPING",
    "DEFAULT_TRACKED_FROM",
    "OfferView",
    "Plan",
    "Purchase",
    "SellerOrder",
    "ShippingRate",
    "ShoppingWizard",
    "demand_from_cards",
    "load_demand",
    "load_link_wants",
    "load_offers",
    "optimize_from_db",
    "plan_to_dict",
]
