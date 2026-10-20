# eBay MTG auctions

The optional `ebay/` addition reuses the generic eBay listing scraper and
adds an MTG-specific watchlist entry point. The starter TCG watchlist is
configured in [`ebay/watchlists.txt`](../ebay/watchlists.txt):

```text
TCG https://www.ebay.de/mye/myebay/watchlist?custom_list_id=WATCH_LIST&filter=listing_status:ACTIVE,category:2536.EBAY-DE
```

Create a project virtual environment first. This avoids Homebrew's
`externally-managed-environment` restriction and keeps the eBay dependencies
out of the system Python:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r ebay/requirements.txt
python -m playwright install chromium
```

Log in once, then scrape the active TCG watchlist:

```bash
python ebay/mtg_ebay_scraper.py --login
python ebay/mtg_ebay_scraper.py
```

If you do not want to activate the environment, replace `python` above with
`.venv/bin/python`.

Each listing is kept in `ebay/data/` (JSONL/CSV + images per category) and
its photographs are published as `../vision/open/<item_id>/1.jpg`, with
`ebay.json` containing the listing metadata (including `auction_end` and
`listing_end` timestamps in UTC ISO 8601). The vision project can then
process all fetched auctions:

```bash
cd ../../vision
python run_multiple_auctions.py open
```

Reruns skip listings that are already in `ebay/data/`; use
`python ebay/mtg_ebay_scraper.py --refresh` to re-scrape every currently
ACTIVE watchlist listing (for example to backfill new fields after a
scraper update). Additional labelled watchlists can be supplied with
`--watchlists FILE`; the generic entry point remains available as
`python ebay/ebay_scraper.py` for non-MTG eBay datasets. See
[`ebay/README.md`](../ebay/README.md) for details.
