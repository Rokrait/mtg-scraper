Unique sources found
Ignoring social/one-off links (facebook, instagram, linktr, discord, notion, helloasso, youtube — not deck hosts), the real deck-source platforms are:
Already have scrapers: topdeck.gg, melee.gg, hareruyamtg (API), edhtop16.com, mtg.cardsrealm.com, aetherhub.com, moxfield.com.
New basic scrapers created (mtg/deck/scrapers/): unityleague.py, sidequest.py, circuitoligamagic.py, spicerack.py, getpaird.py, wizards_eventlink.py. Each registers a DeckScraper + a container EventScraper, matches its host URL shape, and is marked scaffold (TODO: verify selectors) — exactly what you'll test tomorrow.
All 6 now register (verified) — registered via mtg/__init__.py.
Coverage note
- 
cEDH is dominated by topdeck.gg (3,729 of the sourced events) → that scraper matters most.
- 
Modern is a blend: hareruya API (593), melee.gg (534), sidequest (106), circuitoligamagic (99), unityleague (61), spicerack (41).
After Duel Commander finishes
Run the same source analysis on the edh catalog to pick up any new sources and add them (scraper file + a line in mtg/__init__.py):
PYTHONPATH=. .venv/bin/python -c "
import sqlite3, collections
from urllib.parse import urlparse
c=sqlite3.connect('/Users/josh_mac/personal/mtg/mtg-db/data/tournaments/mtgtop8/edh/tournaments.db')
co=collections.Counter()
for (u,) in c.execute(\"SELECT json_extract(metadata,'\$.source_url') FROM tournaments\"):
    if u: co[urlparse(u).netloc.lower()]+=1
for h,n in co.most_common(): print(h,n)
"
Then I can add any new platform scrapers the same way. Want me to shell out the topdeck/melee/hareruya source-specific harness (decklist enumeration per tournament) next, so the real "scrape decks from each source" pass has a reusable driver?