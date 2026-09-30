from mtg.deck.scrapers.mtgpics_combos import parse_results_page

RESULTS_HTML = """
<html><body>
<table>
<tr>
  <td>Page <input type=text name=page_nb value=2> / 1907</td>
</tr>
</table>
<table>
  <tr id=r_main1>
    <td><a href=showcombo?ref=84039><img src=/graph/search/go.png></a></td>
    <td><a id=c_t_ice070 href=/fr/carte?ref=ice070>Demonic Consultation</a>  + <a id=c_t_thb073 href=/fr/carte?ref=thb073>Thassa&#039;s Oracle</a> </td>
    <td><img width=17 src=../graph/manas_cc/U.png><img width=17 src=../graph/manas_cc/B.png></td>
    <td><div>Vintage</div><div><img src=/graph/manas_cc/commander.png> Multi</div></td>
    <td>12309</td>
    <td><img src=/graph/manas_cc/lG.png> Win</td>
  </tr>
  <tr id=r_main2>
    <td><a href=showcombo?ref=69597><img src=/graph/search/go.png></a></td>
    <td><a id=c_t_mor136 href=/fr/carte?ref=mor136>Scapeshift</a> (x2)  + Land (x6)  + Powerful Enchantment </td>
    <td><img width=17 src=../graph/manas_cc/G.png></td>
    <td><div>Modern</div></td>
    <td></td>
    <td><img src=/graph/manas_cc/lG.png> Does not work</td>
  </tr>
</table>
</body></html>
"""


def test_parse_results_page_cards_mana_class():
    page = parse_results_page(RESULTS_HTML)
    assert page["current_page"] == 2
    assert page["total_pages"] == 1907
    assert len(page["combos"]) == 2

    first = page["combos"][0]
    assert first["ref"] == "84039"
    assert first["url"] == "https://www.mtgpics.com/combos/showcombo?ref=84039"
    assert first["name"] == "Demonic Consultation + Thassa's Oracle"
    assert first["cards"] == [
        {"name": "Demonic Consultation", "qty": 1, "generic": False},
        {"name": "Thassa's Oracle", "qty": 1, "generic": False},
    ]
    assert first["mana"] == ["U", "B"]
    assert first["mana_type"] == "U,B"
    assert first["classification"] == "Win"
    assert first["top8_decks"] == 12309


def test_parse_results_page_quantities_and_generic_cards():
    second = parse_results_page(RESULTS_HTML)["combos"][1]
    assert second["cards"] == [
        {"name": "Scapeshift", "qty": 2, "generic": False},
        {"name": "Land", "qty": 6, "generic": True},
        {"name": "Powerful Enchantment", "qty": 1, "generic": True},
    ]
    assert second["mana_type"] == "G"
    assert second["classification"] == "Does not work"
    assert second["top8_decks"] is None
