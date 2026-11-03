#!/usr/bin/env python3
"""Pick the wanted decks out of a precon list for the Shopping Wizard.

``export/precon-all.csv`` holds every candidate deck as ``qty;name;link`` rows.
The Shopping Wizard treats each row's Cardmarket deck link as one exact
product, so scraping the whole list once stores every seller's offers, and
any subset of decks can then be priced without scraping again.

Examples from the repository root::

    # show the decks of the list
    PYTHONPATH=. .venv/bin/python scripts/pick_precons.py --list

    # write export/precon-pick.csv with just these decks (case-insensitive
    # substrings of the deck name; 'Name=2' buys two copies)
    PYTHONPATH=. .venv/bin/python scripts/pick_precons.py \
        --deck "Enduring Enchantments" --deck "Virtue and Valor"

    # then scrape + plan + cart exactly like a card list
    just add export/precon-pick.csv
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from mtg.deck.scrapers.cardmarket_shopping import canonical_link, is_precon_url


def read_rows(path: Path) -> list[tuple[int, str, str]]:
    """``(qty, name, link)`` rows of a ``qty;name;link`` list (``#`` comments skipped)."""
    rows: list[tuple[int, str, str]] = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = [field.strip() for field in line.split(";")]
        if len(fields) != 3 or not fields[0].isdigit():
            raise SystemExit(f"error: {path}:{number}: expected 'qty;name;link', got {raw!r}")
        link = canonical_link(fields[2])
        if link is None or not is_precon_url(link):
            raise SystemExit(
                f"error: {path}:{number}: not a Cardmarket preconstructed-deck link: "
                f"{fields[2]!r}")
        rows.append((int(fields[0]), fields[1], fields[2]))
    return rows


def pick(rows: list[tuple[int, str, str]], wanted: list[str]) -> list[tuple[int, str, str]]:
    """Rows matching each ``wanted`` entry (``text`` or ``text=copies``); errors if unclear."""
    picked: list[tuple[int, str, str]] = []
    for entry in wanted:
        text, _, copies = entry.partition("=")
        needle = text.strip().casefold()
        found = [row for row in rows if needle and needle in row[1].casefold()]
        exact = [row for row in found if row[1].casefold() == needle]
        found = exact or found
        if not found:
            raise SystemExit(f"error: no deck matches {text!r}; use --list to see the decks")
        if len(found) > 1:
            names = ", ".join(row[1] for row in found)
            raise SystemExit(f"error: {text!r} is ambiguous: {names}")
        qty, name, link = found[0]
        if copies:
            if not copies.strip().isdigit() or int(copies) < 1:
                raise SystemExit(f"error: copies in {entry!r} must be a positive number")
            qty = int(copies)
        if any(row[1] == name for row in picked):
            raise SystemExit(f"error: {name!r} picked twice")
        picked.append((qty, name, link))
    return picked


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, default=Path("export/precon-all.csv"),
                        help="deck list to pick from (default: %(default)s)")
    parser.add_argument("--output", type=Path, default=Path("export/precon-pick.csv"),
                        help="picked list to write (default: %(default)s)")
    parser.add_argument("--deck", action="append", default=[], metavar="NAME[=COPIES]",
                        help="deck to keep: a case-insensitive part of its name (repeatable)")
    parser.add_argument("--list", action="store_true", help="show the decks and exit")
    args = parser.parse_args(argv)

    rows = read_rows(args.source)
    if args.list or not args.deck:
        for qty, name, _ in rows:
            print(f"{qty}x {name}")
        if not args.list:
            print("\nerror: pass --deck NAME (repeatable) to pick decks", file=sys.stderr)
            return 2
        return 0

    picked = pick(rows, args.deck)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        "".join(f"{qty};{name};{link}\n" for qty, name, link in picked), encoding="utf-8")
    print(f"wrote {len(picked)} deck(s) to {args.output}:")
    for qty, name, _ in picked:
        print(f"  {qty}x {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
