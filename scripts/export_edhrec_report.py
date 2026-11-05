#!/usr/bin/env python3
"""Export a Markdown report (and a CSV of every row) from scraped EDHREC pages.

Built for the enchantment pages: ``top/enchantments`` (+ bracket and week/month
sublinks) and the tags ``auras sagas shrines pillow-fort enchantress`` (+ budget,
expensive and colour variants). Scrape them first::

    PYTHONPATH=. .venv/bin/python scripts/scrape_edhrec.py \
        --page top/enchantments --tag auras --tag sagas --tag shrines \
        --tag pillow-fort --tag enchantress --variants

then::

    PYTHONPATH=. .venv/bin/python scripts/export_edhrec_report.py

Writes ``var/output/edhrec/enchantments-report.md`` and ``...-rows.csv``. Per tag and
per subcategory (creatures, instants, ..., enchantments, lands) the report lists the
most used cards (by decks) and the highest lift (only cards with at least
``--min-decks`` decks, lift is noisy for rare cards).
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from mtg.deck.scrapers.edhrec_data import BRACKETS, COLORS, DEFAULT_OUTPUT_DIR

DEFAULT_TAGS = ("auras", "sagas", "shrines", "pillow-fort", "enchantress")
DEFAULT_TOP = "top/enchantments"


def load(path: Path) -> dict | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def pct(value: float | None) -> str:
    return "" if value is None else f"{value * 100:.1f}%"


def num(value: float | None, digits: int = 2) -> str:
    return "" if value is None else f"{value:.{digits}f}"


def table(rows: list[dict], columns: list[tuple[str, str]], limit: int) -> str:
    """Markdown table. ``columns`` = (header, key); known keys get formatted."""
    if not rows:
        return "_no data_\n"
    lines = ["| # | " + " | ".join(h for h, _ in columns) + " |", "|---:|" + "|".join("---" for _ in columns) + "|"]
    for i, row in enumerate(rows[:limit], 1):
        cells = []
        for _, key in columns:
            v = row.get(key)
            if key in ("inclusion",):
                cells.append(pct(v))
            elif key in ("lift", "synergy", "trend_zscore", "avg"):
                cells.append(num(v))
            elif key == "num_decks" and v is not None:
                cells.append(f"{v:,}")
            else:
                cells.append("" if v is None else str(v))
        lines.append(f"| {i} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def by_decks(cards: list[dict]) -> list[dict]:
    return sorted(cards, key=lambda c: c.get("num_decks") or 0, reverse=True)


def by_lift(cards: list[dict], min_decks: int) -> list[dict]:
    return sorted((c for c in cards if c.get("lift") is not None and (c.get("num_decks") or 0) >= min_decks),
                  key=lambda c: c["lift"], reverse=True)


def by_synergy(cards: list[dict], min_decks: int) -> list[dict]:
    return sorted((c for c in cards if c.get("synergy") is not None and (c.get("num_decks") or 0) >= min_decks),
                  key=lambda c: c["synergy"], reverse=True)


USED_COLS = [("Card", "name"), ("Decks", "num_decks"), ("Inclusion", "inclusion"), ("Lift", "lift"), ("Synergy", "synergy")]


def top_section(out_dir: Path, base: str, n: int) -> tuple[str, list[dict]]:
    """Section 1: top enchantments overall, per bracket and trending."""
    parts = ["## 1. Top enchantments (all of EDHREC)\n"]
    csv_rows: list[dict] = []
    for label, path in [("All brackets (EDHREC default)", base)] + \
            [(f"Bracket: {b}", f"{base}/{b}") for b in BRACKETS] + \
            [("Trending this month", f"{base}/month"), ("Trending this week", f"{base}/week")]:
        page = load(out_dir / "pages" / f"{path}.json")
        if not page:
            continue
        for key, lst in page["lists"].items():
            for rank, card in enumerate(lst["cards"], 1):
                csv_rows.append({"source": "top", "page": path, "list": key, "rank": rank, **card})
            cards = lst["cards"]
            cols = [("Card", "name"), ("Decks", "num_decks"), ("Inclusion", "inclusion")]
            if label.startswith("Trending"):
                cards = sorted(cards, key=lambda c: c.get("trend_zscore") or 0, reverse=True)
                cols.append(("Trend z-score", "trend_zscore"))
            else:
                cards = by_decks(cards)
            parts.append(f"### {label}\n\nSource: {page['source_url']} (fetched {page['fetched_at'][:10]})\n")
            parts.append(table(cards, cols, n))
    if len(parts) == 1:
        parts.append("_`top/enchantments` was not scraped yet._\n")
    return "\n".join(parts), csv_rows


def tag_section(out_dir: Path, tag: str, n: int, min_decks: int, colors: bool) -> tuple[str, list[dict]]:
    base = load(out_dir / "tags" / f"{tag}.json")
    if not base:
        return f"## Tag: {tag}\n\n_not scraped_\n", []
    csv_rows: list[dict] = []
    parts = [f"## Tag: {base['tag']['name'] or tag}\n", f"Source: {base['source_url']} (fetched {base['fetched_at'][:10]})\n"]
    bc = base["tag"].get("budget_counts")
    if bc:
        parts.append(f"Decks by budget: budget {bc.get('budget', 0):,}, middle {bc.get('middle', 0):,}, expensive {bc.get('expensive', 0):,}\n")

    def collect(path: str, page: dict) -> None:
        for key, lst in page["lists"].items():
            for rank, card in enumerate(lst["cards"], 1):
                csv_rows.append({"source": "tag", "page": f"tags/{path}", "list": key, "rank": rank, **card})

    collect(tag, base)
    lists = base["lists"]
    for key in ("topcards", "highliftcards"):
        if key in lists:
            parts.append(f"### {lists[key]['header']}\n")
            parts.append(table(lists[key]["cards"], USED_COLS, n))

    parts.append("### By subcategory (most used, then highest lift)\n")
    skip = {"newcommanders", "topcommanders", "newcards", "topcards", "highliftcards"}
    for key, lst in lists.items():
        if key in skip:
            continue
        cards = lst["cards"]
        parts.append(f"#### {lst['header']}\n")
        parts.append("Most used:\n\n" + table(by_decks(cards), USED_COLS, n))
        lift = by_lift(cards, min_decks)
        if lift:
            parts.append(f"\nHighest lift (at least {min_decks} decks):\n\n" + table(lift, USED_COLS, n))
        syn = by_synergy(cards, min_decks)
        if syn and key == "enchantments":
            parts.append(f"\nHighest synergy (at least {min_decks} decks):\n\n" + table(syn, USED_COLS, n))
    if "topcommanders" in lists:
        parts.append("### Top commanders\n")
        parts.append(table(by_decks(lists["topcommanders"]["cards"]), [("Commander", "name"), ("Decks", "num_decks"), ("Inclusion", "inclusion")], n))

    # budget / expensive: how the enchantment list changes
    for variant in ("budget", "expensive"):
        page = load(out_dir / "tags" / tag / f"{variant}.json")
        if page:
            collect(f"{tag}/{variant}", page)
            if "enchantments" in page["lists"]:
                parts.append(f"### {variant.capitalize()} decks: top enchantments\n")
                parts.append(table(by_decks(page["lists"]["enchantments"]["cards"]), USED_COLS, min(n, 15)))
    if colors:
        rows = []
        for color in COLORS:
            page = load(out_dir / "tags" / tag / f"{color}.json")
            if not page:
                continue
            collect(f"{tag}/{color}", page)
            ench = by_decks(page["lists"].get("enchantments", {}).get("cards", []))[:5]
            rows.append(f"| {color} | {page['tag']['name'] or ''} | " + ", ".join(
                f"{c['name']} ({pct(c.get('inclusion'))})" for c in ench) + " |")
            for variant in ("budget", "expensive"):
                sub = load(out_dir / "tags" / tag / color / f"{variant}.json")
                if sub:
                    collect(f"{tag}/{color}/{variant}", sub)
        if rows:
            parts.append("### Top enchantments by colour identity\n")
            parts.append("| Colours | Page | Top 5 enchantments (inclusion) |\n|---|---|---|\n" + "\n".join(rows) + "\n")
    return "\n".join(parts), csv_rows


def cross_tag_section(out_dir: Path, tags: list[str], n: int, min_decks: int, min_synergy: float) -> str:
    """Cards that are a real fit (synergy >= ``min_synergy``) in several of the tags.

    Without the synergy filter this is only staples (Command Tower, Sol Ring, ...).
    """
    parts = ["## Cards that fit several of these tags\n",
             f"Only entries with at least {min_decks} decks and synergy >= {min_synergy}. "
             "Tag in brackets = synergy there.\n"]
    for title, only in (("Enchantments", "enchantments"), ("All card types", None)):
        seen: dict[str, dict[str, dict]] = {}
        for tag in tags:
            page = load(out_dir / "tags" / f"{tag}.json")
            for key, lst in (page or {}).get("lists", {}).items():
                if only and key != only:
                    continue
                for card in lst["cards"]:
                    if (card.get("num_decks") or 0) >= min_decks and (card.get("synergy") or -1) >= min_synergy:
                        seen.setdefault(card["name"], {})[tag] = card
        rows = []
        for name, per in seen.items():
            if len(per) > 1:
                syn = [c["synergy"] for c in per.values()]
                rows.append({"name": name, "tags": len(per), "avg": sum(syn) / len(syn),
                             "list": ", ".join(f"{t} ({num(c.get('synergy'))})" for t, c in per.items())})
        rows.sort(key=lambda r: (r["tags"], r["avg"]), reverse=True)
        parts.append(f"### {title}\n")
        parts.append(table(rows, [("Card", "name"), ("In tags", "tags"), ("Avg synergy", "avg"), ("Tag (synergy)", "list")], n))
    return "\n".join(parts)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="scraper output directory")
    parser.add_argument("--tag", action="append", default=None, metavar="TAG", help=f"tags to report (default: {' '.join(DEFAULT_TAGS)})")
    parser.add_argument("--top", default=DEFAULT_TOP, help=f"top page path (default: {DEFAULT_TOP})")
    parser.add_argument("-n", type=int, default=20, help="rows per table (default: 20)")
    parser.add_argument("--min-decks", type=int, default=200, help="minimum decks for lift/synergy rankings (default: 200)")
    parser.add_argument("--min-synergy", type=float, default=0.10, help="minimum synergy for the cross-tag section (default: 0.10)")
    parser.add_argument("--no-colors", action="store_true", help="skip the per-colour-identity section")
    parser.add_argument("--out", type=Path, default=None, help="report file (default: <dir>/enchantments-report.md)")
    args = parser.parse_args(argv)
    tags = args.tag or list(DEFAULT_TAGS)
    out = args.out or args.dir / "enchantments-report.md"

    top_md, rows = top_section(args.dir, args.top, args.n)
    sections = [top_md]
    for tag in tags:
        md, tag_rows = tag_section(args.dir, tag, args.n, args.min_decks, not args.no_colors)
        sections.append(md)
        rows += tag_rows
    sections.append(cross_tag_section(args.dir, tags, args.n, args.min_decks, args.min_synergy))

    intro = ("# EDHREC enchantments report\n\n"
             "Decks = number of decks that play the card, Inclusion = decks / decks that could play it, "
             "Lift = how much more often the card appears with this page's subject than in general, "
             "Synergy = EDHREC's synergy score (tag pages). Source: EDHREC (scraped, unofficial JSON).\n")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(intro + "\n" + "\n".join(sections), encoding="utf-8")

    csv_path = out.with_name(out.stem.replace("-report", "") + "-rows.csv")
    fields = ["source", "page", "list", "rank", "name", "slug", "scryfall_id", "num_decks", "potential_decks",
              "inclusion", "lift", "synergy", "trend_zscore"]
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    print(out)
    print(csv_path, f"({len(rows)} rows)")


if __name__ == "__main__":
    main()
