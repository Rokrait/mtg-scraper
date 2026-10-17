SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c

# Cardmarket buying workflow (see README "Cardmarket buying workflow").
#   make add LIST=export/new2.txt      update prices, plan, put it in the cart
# LIST is a wants file (`qty name` lines) or a Cardmarket links file; the
# kind is detected from the content. ARGS are passed to the script.

PYTHON ?= $(CURDIR)/.venv/bin/python
RUN := PYTHONPATH=$(CURDIR) $(PYTHON)
DB ?= var/output/cardmarket_offers.db
SHIPPING ?= 3.5
PLANS := var/output/plans
# One cart fill JSON per list put into the cart; plans are priced on top of them.
CART := var/output/cart
CDP_PORT ?= 9222
CHROME ?= /Applications/Google Chrome.app/Contents/MacOS/Google Chrome
CHROME_PROFILE ?= $(CURDIR)/var/cardmarket-chrome-profile
CDP := http://127.0.0.1:$(CDP_PORT)

NAME = $(basename $(notdir $(LIST)))
LIST_FLAG = $$(grep -qs 'cardmarket\.com/' "$(LIST)" && echo --links-file || echo --wants-file)

.DEFAULT_GOAL := help
.PHONY: help chrome check-list scrape refresh plan cart add empty-cart cart-bought cart-status test

help:
	@echo "Cardmarket buying workflow (LIST = wants or links file)"
	@echo
	@echo "  make add LIST=export/new2.txt      update prices + plan + put in cart"
	@echo "  make scrape LIST=export/new2.txt   scrape a list (new list, or resume)"
	@echo "  make refresh LIST=export/new2.txt  update prices (re-reads data older than 1 h)"
	@echo "  make plan LIST=export/new2.txt     cheapest sellers, on top of the cart"
	@echo "  make cart LIST=export/new2.txt     put the plan into the cart"
	@echo "  make cart-status                   lists in the cart"
	@echo "  make empty-cart                    empty the cart"
	@echo "  make cart-bought                   after buying: forget the cart contents"
	@echo "  make chrome                        start the scraper Chrome"
	@echo "  make test"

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

plan: check-list
	@mkdir -p $(PLANS)
	@on_top=""; for fill in $(CART)/*.json; do \
		[ -e "$$fill" ] && on_top="$$on_top --on-top-of $$fill"; \
	done; \
	[ -n "$$on_top" ] && echo "Planning on top of the cart:$${on_top//--on-top-of/}"; \
	$(RUN) scripts/shopping_wizard.py $(LIST_FLAG) "$(LIST)" --db $(DB) --shipping-from-db \
		--shipping $(SHIPPING) $$on_top --output $(PLANS)/$(NAME).json $(ARGS)

cart: check-list chrome
	@[ -f $(PLANS)/$(NAME).json ] || { echo "error: no plan yet; run: make plan LIST=$(LIST)" >&2; exit 2; }
	@mkdir -p $(CART)
	@allow=""; compgen -G "$(CART)/*.json" >/dev/null && allow=--allow-nonempty-cart; \
	$(RUN) scripts/cardmarket_cart.py --plan $(PLANS)/$(NAME).json --db $(DB) \
		--chrome-cdp-url $(CDP) $$allow --source $(NAME) \
		--output $(CART)/$(NAME)-$$(date +%Y%m%d-%H%M%S).json $(ARGS)

add: refresh plan cart

cart-status:
	@if compgen -G "$(CART)/*.json" >/dev/null; then \
		echo "In the cart (fills priced into new plans):"; ls -1 $(CART)/*.json; \
	else echo "No lists recorded in the cart."; fi

empty-cart: chrome
	$(RUN) scripts/cardmarket_cart.py --empty-cart --db $(DB) --chrome-cdp-url $(CDP)
	@$(MAKE) --no-print-directory cart-bought

# The cart was bought or emptied: archive the fills so plans start from scratch.
cart-bought:
	@if compgen -G "$(CART)/*.json" >/dev/null; then \
		archive=$(CART)/archive/$$(date +%Y%m%d-%H%M%S); mkdir -p $$archive; \
		mv $(CART)/*.json $$archive/; echo "Cart contents archived to $$archive"; \
	else echo "No lists recorded in the cart."; fi

test:
	$(RUN) -m pytest -q tests --deselect tests/test_bulk.py::test_download
