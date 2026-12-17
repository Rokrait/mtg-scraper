set shell := ["bash", "-eu", "-o", "pipefail", "-c"]

# Thin wrappers around the Makefile targets (run from mtg-scraper/).
# A list is a wants file (`qty name` lines or `qty;name[;link]` rows) or a
# Cardmarket links file. `scrape` fills the offers DB; `plan` runs the wizard.

default:
    @just --list

# Update prices, plan the cheapest sellers and put the list into the cart: `just add export/new2.txt`
add list *args:
    make --no-print-directory add LIST="{{list}}" ARGS="{{args}}"

# Scrape a list (a new list reads every printing; resumes an interrupted run)
scrape list *args:
    make --no-print-directory scrape LIST="{{list}}" ARGS="{{args}}"

# Update the prices of a list (re-reads data older than 1 h, cheapest printings only)
refresh list *args:
    make --no-print-directory refresh LIST="{{list}}" ARGS="{{args}}"

# Cheapest total of a list from an empty cart (no Chrome): `just price export/precon-pick.csv`
price list *args:
    make --no-print-directory price LIST="{{list}}" ARGS="{{args}}"

# Cheapest sellers for a list, priced on top of what is in the cart right now
plan list *args:
    make --no-print-directory plan LIST="{{list}}" ARGS="{{args}}"

# Put the list's plan into the cart (run `just plan` first)
cart list *args:
    make --no-print-directory cart LIST="{{list}}" ARGS="{{args}}"

# Plan + fill in up to 3 rounds from an empty cart, re-planning after a shipping surprise; keeps the cheapest real cart
best list *args:
    make --no-print-directory best LIST="{{list}}" ARGS="{{args}}"

# Empty the cart, plan again with the shipping just learned, fill again: `just replan export/new3.csv --exclude-seller NeuesLeben`
replan list *args:
    make --no-print-directory replan LIST="{{list}}" ARGS="{{args}}"

# Planned vs real of every cart fill (`just history export/new3.csv` for one list, `just history --run 5` for one run)
history *args:
    make --no-print-directory history ARGS="{{args}}"

# Shipping seen per seller country (`just shipping --sellers --country Austria`)
shipping *args:
    make --no-print-directory shipping ARGS="{{args}}"

# What is in the Cardmarket cart right now
cart-status:
    make --no-print-directory cart-status

# Empty the Cardmarket cart
empty-cart:
    make --no-print-directory empty-cart

# Start the scraper Chrome (own profile, port 9222) if it is not running
chrome:
    make --no-print-directory chrome

# Export your Cardmarket wants lists to export/<DDMMYY>/<list>.json: `just wants` (all) or `just wants Wishlist new`
wants *lists:
    make --no-print-directory wants LISTS="{{lists}}"

# Export just the "Wishlist" wants list to export/<DDMMYY>/Wishlist.json
wishlist:
    make --no-print-directory wants LISTS="Wishlist"

# One-time: copy your normal Chrome profile (Cardmarket login) into the scraper profile; quit Chrome first
wants-profile:
    make --no-print-directory wants-profile

test:
    make --no-print-directory test

# Price every precon product with the Shopping Wizard's buyer filters (resumable):
# `just precon-prices --launch-chrome --refresh-catalog`
precon-prices *args:
    make --no-print-directory precon-prices ARGS="{{args}}"

# EDHREC: scrape every card of the mtg-db (1 req/s, resumable): `just edhrec-cards`, test: `just edhrec-cards --limit 25 --shuffle 1`
# `just edhrec-cards -f` forces a re-scrape of every existing page (`--force`, synonym `--refresh`)
edhrec-cards *args:
    make --no-print-directory edhrec-cards ARGS="{{args}}"

# EDHREC: scrape every tag page incl. colour and budget/expensive variants (resumable, -f to force all)
edhrec-tags *args:
    make --no-print-directory edhrec-tags ARGS="{{args}}"

# EDHREC: only the tag pages EDHREC lists in its sitemap (about 10.5k, skips the generated URLs)
edhrec-tags-sitemap *args:
    make --no-print-directory edhrec-tags-sitemap ARGS="{{args}}"

# EDHREC: only the extra card-list tags (all-mana-rocks, game-changers); no limit by default, -f/--refresh for a fresh rescrape
edhrec-extra-tags *args:
    make --no-print-directory edhrec-extra-tags ARGS="{{args}}"

# EDHREC: progress of both crawls (done / missing / remaining)
edhrec-status:
    make --no-print-directory edhrec-status

# EDHREC: upsert the scraped cards and tag pages into mtg-db data/providers/providers.db (safe to rerun)
edhrec-ingest *args:
    cd ../mtg-db && python3 -m mtg_artdb ingest-edhrec {{args}}
