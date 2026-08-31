# MTG eBay scraper

This folder contains the eBay scraper copied into the MTG scraper project and
the MTG-specific adapter around it:

- `ebay_scraper.py` is the general eBay scraper. It supports individual item
  URLs, URL files, labelled watchlists, persistent Chrome login, listing
  metadata, images, JSONL/CSV output, and SQLite.
- `mtg_ebay_scraper.py` starts with the TCG watchlist in `watchlists.txt` and
  publishes each listing to the MTG vision input layout.

From `mtg/mtg-scraper`:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r ebay/requirements.txt
python -m playwright install chromium
python ebay/mtg_ebay_scraper.py --login
python ebay/mtg_ebay_scraper.py
```

The virtual environment is required with Homebrew Python because its system
interpreter is externally managed. If you do not want to activate it, use
`.venv/bin/python` instead of `python` in these commands.

The adapter stores the resumable generic dataset in `ebay/data/` and writes:

```text
../vision/open/<item_id>/
├── 1.jpg, 2.jpg, ...
├── ebay.json
├── description.html
└── description.txt
```

Only the description files are omitted when eBay does not provide a
description. The hidden `.auction-vision/` directory, if present, is left in
place so the vision pipeline can retain its own outputs and invalidate photo
caches from changed file metadata.

To use another labelled list file:

```bash
python ebay/mtg_ebay_scraper.py --watchlists ebay/watchlists.txt
```

For a general eBay dataset without the MTG vision handoff, run
`python ebay/ebay_scraper.py --help` and provide `--out` as needed.
