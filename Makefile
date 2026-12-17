SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c

# Cardmarket buying workflow (see README "Cardmarket buying").
#   make add LIST=export/new2.txt      update prices, plan, put it in the cart
# LIST is a wants file (`qty name` lines or `qty;name[;link]` rows) or a
# Cardmarket links file; the kind is detected from the content. ARGS are
# passed to the script.

PYTHON ?= $(CURDIR)/.venv/bin/python
RUN := PYTHONPATH=$(CURDIR) $(PYTHON)
DB ?= var/output/cardmarket_offers.db
SHIPPING ?= 3.5
PLANS := var/output/plans
# What is in the Cardmarket cart, read live before every plan, and the cart fills.
CART := var/output/cart
CDP_PORT ?= 9222
CHROME ?= /Applications/Google Chrome.app/Contents/MacOS/Google Chrome
CHROME_PROFILE ?= $(CURDIR)/var/cardmarket-chrome-profile
CDP := http://127.0.0.1:$(CDP_PORT)

# Plans and cart fills are named after the list; a list in a subfolder (the dated
# `export/051126/new.json`, a folder starting with a digit) is prefixed with it
# (`051126-new`), like mtg/deck/list_name.py.
LIST_DIR = $(notdir $(patsubst %/,%,$(dir $(LIST))))
NAME = $(if $(filter 0% 1% 2% 3% 4% 5% 6% 7% 8% 9%,$(LIST_DIR)),$(LIST_DIR)-)$(basename $(notdir $(LIST)))
# JSON and semicolon rows are wants lists; pure links use --links-file.
LIST_FLAG = $$(if [ "$(suffix $(LIST))" = ".json" ]; then echo --wants-file; elif grep -v '^[[:space:]]*\#' "$(LIST)" | grep -q ';'; then echo --wants-file; elif grep -qs 'cardmarket\.com/' "$(LIST)"; then echo --links-file; else echo --wants-file; fi)

.DEFAULT_GOAL := help
.PHONY: help chrome wants wants-profile check-list scrape refresh price plan cart add best replan history shipping empty-cart cart-status test precon-prices

help:
	@echo "Cardmarket buying workflow (LIST = wants file or links file)"
	@echo "  wants: 'qty name' lines or 'qty;name[;link]' rows"
	@echo "  links: one Cardmarket URL per line"
	@echo "  The same recipes are available as: just scrape|refresh|plan|cart|add|..."
	@echo
	@echo "  make add LIST=export/new2.txt      update prices + plan + put in cart"
	@echo "  make scrape LIST=export/new2.txt   scrape a list (new list, or resume)"
	@echo "  make refresh LIST=export/new2.txt  update prices (re-reads data older than 1 h)"
	@echo "  make price LIST=export/new2.txt    cheapest total from an empty cart (no Chrome, no cart)"
	@echo "  make plan LIST=export/new2.txt     cheapest sellers, on top of the current cart"
	@echo "  make cart LIST=export/new2.txt     put the plan into the cart"
	@echo "  make best LIST=export/new2.txt     plan + fill in up to 3 rounds, keep the cheapest"
	@echo "  make replan LIST=export/new2.txt   empty the cart, plan again, fill it again"
	@echo "  make history [ARGS=export/new2.txt] planned vs real of every cart fill"
	@echo "  make shipping                      shipping seen per seller country"
	@echo "  make cart-status                   what is in the cart now"
	@echo "  make empty-cart                    empty the cart"
	@echo "  make chrome                        start the scraper Chrome"
	@echo "  make wants [LISTS=\"Wishlist new\"]  export your Cardmarket wants lists to export/<DDMMYY>/<list>.json"
	@echo "  make wants-profile                 copy your real Chrome profile (login), quit Chrome first"
	@echo "  make test"
	@echo "  make precon-prices ARGS=\"--launch-chrome --refresh-catalog\"  price precons with the wizard filters"

# Price every precon product with the Shopping Wizard's buyer filters (resumable);
# ARGS go to scripts/scrape_cardmarket_precon_prices.py.
precon-prices:
	$(RUN) scripts/scrape_cardmarket_precon_prices.py $(ARGS)

# The scraper's own Chrome (profile + port 9222); log in to Cardmarket once.
chrome:
	@if curl -fsS "$(CDP)/json/version" >/dev/null 2>&1; then \
		curl -fsS "$(CDP)/json/list" | grep -q '"type": "page"' \
			|| curl -fsS -X PUT "$(CDP)/json/new?https://www.cardmarket.com/en/Magic" >/dev/null; \
	else \
		echo "Starting the scraper Chrome ($(CHROME_PROFILE))"; \
		nohup "$(CHROME)" --remote-debugging-port=$(CDP_PORT) --user-data-dir="$(CHROME_PROFILE)" \
			--no-first-run --no-default-browser-check https://www.cardmarket.com/en/Magic \
			>/dev/null 2>&1 & \
		for _ in $$(seq 1 30); do curl -fsS "$(CDP)/json/version" >/dev/null 2>&1 && break; sleep 1; done; \
	fi

# Export the signed-in Cardmarket wants lists to export/<DDMMYY>/<list>.json (+ report json).
# LISTS = space-separated list names (default: every list). ARGS go to the script
# (a later --export-dir in ARGS overrides the dated folder).
wants: chrome
	$(RUN) scripts/scrape_cardmarket_wants.py --browser --chrome-cdp-url $(CDP) \
		$(foreach l,$(LISTS),--list "$(l)") \
		--export-dir "export/$$(date +%d%m%y)" \
		--output var/output/cardmarket_wants.json $(ARGS)

# One-time: copy your normal Chrome profile (logins) into the scraper profile.
wants-profile:
	$(RUN) scripts/scrape_cardmarket_wants.py --copy-chrome-profile $(ARGS)

check-list:
	@if [ -z "$(LIST)" ] || [ ! -f "$(LIST)" ]; then \
		echo "error: LIST=<file> is required and must exist, e.g. LIST=export/new2.txt" >&2; exit 2; \
	fi

scrape: check-list chrome
	$(RUN) scripts/scrape_cardmarket_offers.py $(LIST_FLAG) "$(LIST)" --db $(DB) \
		--chrome-cdp-url $(CDP) $(ARGS)

refresh: check-list chrome
	$(RUN) scripts/scrape_cardmarket_offers.py $(LIST_FLAG) "$(LIST)" --db $(DB) \
		--chrome-cdp-url $(CDP) --max-age-hours 1 $(ARGS)

# Cheapest total of a list as if the cart were empty: compares lists (decks vs
# singles) with the scraped offers; needs neither Chrome nor the cart.
price: check-list
	@mkdir -p $(PLANS)
	$(RUN) scripts/shopping_wizard.py $(LIST_FLAG) "$(LIST)" --db $(DB) --shipping-from-db \
		--shipping $(SHIPPING) --output $(PLANS)/$(NAME).price.json $(ARGS)

# Reads the real cart first: sellers already in it ship for free.
plan: check-list chrome
	@mkdir -p $(PLANS) $(CART)
	@$(RUN) scripts/cardmarket_cart.py --snapshot $(CART)/current.json --chrome-cdp-url $(CDP) \
		2>/dev/null
	$(RUN) scripts/shopping_wizard.py $(LIST_FLAG) "$(LIST)" --db $(DB) --shipping-from-db \
		--shipping $(SHIPPING) --on-top-of $(CART)/current.json \
		--output $(PLANS)/$(NAME).json $(ARGS)

cart: check-list chrome
	@[ -f $(PLANS)/$(NAME).json ] || { echo "error: no plan yet; run: make plan LIST=$(LIST)" >&2; exit 2; }
	@mkdir -p $(CART)
	$(RUN) scripts/cardmarket_cart.py --plan $(PLANS)/$(NAME).json --db $(DB) \
		--chrome-cdp-url $(CDP) --allow-nonempty-cart --source $(NAME) --list "$(LIST)" \
		--output $(CART)/fill-$(NAME)-$$(date +%Y%m%d-%H%M%S).json $(ARGS)

add: refresh plan cart

# Plan + fill in rounds (empty cart first); a shipping surprise triggers another
# round, the cheapest real cart is kept. ARGS: --rounds N, wizard options.
best: check-list chrome
	@mkdir -p $(PLANS) $(CART)
	$(RUN) scripts/cardmarket_best_cart.py $(LIST_FLAG) "$(LIST)" --db $(DB) \
		--shipping $(SHIPPING) --chrome-cdp-url $(CDP) --name $(NAME) \
		--plans-dir $(PLANS) --cart-dir $(CART) $(ARGS)

# After a shipping surprise: the DB knows the real prices now, so plan again
# from an empty cart. ARGS go to the wizard (e.g. --exclude-seller NeuesLeben).
replan: check-list chrome
	$(RUN) scripts/cardmarket_cart.py --empty-cart --db $(DB) --chrome-cdp-url $(CDP)
	@$(MAKE) --no-print-directory plan LIST="$(LIST)" ARGS="$(ARGS)"
	@$(MAKE) --no-print-directory cart LIST="$(LIST)" ARGS=""

history:
	@$(RUN) scripts/cart_history.py --db $(DB) $(ARGS)

shipping:
	@$(RUN) scripts/cart_history.py --db $(DB) --shipping $(ARGS)

cart-status: chrome
	@$(RUN) scripts/cardmarket_cart.py --snapshot $(CART)/current.json --chrome-cdp-url $(CDP) \
		2>/dev/null

empty-cart: chrome
	$(RUN) scripts/cardmarket_cart.py --empty-cart --db $(DB) --chrome-cdp-url $(CDP)

test:
	$(RUN) -m pytest -q tests --deselect tests/test_bulk.py::test_download

# EDHREC metadata (cards from the mtg-db, tag pages from edhrec-links.tsv), 1 request/s.
# Resumable: finished pages are skipped. ARGS go to scripts/scrape_edhrec.py
# (e.g. ARGS="--limit 25 --shuffle 1", --retry-missing, -f/--force, --delay 2).
EDHREC_OUT := var/output/edhrec

edhrec-cards:
	@mkdir -p $(EDHREC_OUT)
	$(RUN) scripts/scrape_edhrec.py --db-cards $(ARGS) 2>&1 | tee -a $(EDHREC_OUT)/cards.log

edhrec-tags:
	@mkdir -p $(EDHREC_OUT)
	$(RUN) scripts/scrape_edhrec.py --all-tags $(ARGS) 2>&1 | tee -a $(EDHREC_OUT)/tags.log

edhrec-tags-sitemap:
	@$(MAKE) --no-print-directory edhrec-tags ARGS="--sitemap-only $(ARGS)"

# Only all-mana-rocks and game-changers, no limit by default; -f/--refresh for a fresh rescrape.
edhrec-extra-tags:
	@mkdir -p $(EDHREC_OUT)
	$(RUN) scripts/scrape_edhrec.py --extra-tags $(ARGS) 2>&1 | tee -a $(EDHREC_OUT)/tags.log

edhrec-status:
	@$(RUN) scripts/scrape_edhrec.py --status $(ARGS)

edhrec-ingest:
	cd ../mtg-db && python3 -m mtg_artdb ingest-edhrec $(ARGS)
