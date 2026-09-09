"""
    mtg.deck.cardrules
    ~~~~~~~~~~~~~~~~~~
    Rule-of-thumb card-count validation to flag suspicious decklists.

    These are *warnings*, not rejections: the Deck parser records a copy-count
    overshoot (4x non-basic in 60-card formats, 1x non-basic in Commander) on the
    deck instead of hard-rejecting it. The checks here mark such a deck, along with
    a too-basic-heavy, oversized or borderline list, as "suspicious" so it can be
    spotted (and re-scraped or flagged in the frontend) rather than silently kept.

    Signals checked per format:

    * copy limit — non-basic cards over the limit (4 Modern, 1 Commander)
    * basic lands — Modern > 30, Commander > 40
    * deck size / wrong format — e.g. a Modern deck that is really a 99-card
      singleton Commander list (too many main-deck cards, or a commander/companion
      section), or a Commander deck missing its commander
"""
from collections import Counter

# deck sections (in the stored entries JSON) that make up the actual 60/99-card deck
_COUNTED_SECTIONS = {"main", "side", "sideboard", "maindeck"}
_COMMANDER_SECTIONS = {"commander", "companion"}


def _build_check(counts: Counter, basic_lands: int, fmt: str,
                 main_total: int = 0, has_commander_zone: bool = False) -> dict:
    """Assemble the check dict from counts, basic lands and deck-size facts."""
    fmt = fmt.lower()
    is_commander = fmt == "commander"
    max_copies = 1 if is_commander else 4
    basic_threshold = 40 if is_commander else 30

    issues: list[str] = []
    for name, count in sorted(counts.items()):
        if count > max_copies:
            issues.append(f"{count}x {name} (allowed {max_copies})")
    if basic_lands > basic_threshold:
        issues.append(
            f"{basic_lands} basic lands (suspicious: >{basic_threshold} for {fmt or 'this format'})")

    if is_commander:
        # a real Commander list is ~99 main + 1 commander; flag a mangled/oversized one
        if main_total and not (60 <= main_total <= 120):
            issues.append(f"{main_total}-card main deck (unusual for Commander)")
        if not has_commander_zone and main_total >= 60:
            issues.append("Commander deck has no commander/companion section")
    else:
        # 60-card formats: anything over 60 main, or carrying a commander section,
        # is almost certainly a mislabeled Commander list (the reverse of the bug
        # mtgdecks.net has: Commander decks served as 60-card singleton lists)
        if has_commander_zone:
            issues.append("Commander/companion section in a non-Commander deck")
        if main_total > 60:
            issues.append(f"{main_total}-card main deck (60-card format limit)")

    return {
        "suspicious": bool(issues),
        "issues": issues,
        "basic_lands": basic_lands,
        "max_copies": max_copies,
        "basic_lands_threshold": basic_threshold,
        "main_cards": main_total,
        "has_commander_zone": has_commander_zone,
    }


def card_counts_from_entries(entries) -> tuple[Counter, int, int, bool]:
    """Count per-card copies, basics, main-deck cards and presence of a commander zone."""
    counts: Counter = Counter()
    basic_lands = 0
    main_total = 0
    has_commander_zone = False
    for entry in entries or []:
        section = (entry.get("section") or "").lower()
        if section in _COMMANDER_SECTIONS:
            has_commander_zone = True
        if section not in _COUNTED_SECTIONS:
            continue
        qty = int(entry.get("quantity") or 0)
        if section in ("main", "maindeck"):
            main_total += qty
        type_line = (entry.get("type_line") or "").lower()
        if "basic" in type_line and "land" in type_line:
            basic_lands += qty
        else:
            counts[(entry.get("name") or "")] += qty
    return counts, basic_lands, main_total, has_commander_zone


def validate_card_entries(entries, fmt: str) -> dict:
    """Return a card-count rule check for a deck described by its ``entries`` JSON."""
    counts, basic_lands, main_total, commander_zone = card_counts_from_entries(entries)
    return _build_check(counts, basic_lands, fmt, main_total, commander_zone)


def validate_card_rules(deck) -> dict:
    """Return a card-count rule check dictionary for a parsed ``Deck``.

    The result is stored under ``deck.metadata["card_rules"]`` (and included in the
    DB dump) so decks can be flagged as legit vs suspicious. Fields:

    * ``suspicious``            — True if any rule is violated
    * ``issues``                — human-readable list of problems
    * ``basic_lands``           — number of basic lands in main deck + sideboard
    * ``max_copies``            — allowed non-basic copy limit for the format (1 or 4)
    * ``basic_lands_threshold`` — basic-land count above which the deck is flagged
    * ``main_cards``            — number of cards in the main deck
    * ``has_commander_zone``    — true if the deck carries a commander/companion card
    """
    counts: Counter = Counter()
    basic_lands = 0
    main_total = 0
    has_commander_zone = bool(getattr(deck, "commander", None) or getattr(deck, "companion", None))
    for card in [*(getattr(deck, "maindeck", None) or []), *(getattr(deck, "sideboard", None) or [])]:
        if getattr(card, "is_basic_land", False):
            basic_lands += 1
        else:
            counts[card.name] += 1
    return _build_check(counts, basic_lands, getattr(deck, "format", "") or "",
                        len(getattr(deck, "maindeck", None) or []), has_commander_zone)
