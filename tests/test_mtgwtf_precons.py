from mtg.deck.scrapers.mtgwtf_precons import (
    DECK_TYPES,
    matches_filters,
    parse_deck,
    parse_index,
    section_name,
)

INDEX_HTML = """
<div>Duskmourn: House of Horror Commander (DSC)</div>
<ul>
  <li><a href="/deck/dsc/jump-scare">Jump Scare!
  </a>(Commander Deck, 110 cards)</li>
  <li><a href="/deck/dsc/death-toll">Death Toll
  </a>(Commander Deck, 110 cards)</li>
</ul>
<div>Tempest (TMP)</div>
<ul>
  <li><a href="/deck/tmp/deep-freeze">Deep Freeze
  </a>(Theme Deck, 60 cards)</li>
</ul>
"""

DECK_HTML = """
<div class="card_group">
  <h6>Commander (1)</h6>
  <div class="card_entry">1
    <span class="previewable_card_name"><a href="/card/dsc/8/Zimone">Zimone, Mystery Unraveler
      <span class="manacost"><span class="mana"><span class="sr-only">{2}</span></span></span>
    </a></span>
  </div>
</div>
<div class="card_group">
  <h6>Creature (3)</h6>
  <div class="card_entry">1
    <span class="previewable_card_name"><a href="/card/dsc/210/Aesi">Aesi, Tyrant of Gyre Strait</a></span>
  </div>
  <div class="card_entry">2
    <span class="previewable_card_name"><a href="/card/dsc/285/Forest">Forest</a></span>
  </div>
</div>
<h6>Sideboard (3)</h6>
<div class="card_entry">3
  <span class="previewable_card_name"><a href="/card/x/Searing-Blood">Searing Blood</a></span>
</div>
<div class="card_group">
  <h6>Tokens (2)</h6>
  <div class="card_entry">1
    <span class="previewable_card_name"><a href="/card/x/Soldier">Soldier</a></span>
  </div>
</div>
"""


def test_parse_index():
    decks = parse_index(INDEX_HTML)
    assert [d["name"] for d in decks] == ["Jump Scare!", "Death Toll", "Deep Freeze"]
    assert decks[0]["set_code"] == "DSC"
    assert decks[0]["set_name"] == "Duskmourn: House of Horror Commander"
    assert decks[0]["type"] == "Commander Deck"
    assert decks[0]["card_count"] == 110
    assert decks[0]["url"] == "https://mtg.wtf/deck/dsc/jump-scare"
    assert decks[0]["slug"] == "jump-scare"
    assert decks[0]["scraped"] is False
    assert decks[2]["type"] == "Theme Deck"


def test_parse_deck_sections():
    cards = parse_deck(DECK_HTML)
    assert cards == [
        {"name": "Zimone, Mystery Unraveler", "qty": 1, "section": "commander"},
        {"name": "Aesi, Tyrant of Gyre Strait", "qty": 1, "section": "main"},
        {"name": "Forest", "qty": 2, "section": "main"},
        {"name": "Searing Blood", "qty": 3, "section": "side"},
    ]


def test_parse_deck_skips_tokens():
    cards = parse_deck(DECK_HTML)
    assert all(card["name"] != "Soldier" for card in cards)


def test_matches_filters_deck_types():
    commander = {"set_code": "DSC", "type": "Commander Deck"}
    secret_lair = {"set_code": "SLD", "type": "Secret Lair Drop"}
    # Default keeps everything (decks and bundles).
    assert matches_filters(commander, set(), set())
    assert matches_filters(secret_lair, set(), set())
    # --deck-types-only restricts to real preconstructed deck types.
    assert matches_filters(commander, set(), set(), deck_types_only=True)
    assert not matches_filters(secret_lair, set(), set(), deck_types_only=True)
    # Explicit --type always wins.
    assert matches_filters(secret_lair, set(), {"secret lair drop"})
    assert matches_filters(commander, {"DSC"}, set())
    assert not matches_filters(commander, {"LTC"}, set())
    assert "commander deck" in DECK_TYPES


def test_section_name_mapping():
    assert section_name("Commander") == "commander"
    assert section_name("Sideboard") == "side"
    assert section_name("Creature") == "main"
    assert section_name("Scheme Deck") == "main"
