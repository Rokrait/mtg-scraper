# Shopping Wizard

Everything about buying on Cardmarket with the scraper: which list formats are
accepted, every command and option, how the price is calculated, and how to
compare buying **singles** against buying **preconstructed decks**.

Nothing is ever bought by the scripts. They scrape offers, calculate the
cheapest set of sellers and may put the result into the Cardmarket **cart**;
you check the cart in Chrome and pay there yourself.

Run everything from the repository root (`/Users/josh_mac/personal/mtg/mtg-scraper`).
Related: [`cardmarket.md`](cardmarket.md) (the scrapers in detail),
[`../README.md`](../README.md).

## Contents

1. [How it works](#how-it-works)
2. [Cheat sheet](#cheat-sheet)
3. [List formats](#list-formats)
4. [`just` commands](#just-commands)
5. [Step by step](#step-by-step)
6. [Scrape options](#scrape-options)
7. [Wizard options](#wizard-options)
8. [Shipping model](#shipping-model)
9. [Cart options](#cart-options)
10. [Preconstructed decks](#preconstructed-decks)
11. [Compare decks against singles](#compare-decks-against-singles)
12. [Files and the database](#files-and-the-database)
13. [Tips and troubleshooting](#tips-and-troubleshooting)

## How it works

```
list (wants / links / csv)
   │
   ▼  scrape_cardmarket_offers.py        needs the logged-in debug Chrome
offers DB  var/output/cardmarket_offers.db   (every seller's price per card, history kept)
   │
   ▼  shopping_wizard.py                 pure calculation, no Chrome needed
plan  var/output/plans/<list>.json       (which seller sells which card, shipping)
   │
   ▼  cardmarket_cart.py                 needs Chrome; you buy in the browser
Cardmarket cart  →  real shipping quotes are stored and improve the next plan
```

The wizard minimises

```
total = Σ (card price × quantity)  +  shipping per seller
```

Because every extra seller adds shipping, buying each card from its cheapest
seller is usually wrong. The wizard (greedy build, add/remove/swap local search
and random restarts, see `mtg/deck/market_wizard.py`) concentrates the order on
sellers that stock many wanted cards. For a fixed set of sellers each card is
taken from the cheapest offers among them, split over several sellers or
printings when that is cheaper, respecting each offer's stock.

## Cheat sheet

```bash
# --- price a list (nothing goes into the cart) ---
just scrape export/enchatment.txt --estimate   # fast: keep prices < 14 days old
just price  export/enchatment.txt              # cheapest total from an empty cart

# --- compare two lists, e.g. 4 precon decks vs the same cards as singles ---
just refresh export/precon-pick.csv
just price   export/precon-pick.csv
just price   export/enchatment-pick.txt

# --- buy ---
just add export/enchatment-pick.txt            # fresh prices + plan + fill the cart
# review the cart in Chrome, pay there
just empty-cart                                # if you do not buy
```

## List formats

A **list** is a text file. `just` and `make` detect the kind from its content:
a file containing a `;` row, or a `.json` file, is a **wants file**; a file
with only Cardmarket URLs is a **links file**. Blank lines and lines starting
with `#` are ignored in every format, so lists may carry comments and section
headers.

### Wants file (`--wants-file`)

| Row | Meaning |
|---|---|
| `3 Vines of Vastwood` | 3 copies, **any printing** (every expansion is searched, the cheapest offers win). The quantity may be separated by spaces or a tab; without a number it is 1. |
| `1;Sol Ring` | Semicolon form `qty;name`: use it when the name contains a comma (`1;Bruna, Light of Alabaster`). |
| `2;Path to Exile;https://www.cardmarket.com/en/Magic/Products/Singles/Mystery-Booster/Path-to-Exile` | `qty;name;link`: buy **only that exact printing**. |
| `1;Enduring Enchantments;https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks/Commander-Masters-Enduring-Enchantments-Commander-Deck?language=1` | A preconstructed **deck** link, treated as one exact product. |
| `url1\|url2` in the link field | Alternative printings: the copies may be bought from either, in any mix. |

Rules:

- The same card on several rows adds up its copies; a repeated link is one
  more copy.
- Rows **with** a link are scraped and bought as exactly those printings; rows
  **without** one search every expansion. One list can mix both.
- **Basic lands** (`Plains`, `Island`, `Swamp`, `Mountain`, `Forest`, `Wastes`
  and the `Snow-Covered` versions) are **skipped automatically** when they have
  no link: they have dozens of expansions, cost cents and made scrapes take
  hours. The log says `Skipping basic land ...`. A basic with an explicit link
  is kept.
- Commander singleton: use `1` for every card of a Commander list.
- Double-faced cards may be written `Front // Back`; the front face is searched.

The file `export/precon-all.csv` shows the semicolon form with deck links:

```
1;Enduring Enchantments;https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks/Commander-Masters-Enduring-Enchantments-Commander-Deck?language=1
```

### JSON wants file (`.json`)

For several allowed printings per card. A list of objects, or an object with a
`"cards"` list. `quantity` defaults to 1, `printings` may be a list or a single
URL (`links` / `link` are aliases). Without `printings` every printing is
wanted.

```json
{
  "cards": [
    {"name": "Snakeskin Veil", "quantity": 4,
     "printings": ["https://www.cardmarket.com/en/Magic/Products/Singles/Set-A/Snakeskin-Veil-V1",
                   "https://www.cardmarket.com/en/Magic/Products/Singles/Set-B/Snakeskin-Veil-V3"]},
    {"name": "Nix", "quantity": 4}
  ]
}
```

### Links file (`--links-file`)

One Cardmarket URL per line. `2 <url>` or `2x <url>` sets the copies; a repeated
URL is one more copy.

| Link | Meaning |
|---|---|
| `.../Magic/Products/Singles/<expansion>/<card>` | exactly that printing |
| `.../Magic/Products/Preconstructed-Decks/<deck>` | exactly that deck |
| `.../Magic/Cards/<card>` | the card, **any printing** |

Query strings (`?language=1`, filters) and the site language (`/en/`, `/de/`)
are ignored: links are normalised to `https://www.cardmarket.com/en/Magic/...`.
Stripping the query is deliberate: the scraper applies its own filters.

## `just` commands

Recipes call the `Makefile`; every command exists as `make <target> LIST=<file>`
too. Extra options go after the list and are passed to the underlying script:
`just plan export/new.txt --shipping 4`. A **LIST** is any file from the
section above.

| Command | What it does | Chrome | Cart read |
|---|---|:-:|:-:|
| `just scrape LIST` | Scrape the offers of the list. A complete scrape reads the 5 cheapest expansions of each card (see [`--max-expansions`](#scrape-options)); an interrupted run resumes. | yes | no |
| `just scrape LIST --estimate` | Same, but keeps everything scraped within 14 days and reads only what is missing. For a fast price estimate. | yes | no |
| `just refresh LIST` | Update the prices: re-reads data older than 1 hour. | yes | no |
| `just price LIST` | **Cheapest total of the list as if the cart were empty.** Use it to compare lists. Writes `var/output/plans/<name>.price.json`. | no | no |
| `just plan LIST` | Cheapest sellers **on top of the real cart** (sellers already in the cart ship for free). Writes `var/output/plans/<name>.json`. | yes | yes |
| `just cart LIST` | Put the plan of `just plan` into the cart. | yes | yes |
| `just add LIST` | `refresh` + `plan` + `cart`: the whole path to a filled cart. | yes | yes |
| `just best LIST` | From an empty cart: plan + fill, up to 3 rounds, re-plan after a shipping surprise, keep the cheapest real cart. | yes | yes |
| `just replan LIST [--exclude-seller A,B]` | Empty the cart, plan again with what was learned, fill again. | yes | yes |
| `just history [LIST] [--run N]` | Planned vs real totals of every cart fill. | no | no |
| `just shipping [--sellers] [--country Austria]` | Shipping seen per seller country. | no | no |
| `just cart-status` | What is in the Cardmarket cart right now. | yes | yes |
| `just empty-cart` | Empty the cart. | yes | yes |
| `just chrome` | Start the scraper Chrome (own profile, port 9222). | - | - |
| `just test` | Run the tests. | - | - |

`just price` vs `just plan`: both run the same optimiser. `plan` first reads
the real cart, so with a full cart the total is only the *extra* cost. `price`
ignores the cart, so the totals of different lists are comparable. With an empty
cart they are identical.

## Step by step

### 0. Chrome (once per session)

Every scraping/cart step attaches to one debug Chrome with its own profile
(`var/cardmarket-chrome-profile`, port 9222), not your normal Chrome. `just
chrome` (or any recipe that needs it) starts it. Log in to Cardmarket once in
that window; the login is kept in the profile. The scripts leave Chrome open.
`--launch-chrome` starts it itself and closes it at the end. If Cloudflare shows
a challenge, solve it in the window (`--challenge-wait`, default 180 s).

### 1. Scrape

```bash
just scrape export/enchatment.txt
# = PYTHONPATH=. .venv/bin/python scripts/scrape_cardmarket_offers.py \
#     --wants-file export/enchatment.txt --db var/output/cardmarket_offers.db \
#     --chrome-cdp-url http://127.0.0.1:9222
```

For each card the scraper searches Cardmarket, takes the cheapest expansions,
opens each product page with the buyer filters, clicks *Show more results* until
every offer is visible and stores them. Every scrape adds a timestamped
snapshot, so older prices stay as price history. Rows without a seller or price
are dropped; rows whose cart button is greyed out (seller does not ship to you /
blacklist) are kept as unbuyable and the seller is never planned.

The default buyer filters (`--filter KEY=VALUE` overrides one):
`sellerCountry=1,2,35,8,12,7,17,23,10`, `sellerType=0,1,2`, `sellerReputation=4`,
`language=1` (English), `minCondition=4`. Preconstructed decks are read
**without** the condition filter (sealed products have no condition).

### 2. Price or plan

```bash
just price export/enchatment.txt
# = scripts/shopping_wizard.py --wants-file export/enchatment.txt \
#     --db var/output/cardmarket_offers.db --shipping-from-db --shipping 3.5 \
#     --output var/output/plans/enchatment.price.json
```

The output lists each seller with the cards bought there (price, expansion), the
seller's goods + shipping, then the totals (`goods`, `shipping`, `TOTAL`) and any
**UNCOVERED** card (no stock at an allowed seller).

### 3. Fill the cart

```bash
just add export/enchatment-pick.txt     # refresh + plan + cart
```

The cart script refuses a non-empty cart unless `--allow-nonempty-cart`. Sold-out,
short or dearer offers are replaced from the live page when that costs at most
`--max-substitute-extra` (2 EUR) more per copy. It then reads each seller's real
shipment, stores the quote (this improves the next plan) and runs a **list
check**: missing copies, wrong printings and extras are logged as `List check:`
warnings and stored with the cart run. It also warns about every seller whose
real shipping is more than `--surprise` (0.25 EUR) above the plan, for example a
seller planned as a 1.75 letter that only offers 6.85 tracked.

After a surprise, `just replan LIST` (optionally `--exclude-seller Name`) or
`just best LIST` does the rounds for you.

### 4. Buy or empty

Review the cart in Chrome and pay there. If you do not buy, run `just
empty-cart`: Cardmarket dislikes carts that stay full. `replan` empties the
**whole** cart, including articles of other lists.

### Add another list on top of a filled cart

```bash
just scrape export/new2.txt
just plan   export/new2.txt        # sellers already in the cart ship free up to 25 EUR
just cart   export/new2.txt
```

The plan total is the *extra* cost. To leave a card out, remove it from the file.

## Scrape options

`scripts/scrape_cardmarket_offers.py` (all after `just scrape LIST ...`):

| Option | Default | Meaning |
|---|---|---|
| `--wants-file F` / `--links-file F` / `--card NAME` | - | The list (`just` picks the right flag). `--card` is repeatable. |
| `--db PATH` | `var/output/cardmarket_offers.db` | Offers database. |
| `--max-expansions N` | **5** | Read only the **N cheapest expansions** per card (the search lists them by price). `0` = every expansion. Basics and staples have 50+ printings; this keeps a scrape to minutes. |
| `--estimate` | off | Quick estimate: keep everything scraped within **14 days**, read only what is missing or older. Resumes an earlier, even days-old run. Prices may be stale: scrape without it (or use `just refresh` / `just add`) before buying. |
| `--max-age-hours H` | 12 (14 days with `--estimate`) | Products scraped more recently than this are skipped, so an interrupted run resumes. An explicit value wins over `--estimate`. |
| `--refresh` | off | Re-scrape every product regardless of age. |
| `--top-expansions N` | 5 | On a re-scrape of a known card, only re-read its N cheapest known printings (plus new ones and products of `--keep-plan`). `0` re-reads all. |
| `--keep-plan PLAN.json` | - | Always re-read the products of this wizard plan (repeatable). |
| `--max-cards N` | 0 (all) | Only the first N cards (testing). |
| `--per-site N` | 100 | Search results per page. |
| `--filter KEY=VALUE` | see above | Override a buyer filter (repeatable). |
| `--delay S` | 2.0 | Minimum seconds between requests; 2 s keeps clear of Cloudflare. |
| `--reset` | off | Delete the DB first (**also deletes the price history**). |
| `--dump-html DIR` / `--report FILE` | - | Save rendered pages / the full scrape report as JSON. |
| `--browser` `--headless` `--launch-chrome` `--chrome-cdp-url URL` `--chrome-user-data-dir DIR` `--browser-profile DIR` `--chrome-executable PATH` `--copy-chrome-profile` `--reset-chrome-profile` `--chrome-source-profile DIR` `--browser-wait S` `--challenge-wait S` | | Browser control. The recipes attach with `--chrome-cdp-url`. |
| `--verbose` | off | Debug logging. |

How "fresh" is decided: a product counts as fresh when its latest snapshot is
younger than the maximum age **and** has at least one buyable offer. A snapshot
without buyable offers (for example because the browser was not logged in) is
always read again.

### Fast estimate, then a clean scrape

```bash
just scrape export/enchatment.txt --estimate     # minutes; continues where you stopped
just price  export/enchatment.txt                # estimate
# decided to buy:
just add export/enchatment-pick.txt              # re-reads anything older than 1 h, then fills the cart
```

## Wizard options

`scripts/shopping_wizard.py` (`just price LIST ARGS` / `just plan LIST ARGS`
pass `ARGS` to it):

| Option | Default | Meaning |
|---|---|---|
| `--wants-file F` / `--links-file F` | required, one of them | The list. |
| `--db PATH` | `var/output/cardmarket_offers.db` | Offers DB. |
| `--shipping EUR` | 3.0 (`just`: 3.5) | Flat shipping per seller, used for countries without real quotes. |
| `--shipping-from-db` | off (`just`: on) | Use real shipping learned from earlier carts, per seller country (see [Shipping model](#shipping-model)). |
| `--min-quotes N` | 1 | Letter quotes a country needs before its estimate is used. |
| `--tracked-shipping EUR` | 9.0 | Tracked price for countries without a quote (with `--shipping-from-db`). |
| `--tracked-from EUR` | 25.0 | Order value from which Cardmarket requires tracked shipping. |
| `--no-tracked-only-risk` | off | Price a seller without own quotes at its country's letter price even where sellers often ship tracked only. |
| `--on-top-of CART.json` | - | Plan only the extra cost on top of a filled cart (repeatable); `just plan` passes the live cart snapshot. |
| `--exclude-seller A,B` | - | Never buy from these sellers (repeatable, comma separated). |
| `--languages L` | `English` | Comma separated card languages, or `any`. |
| `--output FILE` | - | Also write the plan as JSON. |
| `--iterations N` | 200 | Max random-restart rounds after the first local search. |
| `--patience N` | 50 | Stop after N rounds without improvement. |
| `--seed N` | 0 | Random seed. |
| `--verbose` | off | Debug logging. |

Examples:

```bash
# price without two sellers
just price export/enchatment.txt --exclude-seller NeuesLeben,Flotschy

# flat 5 EUR shipping, no learned quotes
PYTHONPATH=. .venv/bin/python scripts/shopping_wizard.py \
  --wants-file export/enchatment.txt --shipping 5 --output var/output/plan.json

# exact printings from a links file
PYTHONPATH=. .venv/bin/python scripts/shopping_wizard.py --links-file export/auction.txt
```

Only each product's **latest** snapshot is used. Products the card's latest
search no longer lists are ignored, as are unbuyable offers and sellers.

## Shipping model

- **Flat model** (`--shipping X`): every chosen seller costs `X` once, regardless
  of how many cards are bought there.
- **Real model** (`--shipping-from-db`, default in `just price/plan/add`): every
  cart fill stores each seller's real shipment (letter and tracked price, copies).
  The wizard then uses, per seller country: the median **letter** price (by
  number of copies, e.g. German letter 1.25 EUR up to 4 copies, 1.40 from the 5th),
  the **tracked** price once the order reaches 25 EUR (Cardmarket only allows
  untracked letters below that), and the tracked price for sellers seen shipping
  tracked only. A seller without a quote of its own pays its country's letter
  price plus its share of the tracked surcharge (Austria: ~40% of small carts had
  no letter option); `--no-tracked-only-risk` turns that share off. Countries
  without quotes use `--shipping` / `--tracked-shipping`.
- **Over 25 EUR:** a seller's order that reaches the limit ships tracked. The
  wizard prices every candidate exactly and may move copies to another chosen
  seller when that is cheaper. This is why a deck at 50-100 EUR is always one
  tracked order per seller.
- **On top of a cart** (`--on-top-of`): sellers already in the cart ship for free
  until their order reaches 25 EUR.

`just history` and `just shipping` show what was planned against what Cardmarket
really charged. The Trustee Service fee (a few cents) is not read.

## Cart options

`scripts/cardmarket_cart.py` (via `just cart` / `just add`; options after the list):

| Option | Default | Meaning |
|---|---|---|
| `--plan FILE` | `var/output/shopping_plan.json` | Plan to fill (the recipes pass `var/output/plans/<name>.json`). |
| `--dry-run` | off | Match rows, add nothing. |
| `--quotes-only` | off | Only read the current cart into the shipping quotes. |
| `--snapshot FILE` | - | Write what is in the cart now as JSON (used by `just plan` / `cart-status`). |
| `--empty-cart` | off | Only empty the cart. |
| `--empty-after` | off | Empty the cart after the quotes are stored. |
| `--allow-nonempty-cart` | off | Add even if the cart already has articles. |
| `--max-price-increase F` | 0.1 | Skip a line whose price rose more than this fraction. |
| `--no-substitute` | off | Do not replace sold-out/dearer offers with live ones. |
| `--max-substitute-extra EUR` | 2.0 | A replacement may cost this much more per copy. |
| `--new-seller-cost EUR` | 1.5 | Shipping assumed for a replacement seller not yet in the cart. |
| `--surprise EUR` | 0.25 | Report a seller whose real shipping exceeds the plan by this. |
| `--retry-wait S` | 20 | Wait before retrying an add refused with HTTP 403/429. |
| `--source TEXT` / `--list FILE` | plan name | Labels stored with the cart run. |
| `--output FILE` | - | Per-line results as JSON (also usable as `--on-top-of`). |
| `--delay S` | 2.0 | Seconds between requests. |

`scripts/cardmarket_best_cart.py` (`just best`): `--rounds N` (3), `--surprise`,
`--shipping` (3.5), `--name`, `--plans-dir`, `--cart-dir`. A round whose cart holds
the whole list and costs what was planned ends it. After a surprise it empties the
cart and plans again; if the plan repeats, the surprise sellers and sellers whose
adds failed are excluded. At the end the cheapest real cart is put back in the cart
and copied to `var/output/plans/<list>.json`.

`scripts/cart_history.py` (`just history` / `just shipping`): `--limit N` (30),
`--run ID`, `--shipping`, `--sellers`, `--country NAME`, `--tracked-from EUR`.

## Preconstructed decks

A Cardmarket deck link (`/Products/Preconstructed-Decks/<deck>`) is an exact
product like a Singles printing, so the whole chain (scrape, price, cart) works on
decks. Nothing special is needed in a wants file; see [List formats](#list-formats).

`export/precon-all.csv` is the list of candidate decks (`qty;name;link`).
`scripts/pick_precons.py` writes the decks you want into a smaller list:

```bash
PYTHONPATH=. .venv/bin/python scripts/pick_precons.py --list            # show the decks
PYTHONPATH=. .venv/bin/python scripts/pick_precons.py \
  --deck "Enduring Enchantments" --deck "Virtue and Valor"             # -> export/precon-pick.csv
```

| Option | Default | Meaning |
|---|---|---|
| `--source FILE` | `export/precon-all.csv` | Deck list to pick from. |
| `--output FILE` | `export/precon-pick.csv` | Picked list. |
| `--deck NAME[=COPIES]` | - | Case-insensitive part of the deck name (repeatable); `=2` buys two copies. An ambiguous name is an error. |
| `--list` | off | Show the decks and exit. |

Scraping `precon-all.csv` once stores the offers of every deck, so any subset can
be priced afterwards without scraping again:

```bash
just scrape export/precon-all.csv
just price  export/precon-pick.csv
```

## Compare decks against singles

Example: four enchantment precons against the same cards bought as singles.

```bash
# 1. deck prices (current)
just refresh export/precon-pick.csv

# 2. singles: one scrape covers both lists (enchatment-pick is a subset of enchatment)
just scrape export/enchatment.txt --estimate     # or without --estimate for fresh prices

# 3. same method for every list (empty cart, learned shipping)
just price export/precon-pick.csv
just price export/enchatment-pick.txt
just price export/enchatment.txt
```

Read the `TOTAL` line of each. When comparing, remember:

- A deck includes its **basic lands and ramp** for free. A singles list without
  basics is cheaper by the cards it leaves out, so compare like with like.
- Decks cost over 25 EUR each, so every deck is a separate **tracked** order.
- Stock of decks can be thin (a few offers); prices may move before you buy.
- A singles list with 150+ cards spreads over many sellers; the shipping share is
  visible in the `shipping` line.
- `--estimate` prices may be up to 14 days old. Re-scrape before buying.

Related lists in `export/`: `enchatment.txt` (all cards of the four precons, no
basics), `enchatment-pick.txt` (enchantments, enchantment creatures and cards that
benefit enchantments, 1 copy each) and `enchatment-protect.txt` (candidate cards
to protect enchantments from a board wipe, grouped by colour, with combo sets).

## Files and the database

| Path | Content |
|---|---|
| `var/output/cardmarket_offers.db` | Offers DB (SQLite): `cards`, `products`, `offers` (history), `current_offers` view, `seller_status`, `shipping_quotes`, `cart_runs`, `cart_run_shipments`, `cart_run_lines`. |
| `var/output/plans/<name>.json` | Plan of `just plan`/`add`/`best`. |
| `var/output/plans/<name>.price.json` | Plan of `just price`. |
| `var/output/cart/` | Cart snapshots (`current.json`) and fill results (`fill-<name>-<time>.json`). |
| `var/cardmarket-chrome-profile/` | The scraper Chrome's profile (login). |
| `export/*.txt`, `export/*.csv` | Lists. |

The code: `mtg/deck/market_wizard.py` (optimiser, offer loading),
`mtg/deck/market_db.py` (schema), `mtg/deck/scrapers/cardmarket_shopping.py`
(page scraping, link parsing, `split_wants`, basic-land skipping),
`mtg/deck/scrapers/cardmarket_user_offers.py` (wants parsing).
Tests: `tests/test_market_wizard.py`, `tests/test_cardmarket_shopping.py`,
`tests/test_precon_wizard.py`.

## Tips and troubleshooting

- **The scrape takes hours.** Cards with many printings (basic lands especially)
  are the cause. Basics are now skipped and only the 5 cheapest expansions are
  read. Use `--estimate` to resume an earlier run, and `--max-cards N` to test.
- **A card shows as UNCOVERED.** No allowed seller has stock, the card name did
  not match a Cardmarket product, or it was not scraped. Check the name, scrape
  again, or pin a printing with a link.
- **A deck link returns zero offers.** Run the scrape with `--dump-html var/dumps`
  and look at the saved page; the filters or the page layout may have changed.
- **Prices change quickly.** Offers sell out within hours, the cheapest first.
  Scrape (`just refresh`) shortly before filling the cart; `just add` does that.
- **A seller's shipping was higher than planned.** The real price is stored now.
  `just replan LIST` plans again; `--exclude-seller` removes a seller.
- **A wrong or missing printing in the cart.** Look for `List check:` warnings, or
  `just history --run N`.
- **Not logged in / Cloudflare.** Log in in the debug Chrome window; a snapshot
  without buyable offers is re-read on the next run.
- **Languages.** The scrape asks Cardmarket for English and the wizard filters
  again; `--languages any` allows every language.
