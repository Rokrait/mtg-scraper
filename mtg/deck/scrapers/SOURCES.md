# MTGTop8 tournament — all unique deck sources

Every unique `metadata.source_url` host across the Modern, cEDH and Duel Commander catalogs.
`tM/tC/tD` = tournaments; `dM/dC/dD` = decks (sum of `total_decks`). Sorted by total tournaments.
Hosts are the netloc (domain); many hosts appear as multiple source URLs.

## Legend

| Column | Meaning |
|---|---|
| `tM` | **M**odern — number of tournaments with this source |
| `tC` | **C**EDH (competitive EDH) — number of tournaments with this source |
| `tD` | **D**uel Commander — number of tournaments with this source |
| `tAll` | total tournaments across all three formats for this source (`tM+tC+tD`) |
| `dM` | **M**odern — total decks (sum of `total_decks`) across that source's tournaments |
| `dC` | **C**EDH — total decks across that source's tournaments |
| `dD` | **D**uel Commander — total decks across that source's tournaments |
| `dAll` | total decks across all three formats for this source (`dM+dC+dD`) |

- **Tournaments** = how many events list this host as their `metadata.source_url`.
- **Decks** = sum of each tournament's `total_decks` (the deck count MTGTop8 lists per event) — a proxy for how many deck lists we could pull from that source. It is **not** the actual scraped card lists yet.

| Host | tM | tC | tD | tAll | dM | dC | dD | dAll |
|---|---|---|---|---|---|---|---|---|
| topdeck.gg | 39 | 3729 | 3 | 3771 | 361 | 33685 | 17 | 34063 |
| (none) | 604 | 121 | 2771 | 3496 | 4612 | 851 | 16627 | 22090 |
| api.deck.hareruyamtg.com | 593 | 42 | 0 | 635 | 4879 | 255 | 0 | 5134 |
| melee.gg | 534 | 5 | 46 | 585 | 6726 | 37 | 569 | 7332 |
| www.facebook.com | 137 | 43 | 205 | 385 | 977 | 370 | 1761 | 3108 |
| www.circuitoligamagic.com.br | 99 | 4 | 44 | 147 | 408 | 11 | 234 | 653 |
| www.instagram.com | 54 | 15 | 55 | 124 | 390 | 113 | 387 | 890 |
| sidequest.pl | 106 | 0 | 0 | 106 | 529 | 0 | 0 | 529 |
| www.ingeniobcn.com | 1 | 0 | 77 | 78 | 2 | 0 | 482 | 484 |
| www.spicerack.gg | 41 | 31 | 1 | 73 | 544 | 271 | 9 | 824 |
| unityleague.gg | 61 | 0 | 9 | 70 | 450 | 0 | 71 | 521 |
| www.youtube.com | 6 | 0 | 45 | 51 | 54 | 0 | 268 | 322 |
| discord.gg | 7 | 2 | 40 | 49 | 52 | 26 | 368 | 446 |
| linktr.ee | 21 | 0 | 19 | 40 | 187 | 0 | 146 | 333 |
| www.helloasso.com | 11 | 0 | 18 | 29 | 103 | 0 | 196 | 299 |
| cernyrytir.cz | 0 | 0 | 23 | 23 | 0 | 0 | 140 | 140 |
| fb.me | 6 | 0 | 11 | 17 | 62 | 0 | 112 | 174 |
| www.twitch.tv | 1 | 0 | 16 | 17 | 9 | 0 | 93 | 102 |
| oasisgamingcenter.it | 0 | 17 | 0 | 17 | 0 | 82 | 0 | 82 |
| www.queimada.org | 0 | 0 | 15 | 15 | 0 | 0 | 99 | 99 |
| eventlink.wizards.com | 10 | 0 | 4 | 14 | 71 | 0 | 28 | 99 |
| linvala.de | 14 | 0 | 0 | 14 | 94 | 0 | 0 | 94 |
| getpaird.io | 3 | 2 | 8 | 13 | 35 | 26 | 70 | 131 |
| www.nextdraw.com.br | 0 | 0 | 13 | 13 | 0 | 0 | 83 | 83 |
| www.citycomics.de | 0 | 0 | 13 | 13 | 0 | 0 | 43 | 43 |
| aetherhub.com | 2 | 0 | 9 | 11 | 19 | 0 | 68 | 87 |
| www.tcgwarehouse.de | 0 | 0 | 11 | 11 | 0 | 0 | 51 | 51 |
| circuitowildwest.notion.site | 9 | 0 | 0 | 9 | 77 | 0 | 0 | 77 |
| mtg.bigmagic.net | 9 | 0 | 0 | 9 | 71 | 0 | 0 | 71 |
| www.jollyrogerbay.it | 0 | 0 | 9 | 9 | 0 | 0 | 65 | 65 |
| www.asso-nexus.com | 0 | 0 | 9 | 9 | 0 | 0 | 83 | 83 |
| w.wlaunch.net | 8 | 0 | 0 | 8 | 72 | 0 | 0 | 72 |
| edhtop16.com | 0 | 8 | 0 | 8 | 0 | 120 | 0 | 120 |
| mtg.cardsrealm.com | 0 | 8 | 0 | 8 | 0 | 50 | 0 | 50 |
| www.elnucli.es | 6 | 0 | 0 | 6 | 54 | 0 | 0 | 54 |
| games-hub.gg | 1 | 0 | 5 | 6 | 5 | 0 | 28 | 33 |
| azcanta-tournaments.ch | 5 | 0 | 1 | 6 | 45 | 0 | 3 | 48 |
| discord.com | 0 | 0 | 6 | 6 | 0 | 0 | 61 | 61 |
| moxfield.com | 3 | 1 | 1 | 5 | 27 | 9 | 3 | 39 |
| docs.google.com | 2 | 0 | 3 | 5 | 18 | 0 | 28 | 46 |
| www.magicbarcelona.net | 0 | 0 | 5 | 5 | 0 | 0 | 23 | 23 |
| www.mtgnantes.fr | 2 | 0 | 2 | 4 | 18 | 0 | 19 | 37 |
| www.tappzeit.de | 4 | 0 | 0 | 4 | 30 | 0 | 0 | 30 |
| brainstorm-tms.com | 2 | 2 | 0 | 4 | 18 | 13 | 0 | 31 |
| animation.magiccorporation.com | 2 | 0 | 2 | 4 | 18 | 0 | 18 | 36 |
| www.swissmagicmasters.ch | 2 | 2 | 0 | 4 | 18 | 15 | 0 | 33 |
| millenniumgames.com | 4 | 0 | 0 | 4 | 36 | 0 | 0 | 36 |
| snafustore.com | 4 | 0 | 0 | 4 | 8 | 0 | 0 | 8 |
| www.artefacts.gg | 0 | 1 | 3 | 4 | 0 | 5 | 28 | 33 |
| challonge.com | 0 | 0 | 4 | 4 | 0 | 0 | 25 | 25 |
| youtube.com | 0 | 0 | 4 | 4 | 0 | 0 | 32 | 32 |
| events.moxboardinghouse.com | 3 | 0 | 0 | 3 | 27 | 0 | 0 | 27 |
| my-magic-madness.de | 3 | 0 | 0 | 3 | 28 | 0 | 0 | 28 |
| www.checkpointgallarate.it | 3 | 0 | 0 | 3 | 19 | 0 | 0 | 19 |
| bottropseries.com | 3 | 0 | 0 | 3 | 26 | 0 | 0 | 26 |
| manasync.io | 0 | 3 | 0 | 3 | 0 | 20 | 0 | 20 |
| www.haystack.coffee | 0 | 3 | 0 | 3 | 0 | 51 | 0 | 51 |
| duelcommanderperugia.com | 0 | 0 | 3 | 3 | 0 | 0 | 17 | 17 |
| sites.google.com | 0 | 0 | 3 | 3 | 0 | 0 | 18 | 18 |
| www.all4play.fr | 0 | 0 | 3 | 3 | 0 | 0 | 27 | 27 |
| my.fanfinity.gg | 0 | 0 | 3 | 3 | 0 | 0 | 80 | 80 |
| www.lojalotusgames.com.br | 0 | 0 | 3 | 3 | 0 | 0 | 19 | 19 |
| www.bazardebagda.com.br | 0 | 0 | 3 | 3 | 0 | 0 | 14 | 14 |
| magic.gg | 2 | 0 | 0 | 2 | 229 | 0 | 0 | 229 |
| hivegames.at | 2 | 0 | 0 | 2 | 12 | 0 | 0 | 12 |
| eventforge.online | 2 | 0 | 0 | 2 | 18 | 0 | 0 | 18 |
| e4cards.com | 2 | 0 | 0 | 2 | 18 | 0 | 0 | 18 |
| www.hivegames.at | 2 | 0 | 0 | 2 | 15 | 0 | 0 | 15 |
| mtgsuomi.fi | 2 | 0 | 0 | 2 | 14 | 0 | 0 | 14 |
| www.alaragames.se | 1 | 0 | 1 | 2 | 9 | 0 | 10 | 19 |
| x.com | 2 | 0 | 0 | 2 | 34 | 0 | 0 | 34 |
| web.facebook.com | 1 | 0 | 1 | 2 | 5 | 0 | 9 | 14 |
| drive.google.com | 1 | 0 | 1 | 2 | 5 | 0 | 10 | 15 |
| www.tofopolis.com | 2 | 0 | 0 | 2 | 18 | 0 | 0 | 18 |
| youtu.be | 1 | 0 | 1 | 2 | 9 | 0 | 5 | 14 |
| keystone-cards-and-games.myshopify.com | 2 | 0 | 0 | 2 | 10 | 0 | 0 | 10 |
| app.getoccasion.com | 2 | 0 | 0 | 2 | 18 | 0 | 0 | 18 |
| bit.ly | 2 | 0 | 0 | 2 | 12 | 0 | 0 | 12 |
| impactgamingcenter.gg | 2 | 0 | 0 | 2 | 18 | 0 | 0 | 18 |
| www.apexgaming.gg | 2 | 0 | 0 | 2 | 26 | 0 | 0 | 26 |
| article.hareruyamtg.com | 2 | 0 | 0 | 2 | 18 | 0 | 0 | 18 |
| commandfest.4seasonstournaments.com | 0 | 1 | 1 | 2 | 0 | 5 | 10 | 15 |
| troll2jeux.com | 0 | 0 | 2 | 2 | 0 | 0 | 10 | 10 |
| artefacts.gg | 0 | 0 | 2 | 2 | 0 | 0 | 19 | 19 |
| liganextdraw.com.br | 0 | 0 | 2 | 2 | 0 | 0 | 12 | 12 |
| geeksheaven.de | 0 | 0 | 2 | 2 | 0 | 0 | 9 | 9 |
| cdfdce.fr | 0 | 0 | 2 | 2 | 0 | 0 | 32 | 32 |
| www.diceanddrink.fr | 0 | 0 | 2 | 2 | 0 | 0 | 19 | 19 |
| www.najada.games | 0 | 0 | 2 | 2 | 0 | 0 | 13 | 13 |
| www.xplace.com.br | 0 | 0 | 2 | 2 | 0 | 0 | 11 | 11 |
| www.dc-series.de | 0 | 0 | 2 | 2 | 0 | 0 | 13 | 13 |
| i.postimg.cc | 0 | 0 | 2 | 2 | 0 | 0 | 18 | 18 |
| dragon-world.store | 0 | 0 | 2 | 2 | 0 | 0 | 11 | 11 |
| cartes-sur-table.s2.yapla.com | 0 | 0 | 2 | 2 | 0 | 0 | 18 | 18 |
| rebelforge.fr | 0 | 0 | 2 | 2 | 0 | 0 | 10 | 10 |
| cardxchange.shop | 0 | 0 | 2 | 2 | 0 | 0 | 14 | 14 |
| www.checkpointgallarateshop.com | 1 | 0 | 0 | 1 | 5 | 0 | 0 | 5 |
| www.flexogames.cl | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| www.capesandcrepes.com | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| www.vpd.fi | 1 | 0 | 0 | 1 | 5 | 0 | 0 | 5 |
| www.lapetitemalle.fr | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| www.rokesports.com | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| metagame.info | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| www.tier-1.games | 1 | 0 | 0 | 1 | 5 | 0 | 0 | 5 |
| www.theportlandgamestore.com | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| gamershaunt.com | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| link.tree | 1 | 0 | 0 | 1 | 5 | 0 | 0 | 5 |
| www.spielraum.co.at | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| shop.millenniumgames.com | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| spicerack.gg | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| kide.app | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| mtgscore.com | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| www.ttdcollectibles.com | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| www.magicakiba.it | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| anzmtg.com.au | 1 | 0 | 0 | 1 | 5 | 0 | 0 | 5 |
| www.homoludicus-granollers.org | 1 | 0 | 0 | 1 | 2 | 0 | 0 | 2 |
| www.elorcorojo.com | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| gameria.es | 1 | 0 | 0 | 1 | 2 | 0 | 0 | 2 |
| www.destinefantasy.games | 1 | 0 | 0 | 1 | 5 | 0 | 0 | 5 |
| apps.magicjudges.org | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| www.google.com | 1 | 0 | 0 | 1 | 5 | 0 | 0 | 5 |
| zadoys.ch | 1 | 0 | 0 | 1 | 5 | 0 | 0 | 5 |
| www.comicbuchversand.de | 1 | 0 | 0 | 1 | 5 | 0 | 0 | 5 |
| www.jk-entertainment.de | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| clubmagicnormand.com | 1 | 0 | 0 | 1 | 3 | 0 | 0 | 3 |
| unityleague.ch | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| dungeonstreet.com | 1 | 0 | 0 | 1 | 6 | 0 | 0 | 6 |
| cardshopsantaclara.com | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| www.dragonknightgames.com | 1 | 0 | 0 | 1 | 5 | 0 | 0 | 5 |
| www.ornithorynque.ch | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| www.millenniumgames.com | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| www.firestormgames.co.uk | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| keystonecardsandgames.com | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| www.mtggoldfish.com | 1 | 0 | 0 | 1 | 5 | 0 | 0 | 5 |
| fans.spiele-pyrami.de | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| boarshatgaming.com | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| mtgnearme.com | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| www.cardsofparadise.com.br | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| www.patreon.com | 1 | 0 | 0 | 1 | 9 | 0 | 0 | 9 |
| reset-bar.ch | 1 | 0 | 0 | 1 | 5 | 0 | 0 | 5 |
| mtgdecks.net | 0 | 1 | 0 | 1 | 0 | 9 | 0 | 9 |
| torneitoptraders.com | 0 | 1 | 0 | 1 | 0 | 11 | 0 | 11 |
| themythicstore.com | 0 | 1 | 0 | 1 | 0 | 9 | 0 | 9 |
| www.spiteplays.com | 0 | 1 | 0 | 1 | 0 | 9 | 0 | 9 |
| spelltable.wizards.com | 0 | 1 | 0 | 1 | 0 | 5 | 0 | 5 |
| re-collect.co.uk | 0 | 1 | 0 | 1 | 0 | 5 | 0 | 5 |
| www.vaultcardshop.com | 0 | 1 | 0 | 1 | 0 | 9 | 0 | 9 |
| impactreturns.com | 0 | 1 | 0 | 1 | 0 | 17 | 0 | 17 |
| www.meepleacademy.com | 0 | 0 | 1 | 1 | 0 | 0 | 4 | 4 |
| www.mtgprime.fr | 0 | 0 | 1 | 1 | 0 | 0 | 66 | 66 |
| www.mysteregame.com | 0 | 0 | 1 | 1 | 0 | 0 | 3 | 3 |
| ark-games.fr | 0 | 0 | 1 | 1 | 0 | 0 | 9 | 9 |
| apothicarte.com | 0 | 0 | 1 | 1 | 0 | 0 | 10 | 10 |
| www.offworldoutpost.co.uk | 0 | 0 | 1 | 1 | 0 | 0 | 5 | 5 |
| nantes.ludotrotter.com | 0 | 0 | 1 | 1 | 0 | 0 | 9 | 9 |
| yannickthegathering.com | 0 | 0 | 1 | 1 | 0 | 0 | 6 | 6 |
| www.cernyrytir.cz | 0 | 0 | 1 | 1 | 0 | 0 | 5 | 5 |
| luma.com | 0 | 0 | 1 | 1 | 0 | 0 | 4 | 4 |
| www.cartarennes.fr | 0 | 0 | 1 | 1 | 0 | 0 | 3 | 3 |
| www.epicgame.com.br | 0 | 0 | 1 | 1 | 0 | 0 | 6 | 6 |
| www.supernovahobbystore.com.br | 0 | 0 | 1 | 1 | 0 | 0 | 9 | 9 |
| lantredepo.com | 0 | 0 | 1 | 1 | 0 | 0 | 4 | 4 |
| www.magic-ville.com | 0 | 0 | 1 | 1 | 0 | 0 | 3 | 3 |
| mcb-legacy31.ddns.net | 0 | 0 | 1 | 1 | 0 | 0 | 10 | 10 |
| www.blackgamehouse.com.br | 0 | 0 | 1 | 1 | 0 | 0 | 8 | 8 |
| mcatlanta.mtgfestivals.com | 0 | 0 | 1 | 1 | 0 | 0 | 9 | 9 |
| www.as2pik.com | 0 | 0 | 1 | 1 | 0 | 0 | 9 | 9 |
| www.toledogameroom.com | 0 | 0 | 1 | 1 | 0 | 0 | 5 | 5 |
| mcvegas.mtgfestivals.com | 0 | 0 | 1 | 1 | 0 | 0 | 9 | 9 |
| www.guyajeux-salon.fr | 0 | 0 | 1 | 1 | 0 | 0 | 9 | 9 |
| facebook.com | 0 | 0 | 1 | 1 | 0 | 0 | 4 | 4 |
| citycomics.de | 0 | 0 | 1 | 1 | 0 | 0 | 2 | 2 |
| www.play-in.com | 0 | 0 | 1 | 1 | 0 | 0 | 9 | 9 |
| m.twitch.tv | 0 | 0 | 1 | 1 | 0 | 0 | 9 | 9 |
| www.cardmarket.com | 0 | 0 | 1 | 1 | 0 | 0 | 9 | 9 |
| www.goupiya.com | 0 | 0 | 1 | 1 | 0 | 0 | 3 | 3 |
| www.moxfield.com | 0 | 0 | 1 | 1 | 0 | 0 | 5 | 5 |
| www.godsgeek.com.br | 0 | 0 | 1 | 1 | 0 | 0 | 9 | 9 |
| cartooncorp.es | 0 | 0 | 1 | 1 | 0 | 0 | 3 | 3 |
| dragon-world.cz | 0 | 0 | 1 | 1 | 0 | 0 | 9 | 9 |
