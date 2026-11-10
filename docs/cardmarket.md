# Cardmarket (detailed)

Detailed reference for the Cardmarket scrapers and the shopping wizard (the wizard's
full usage guide is [`shopping-wizard.md`](shopping-wizard.md)).
For the short workflow and the `just`/`make` commands, see the
[README](../README.md#cardmarket-buying-scrape--plan--cart).

## List formats

A **wants file** uses `qty name` lines (all printings) or semicolon rows,
`qty;name[;link]`. The semicolon form allows commas in card names and pins the
printing with a Cardmarket link; leave the link out to search every expansion:

```
2;Boromir, Warden of the Tower;https://www.cardmarket.com/en/Magic/Products/Singles/The-Lord-of-the-Rings-Tales-of-Middle-earth/Boromir-Warden-of-the-Tower
1;Containment Priest;https://www.cardmarket.com/en/Magic/Products/Singles/Core-Set-2021/Containment-Priest
4;Lavinia, Azorius Renegade
4;Nix
```

A **links file** has one Cardmarket URL per line (an optional `qty` or `qtyx`
prefix also works); a repeated link is one more copy:

```
2 https://www.cardmarket.com/en/Magic/Products/Singles/The-Hobbit/Wood-Elves
https://www.cardmarket.com/en/Magic/Cards/Gauntlets-of-Light
```

A **JSON wants file** (`.json`) can group alternative printings into one
demand. The wanted copies may be bought from any of the listed printings, in
any mix:

```json
{
  "cards": [
    {
      "name": "Snakeskin Veil",
      "quantity": 4,
      "printings": [
        "https://www.cardmarket.com/en/Magic/Products/Singles/Mystical-Archive/Snakeskin-Veil-V1",
        "https://www.cardmarket.com/en/Magic/Products/Singles/Mystical-Archive/Snakeskin-Veil-V3"
      ]
    },
    {"name": "Nix", "quantity": 4}
  ]
}
```

`quantity` defaults to `1`. Without `printings` the card is searched across
every expansion, like a `qty name` row; one URL pins one exact printing, and
several URLs form the alternative group. A top-level list is also accepted.
The same `|` separator works in a semicolon row or links file:
`4;Snakeskin Veil;url-V1|url-V3`.

## Cardmarket preconstructed-product availability

[`scripts/scrape_cardmarket_precons.py`](../scripts/scrape_cardmarket_precons.py)
discovers every expansion from Cardmarket's `idExpansion` filter and records
every currently available product under the physical **Preconstructed Decks**
category. It keeps expansions with no matching product, so Commander-only
expansions are not accidentally dropped, and follows Cardmarket's `site` page
parameter when an expansion has more than 30 results.

Use the captured catalog page for expansion discovery, then scrape the filtered
expansion pages with a browser if Cardmarket rejects ordinary HTTP requests:

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precons.py \
  --catalog-html "../mtg-db/data/precon-source/cardmarket/page1/Preconstructed Decks _ Cardmarket.html" \
  --browser \
  --output var/output/cardmarket_preconstructed_decks.json
```

The browser mode launches the installed Google Chrome executable, not
Playwright's bundled test Chromium. It detects the usual macOS/Linux Chrome
locations automatically; use `--chrome-executable` to override the path.
When using `--browser-profile`, close that Chrome profile before starting the
scraper so Chrome does not hold its profile lock.

To use the exact Chrome window that is already open, start Chrome once with
remote debugging enabled, then attach with `--chrome-cdp-url`. On macOS:

```bash
osascript -e 'tell application "Google Chrome" to quit'
mkdir -p "/Users/josh_mac/personal/mtg/mtg-scraper/var/cardmarket-chrome-profile"
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --remote-debugging-port=9222 \
  --user-data-dir="/Users/josh_mac/personal/mtg/mtg-scraper/var/cardmarket-chrome-profile"
```

Recent Chrome versions require the non-default data directory for remote
debugging. This opens the installed Chrome application with a persistent
Cardmarket-specific profile, where the Cloudflare verification can be stored.

Then run the scraper with:

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precons.py \
  --browser \
  --chrome-cdp-url http://127.0.0.1:9222 \
  --browser-wait 10 \
  --challenge-wait 300 \
  --output var/output/cardmarket_preconstructed_decks.json
```

CDP mode reuses an existing non-`chrome://` tab and does not open another
Chrome instance. The scraper will navigate that tab to each expansion, so it
is visible for manual Cloudflare verification.

Alternatively, let the scraper manage its own installed Chrome session. It
launches a dedicated persistent profile, waits for Cloudflare verification,
scrapes all expansions, and closes only the Chrome process it launched:

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precons.py \
  --launch-chrome \
  --browser-wait 10 \
  --challenge-wait 300 \
  --delay 2 \
  --output var/output/cardmarket_preconstructed_decks.json
```

For a quick expansion-only inventory:

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_precons.py \
  --catalog-html "../mtg-db/data/precon-source/cardmarket/page1/Preconstructed Decks _ Cardmarket.html" \
  --discover-only \
  --output var/output/cardmarket_expansions.json
```

The normal full run writes one JSON file, with one entry per expansion. Each
entry contains that expansion's products, including an empty `products` list
when no matching product is currently available:

```json
{
  "expansions": [
    {
      "id": "1718",
      "name": "Aether Revolt",
      "url": "https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks?...",
      "pages": 1,
      "products": [
        {
          "name": "\"Ajani, Valiant Protector\" Planeswalker Deck",
          "price_from": "13,00 €",
          "price_eur": 13.0,
          "available": true
        }
      ]
    }
  ]
}
```

There is no duplicate top-level product list and no separate JSON file per
expansion. Cardmarket may return HTTP 403 or a browser challenge; in that case use `--browser-profile` with a normal
Chromium profile that can open Cardmarket, and keep the request delay enabled.
The output is written as a resumable checkpoint after every expansion. Each
expansion has a `scraped` flag; rerunning the same command skips expansions
already marked `true`. Use `--fresh` to ignore the existing checkpoint.
The browser scraper waits five seconds after each expansion/page navigation
before reading the rendered product grid. Increase this when Cloudflare or
Cardmarket is slow, for example with `--browser-wait 10`.

In headed mode, if Cloudflare appears, the browser remains open for manual
verification for up to three minutes. Increase that window with
`--challenge-wait 300` if needed. Headless mode cannot complete a manual
challenge.

## Cardmarket seller offers search

[`scripts/scrape_cardmarket_user_offers.py`](../scripts/scrape_cardmarket_user_offers.py)
searches one or more sellers' **Singles** offers for a wants list in a single
browser session (so the Cloudflare check is solved once) and reports, per card,
which seller has it, how many copies, and for how much. The JSON output contains
a per-card seller matrix plus a **buying plan** grouped by seller.

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_user_offers.py \
  --user-url "https://www.cardmarket.com/en/Magic/Users/cernyrytir/Offers/Singles" \
  --user-url "https://www.cardmarket.com/en/Magic/Users/SomeOtherShop/Offers/Singles" \
  --user SomeThirdShop \
  --filter idLanguages=1 --filter condition=5 --filter sortBy=price_asc \
  --wants-file wants.txt \
  --launch-chrome \
  --output var/output/cardmarket_user_offers.json
```

`--user-url` and `--user` are repeatable and can be mixed; `--users-file FILE`
reads one seller URL or username per line (`-` = stdin). The filters are exactly
the seller-page query parameters, so you can also paste a whole filtered URL with
`--user-url` and drop `--filter`. A wants file is one card per line with an
optional leading quantity (tab or spaces):

```text
3	Vines of Vastwood
1	Naturalize
	1	Archon of Falling Stars
```

`--wants` accepts the list inline and `--card "3 Vines of Vastwood"` (repeatable)
adds single entries. Cardmarket search is fuzzy, so each result is tagged with
`name_match`; the availability totals only count name matches. In the plan each
card is assigned to the cheapest seller that can cover the wanted quantity (or
the seller that covers the most when none can), and the per-seller blocks list
what to buy from each shop.

```json
{
  "sellers": ["cernyrytir", "SomeOtherShop"],
  "cards": [
    {
      "query": "Vines of Vastwood", "wanted": 3, "available": true,
      "best_seller": "cernyrytir", "best_total_eur": 5.97,
      "sellers": [
        { "seller": "cernyrytir", "available_copies": 16, "cheapest_total_eur": 5.97, "enough": true, "offers": [] },
        { "seller": "SomeOtherShop", "available_copies": 0, "cheapest_total_eur": null, "enough": false, "offers": [] }
      ]
    }
  ],
  "plan": {
    "sellers": [
      { "seller": "cernyrytir", "items": [{ "query": "Vines of Vastwood", "take": 3, "unit_eur": 1.99, "total_eur": 5.97 }], "total_eur": 5.97, "cards": 1 }
    ],
    "total_eur": 5.97, "cards_covered": 1, "cards_missing": 0
  }
}
```

The seller page is Cloudflare-protected like the precon catalog, so use
`--launch-chrome` (or `--browser-profile`) and solve the "verify you are human"
challenge in the open window. `--launch-chrome` runs on
`var/cardmarket-chrome-profile`, a **separate** profile — so it starts light and
without your cookies. To reuse your normal Chrome (dark theme, logins and any
existing Cloudflare clearance), copy that profile once:

```bash
# 1. quit Chrome completely, then copy your real profile
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_user_offers.py \
  --copy-chrome-profile
# 2. run on the copied profile (Cloudflare via --launch-chrome)
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_user_offers.py \
  --user-url "https://www.cardmarket.com/en/Magic/Users/cernyrytir/Offers/Singles" \
  --filter idLanguages=1 --filter condition=5 --filter sortBy=price_asc \
  --wants-file wants.txt --launch-chrome \
  --output var/output/cardmarket_user_offers.json
```

`--copy-chrome-profile` refuses to run while Chrome is open or if the scraper
profile already exists; use `--reset-chrome-profile` to delete it and start over.
Both commands also accept `--chrome-user-data-dir`/`--chrome-source-profile`, and
the preconstructed-product scraper supports the same two flags. Use
`--dump-html DIR` to save the rendered pages when you need to verify the
offer-row markup. The mtg-builder **/market** page wraps this scraper in a
UI.

## Cardmarket wants list

[`scripts/scrape_cardmarket_wants.py`](../scripts/scrape_cardmarket_wants.py)
exports your signed-in Cardmarket **wants lists** (every list shown on
<https://www.cardmarket.com/en/Magic/Wants>) as wants files that feed directly
into the seller-offers search above — effectively Cardmarket's Shopping Wizard,
but limited to the sellers you choose.

```bash
# copy a logged-in Chrome profile once (quit Chrome first)
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_wants.py --copy-chrome-profile

# scrape every saved list; writes export/<list>.txt and one report json
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_wants.py \
  --launch-chrome --output var/output/cardmarket_wants.json

# …or only the lists named "new" and "next"
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_wants.py \
  --list new --list next --launch-chrome \
  --output var/output/cardmarket_wants.json

# then search your sellers for every wanted card in one list
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_user_offers.py \
  --user Iranoctis --user AnotherShop \
  --filter idLanguages=1 --filter condition=5 --filter sortBy=price_asc \
  --wants-file export/051126/new.json --launch-chrome \
  --output var/output/cardmarket_seller_search.json
```

The wants pages need a login. Use a Chrome profile that has your saved Cardmarket
password (copy your real one with `--copy-chrome-profile`): the scraper submits
the login form itself, because Chrome's password manager has already filled the
username/password fields. If nothing was saved, it opens the window and waits for
a manual login instead. It then discovers every list on the wants overview and
scrapes each list page (`/Magic/Wants/<id>`). `--list NAME` restricts the run to
the named list(s); `--name` adds a legacy `name=` filter; pass a single list URL
with `--url` to scrape just that list.

Each list is exported to `export/<DDMMYY>/<list>.json` (`just wants` creates the
dated folder; the file is rewritten on every run). It is a JSON wants file the
buying workflow reads directly (`just add export/051126/new.json`):

```json
{
  "list": "new",
  "cards": [
    {"name": "Nix", "quantity": 4},
    {"name": "Three Steps Ahead", "quantity": 4,
     "expansions": ["Outlaws of Thunder Junction", "Outlaws of Thunder Junction: Extras",
                    "Outlaws of Thunder Junction: Promos Version 1",
                    "Outlaws of Thunder Junction: Promos Version 2"],
     "printings": ["https://www.cardmarket.com/en/Magic/Products/Singles/Outlaws-of-Thunder-Junction/Three-Steps-Ahead",
                   "…-Extras/Three-Steps-Ahead", "…-Promos/Three-Steps-Ahead-V1", "…-Promos/Three-Steps-Ahead-V2"]}
  ],
  "unresolved": []
}
```

- **Any expansion** (`Any` on Cardmarket): just `name` and `quantity`; every printing counts.
- **Limited to expansions**: `printings` holds the exact product link of each
  expansion. The `quantity` copies may be bought from **any mix** of them (4 copies
  = 1 + 1 + 2, or 3 + 1, ...). A `... Version N` expansion maps to the `-VN` link.
- **Resolving**: expansion names are matched against `--db` (the offers DB) first;
  expansions it does not know are searched live on Cardmarket (`--no-live-search`
  skips that). A limited want that cannot be resolved is **never** exported as "any
  printing": it goes to `unresolved` (with a warning) and is not bought. If only some
  expansions resolve, the card keeps those and lists the rest under `missing`.
- `--export-format txt` writes the old `qty name` decklist instead (no expansions),
  `--export-dir DIR` changes the folder and `--no-export` skips it.
- `--output …json` writes the full report (per-list counts, `cards` with
  `expansions`); a non-`.json` `--output` writes the tab-separated `qty<TAB>name`
  form that feeds `scrape_cardmarket_user_offers.py --wants-file`.

## Cardmarket buying workflow (list → cart)

Scrape the market for a list, let the wizard pick the cheapest sellers, put the
plan into the Cardmarket cart, check it in Chrome and buy (or empty the cart).
Nothing is ever bought by the scripts.

A list is a **wants file** (`qty name` lines, or `qty;name[;link]` rows where a
row with a link buys only that printing and a row without one searches every
expansion) or a **links file** (one Cardmarket URL per line, a repeated link is
one more copy). `just`/`make` detect the kind from the content.

**Shortcuts** (`just` recipes calling the `Makefile` targets; run them in
`mtg-scraper/`):

```bash
just add export/new3.csv     # update prices + plan + put it into the cart
just scrape export/new3.csv  # only scrape (a new list reads every printing)
just refresh export/new3.csv # only update prices (data older than 1 h)
just price export/new3.csv   # cheapest total from an empty cart (no Chrome, no cart)
just plan export/new3.csv    # only plan → var/output/plans/new3.json
just cart export/new3.csv    # only put that plan into the cart
just best export/new3.csv    # plan + fill in up to 3 rounds, keep the cheapest
just replan export/new3.csv  # empty the cart, plan again, fill again
just history                 # planned vs real of every cart fill
just shipping                # shipping seen per seller country
just cart-status             # what is in the cart right now
just empty-cart              # empty the cart
just chrome                  # start the scraper Chrome
```

`make add LIST=export/new2.txt` etc. work the same; extra script options go
after the list (`just plan export/new2.txt --shipping 4`). `plan` first reads
the **real** Cardmarket cart (`cardmarket_cart.py --snapshot`) and prices the
list **on top of** it: sellers already in the cart ship for free and the total
is the extra cost; with an empty cart it is the full price. Buying or emptying
the cart in the browser needs no extra step. The commands below are what the
recipes run.

**0. Chrome.** Every step drives one debug Chrome with its own profile
(`var/cardmarket-chrome-profile`, port 9222) — not your normal Chrome. Start it
and log in to Cardmarket once (the login is kept in that profile):

```bash
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --remote-debugging-port=9222 \
  --user-data-dir="$PWD/var/cardmarket-chrome-profile" \
  https://www.cardmarket.com/en/Magic
```

The scripts attach to it and leave it open. (`--launch-chrome` also starts it
when it is not running, but then closes it again at the end.) The cart lives
on Cardmarket's server, so it also shows in any other browser logged in to the
same account.

**1. Scrape the list** — `qty name` lines (any printing) or Cardmarket links
(exact printings, a repeated link = one more copy):

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_offers.py --wants-file export/051126/new.json --launch-chrome
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_offers.py --links-file export/auction.txt --launch-chrome
```

A scrape reads each card's 5 cheapest expansions (`--max-expansions`, `0` = every
expansion; basic lands are skipped) and `--estimate` keeps anything scraped within 14
days. See [`shopping-wizard.md`](shopping-wizard.md) for all options. Running the
same command again later is a **price update**: only each card's 5 cheapest
printings are re-read (≈ 75 min), older snapshots are kept as price history.
Re-scrape shortly before filling the cart — offers sell out within hours, and
the cheapest ones first.

**2. Plan** — the cheapest set of sellers with real shipping (letter price per
country, tracked from 25 EUR, tracked-only sellers; learned from earlier carts):

```bash
PYTHONPATH=. .venv/bin/python scripts/shopping_wizard.py \
  --wants-file export/new.txt --shipping-from-db --shipping 3.5 \
  --output var/output/shopping_plan.json
```

(`--links-file export/auction.txt` instead of `--wants-file` for a links list.)

**3. Fill the cart:**

```bash
PYTHONPATH=. .venv/bin/python scripts/cardmarket_cart.py \
  --plan var/output/shopping_plan.json --output var/output/cart_fill.json
```

It refuses to start on a non-empty cart. Sold-out, short or dearer offers are
replaced from the live page where that costs at most 2 EUR more per copy; the
log lists what was replaced and what is still missing. At the end it prints
every shipment with Cardmarket's real shipping and stores those quotes (they
improve the next plan). Review the cart in Chrome and buy there.

**List check.** After the fill it compares what Cardmarket's cart page shows
for this fill's articles with the list: a `qty;name;link` row only counts
copies of exactly that printing, a name row the remaining copies in any
printing. A missing copy (an add refused with HTTP 403 — retried once after
20 s, `--retry-wait` — or a sold-out offer without a substitute), a wrong
printing or extra copies are logged as `List check:` warnings and stored with
the cart run (`just history` shows MISSING / EXTRA).

It then prints the plan next to the real cart per seller and warns about every
seller whose shipping is more than `--surprise` (0.25 EUR) above the plan — e.g.
an Austrian seller planned as a 1.75 letter that offers only a 6.85 tracked
letter. The DB knows that price from now on, so `just replan export/new3.csv`
(empty cart → plan → fill) usually finds a cheaper set of sellers;
`just replan export/new3.csv --exclude-seller NeuesLeben,Flotschy` leaves sellers
out (`--exclude-seller` is a `shopping_wizard.py` option). `replan` empties the
**whole** cart, including articles of other lists.

`just best export/new3.csv` does those rounds by itself (start with an empty
cart; `--rounds 3` by default): plan → fill → compare. A round whose cart holds
the whole list and costs what was planned ends it — the estimates were right, so any other combination
is dearer. After a surprise it empties the cart and plans again with the price
just learned; if that gives a plan already tried, the surprise sellers and the
sellers whose adds failed are left out. A cart that misses copies is never
final. At the end the cheapest real cart among those closest to the list is put
back in the cart and copied to
`var/output/plans/<list>.json`. Every round is a cart run in `just history`.

**Cart history.** Every fill is stored as a cart run (`cart_runs`,
`cart_run_shipments`, `cart_run_lines` in the offers DB): the list text, the plan
JSON (plans in `var/output/plans/` are overwritten by the next `just plan`), each
seller's planned goods/shipping next to the real shipment and offered methods,
and every card in the cart. `just history` lists the runs (planned vs real
totals, copies), `just history export/new3.csv` only that list's,
`just history --run 5` one run in detail. `just shipping` shows per seller
country (`--sellers` per seller, `--country Austria`) how often a cart below
25 EUR still went tracked, and the letter/tracked prices seen. The Trustee
Service fee (a few cents) is not read.

**4. Add another list on top of the cart** (e.g. to see what more cards cost
extra): scrape it (step 1), then plan it against the filled cart — sellers
already in the cart ship for free until their order reaches 25 EUR:

```bash
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_offers.py --wants-file export/new2.txt --launch-chrome
PYTHONPATH=. .venv/bin/python scripts/shopping_wizard.py \
  --wants-file export/new2.txt --shipping-from-db --shipping 3.5 \
  --on-top-of var/output/cart_fill.json --output var/output/plan_new2.json
PYTHONPATH=. .venv/bin/python scripts/cardmarket_cart.py \
  --plan var/output/plan_new2.json --allow-nonempty-cart --output var/output/cart_fill_new2.json
```

The plan's total is the **extra** cost. To leave cards out, remove them from
the list file first. Instead of a fill file, `cardmarket_cart.py --snapshot
var/output/cart.json` writes what is in the cart right now in the same format
(that is what `just plan` uses).

**5. Empty the cart** when you do not buy (Cardmarket dislikes carts kept
full): `PYTHONPATH=. .venv/bin/python scripts/cardmarket_cart.py --empty-cart`.

## Cardmarket offers (Shopping Wizard data)

[`scripts/scrape_cardmarket_offers.py`](../scripts/scrape_cardmarket_offers.py) is
the data-collection half of a Cardmarket Shopping Wizard. For every card of a
wants file it:

1. searches Cardmarket for the card and lists **all expansions** that have it
   (Art Series products are skipped). Only the exact card counts: "Solitude"
   and "Solitude (V.2)" do, "Tempered in Solitude" does not; for a
   double-faced card the front face is compared;
2. opens each expansion's Singles page with the buyer filters
   (`sellerCountry`, `sellerType`, `sellerReputation`, `language`,
   `minCondition`);
3. clicks **Show more results** until every offer is on the page and records each
   offer — seller, seller country, seller reputation, condition, language,
   available copies and price — in a separate SQLite DB.

```bash
# one card, into the default DB (var/output/cardmarket_offers.db)
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_offers.py \
  --card "Adarkar Wastes" --launch-chrome

# every card of an exported wants list
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_offers.py \
  --wants-file export/051126/new.json --launch-chrome \
  --db var/output/cardmarket_offers.db

# exact printings: one Cardmarket link per line, a repeated link = one more copy
PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_offers.py \
  --links-file export/auction.txt --launch-chrome
```

A `--links-file` skips the search: every `/Products/Singles/<expansion>/<card>`
link is opened directly with the buyer filters (a query string on the link, or a
`/de/` site language, is ignored). A `/Cards/<card>` link means any printing and
is searched like a wants-file name.

A `--wants-file` may mix both forms with semicolon-separated rows,
`qty;name[;link]`. The semicolon lets card names keep their commas
(`2;Boromir, Warden of the Tower;https://.../Boromir-Warden-of-the-Tower`); a
row without a link is searched across all expansions, a row with one is scraped
as that exact printing:

```
2;Boromir, Warden of the Tower;https://www.cardmarket.com/en/Magic/Products/Singles/The-Lord-of-the-Rings-Tales-of-Middle-earth/Boromir-Warden-of-the-Tower
1;Containment Priest;https://www.cardmarket.com/en/Magic/Products/Singles/Core-Set-2021/Containment-Priest
4;Nix
```

Requests are spaced at least `--delay` seconds apart (default **2s**) for both
page fetches and **Show more results** clicks, so the Cloudflare bot challenge
rarely appears. The DB (`cards`, `products`, `offers`) is keyed by product URL.
Every scrape of a product adds a timestamped snapshot, so price history is kept;
the wizard only reads each product's latest one. Products scraped within
`--max-age-hours` (default 12) are skipped, so an interrupted run resumes and a
run on the next day refreshes everything; `--refresh` forces a re-scrape and
`--reset` deletes the DB (and its history) first. A fresh product whose snapshot
has **no buyable offer** (for example because the browser was logged out) is
re-read anyway, and `--top-expansions` does not prune a card with no usable
offers. A product the card's latest search no longer lists is ignored by the
wizard.

A rescrape does not re-read every printing: only each card's
`--top-expansions` cheapest printings (default 5, ranked by the last scrape's
cheapest English offer), printings not seen before, and the products of any
`--keep-plan plan.json`. Expensive printings keep their last snapshot; this
skips ~40% of the pages. The first scrape of a card, links files and
`--top-expansions 0` read everything.
`--max-cards`/`--max-expansions` cap a run for testing, `--filter KEY=VALUE`
overrides a buyer filter, and `--report FILE.json` writes the full scrape
report.

## Shopping Wizard (seller optimisation)

[`scripts/shopping_wizard.py`](../scripts/shopping_wizard.py) is the optimisation
half. Given a wants list and the offers DB, it chooses which seller to buy each
card from so the **total** end price is minimal:

```
total = sum(card price x quantity) + shipping x (number of distinct sellers)
```

Each seller is charged a flat average shipping fee once (`--shipping`, default
3 EUR). Because of that fixed cost, buying every card from its cheapest seller is
usually wrong; the wizard consolidates onto sellers that stock many of the wanted
cards. This is the fixed-charge transportation problem (NP-hard), solved with a
greedy facility-location build (open the seller that lowers the total most, so
big multi-card shops win) followed by add/remove/swap local search
(`mtg/deck/market_wizard.py`). For a fixed seller set the per-card purchase is
separable and exact — each card is taken from the cheapest offers among the
chosen sellers, splitting across sellers/expansions when that is cheaper.

```bash
PYTHONPATH=. .venv/bin/python scripts/shopping_wizard.py \
  --wants-file export/new.txt --db var/output/cardmarket_offers.db \
  --shipping 3 --output var/output/shopping_plan.json

# exact printings from a links file (scraped with --links-file first)
PYTHONPATH=. .venv/bin/python scripts/shopping_wizard.py \
  --links-file export/auction.txt --output var/output/auction_plan.json
```

With `--links-file` each product link only buys that exact printing (two
different Path to Exile links stay two separate wants), while a `/Cards/` link
takes the cheapest printing. The same `qty;name[;link]` rows can be passed with
`--wants-file`, so one list can pin a few cards to an expansion and leave the
rest open to every printing.

It prints the buy plan grouped by seller (with per-card prices and each seller's
goods + shipping) and the goods/shipping/grand totals; `--output` also writes the
plan as JSON. On the sample `export/new.txt` (75 cards, 170 copies) it goes from
`549.92 EUR` for the naive cheapest-per-card split (140 sellers) to
`~235 EUR` over 17 sellers.

Offers whose cart button is greyed out ("the seller does not ship to your
country", or a blacklist) are stored with `buyable = 0`, and the seller is
remembered in `seller_status`; the wizard never plans with such sellers.

## Cart check (real shipping costs)

[`scripts/cardmarket_cart.py`](../scripts/cardmarket_cart.py) puts a plan into the
shopping cart of the logged-in debug Chrome, reads each seller's shipment
(articles, value, shipping and method) and stores it in `shipping_quotes`. With
`--shipping-from-db` (a country needs `--min-quotes`, default 1, letter quote)
`shopping_wizard.py` uses real shipping instead of the flat
fee: the median letter price per seller country, the tracked price once an
order reaches 25 EUR (`--tracked-from`; Cardmarket only allows untracked
letters below that), and the tracked price for sellers seen shipping tracked
only. A seller with no cart quote of its own pays the letter price plus its
country's tracked-only share of the tracked surcharge (Austria: about 40% of the
small carts had no letter option); `--no-tracked-only-risk` turns that off.
Letters are priced by copies, from the quotes per article count: a German
letter is 1.25 EUR up to 4 copies and 1.40 EUR from the 5th.
Countries without a quote use `--shipping` / `--tracked-shipping`.

Offers sell out between the scrape and the cart: when a planned offer is gone,
short or more than `--max-price-increase` dearer, the tool replaces the copies
from the live rows of the same product page — sellers already in the plan first,
a new seller only with `--new-seller-cost` added — as long as a copy costs at
most `--max-substitute-extra` (default 2 EUR) more than planned and no letter
order is pushed over 25 EUR. Nothing is ever bought; Cardmarket dislikes carts that
are kept full, so empty it again:

```bash
# fill the cart, store the shipping quotes, empty the cart again
PYTHONPATH=. .venv/bin/python scripts/cardmarket_cart.py \
  --plan var/output/shopping_plan.json --empty-after

# just empty the cart
PYTHONPATH=. .venv/bin/python scripts/cardmarket_cart.py --empty-cart
```

## Market service (for mtg-builder's /market tab)

[`scripts/market_service.py`](../scripts/market_service.py) is a small HTTP wrapper
around the two Cardmarket scrapers. The mtg-builder backend proxies
`/api/market/*` to it so the whole stack can run in Docker (`docker compose up`):
the `market-scraper` container has Python + the scraper dependencies, and
attaches to a Chrome started on the host with remote debugging, because a
container cannot open the host's browser.

```bash
# run it directly (host), against a local Chrome on :9222
MARKET_CDP_URL=http://127.0.0.1:9222 \
  PYTHONPATH=. .venv/bin/python scripts/market_service.py --port 9099
```

Endpoints: `GET /health`, `GET /status`, `GET/POST /jobs`,
`GET /jobs/<id>`, `POST /jobs/<id>/cancel`, `POST /chrome-profile`. On the host
Docker side, start Chrome with
`--remote-debugging-address=0.0.0.0 --remote-debugging-port=9222` and log in to
Cardmarket once. See `Dockerfile` and `../mtg-builder/docker-compose.yml`.
