"""Command-line entrypoint for the Scryfall fetcher (bulk data + images)."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from . import config
from .bulk import (
    MANIFEST_FILENAME,
    download_bulk_file,
    fetch_bulk_entry,
    fetch_manifest,
    load_manifest,
    parse_rate,
    resolve_bulk,
    resolve_entry,
    test_download,
)
from .download import connect, download_images, verify_images


def _db_path(args) -> Path:
    return Path(args.db) if args.db else config.DB_PATH


def _manifest_path(args) -> str | None:
    return args.manifest or None


def _cmd_fetch_manifest(args) -> None:
    out = Path(args.out) if args.out else config.DATA_DIR / MANIFEST_FILENAME
    manifest = fetch_manifest(out_path=out)
    print(f"saved manifest with {len(manifest.get('data', []))} bulk types to {out}")
    for item in manifest.get("data", []):
        size = item.get("size")
        size_txt = f"{size / 1e6:8.1f} MB" if size else "        -"
        print(f"  {item.get('type', '?'):<18} {size_txt}  "
              f"updated {item.get('updated_at', '-')}")


def _cmd_resolve(args) -> None:
    manifest = load_manifest(_manifest_path(args))
    entry = resolve_bulk(manifest, args.bulk)
    print(f"type:              {entry.get('type')}")
    print(f"name:              {entry.get('name', '-')}")
    print(f"updated_at:        {entry.get('updated_at', '-')}")
    if entry.get("download_uri"):
        detail = entry
    else:
        print(f"entry uri:         {entry.get('uri', '-')} (fetching detail ...)")
        detail = fetch_bulk_entry(entry)
    size = detail.get("size")
    print(f"download_uri:      {detail.get('download_uri') or 'missing!'}")
    if not detail.get("download_uri"):
        print(f"raw detail:        {json.dumps(detail)}")
    if size:
        print(f"size:              {size:,} bytes ({size / 1e6:.1f} MB)")
    else:
        print(f"size:              unknown")
    print(f"content_type:      {detail.get('content_type', '-')}")
    print(f"content_encoding:  {detail.get('content_encoding', '-')}")
    if detail.get("compressed_size"):
        print(f"compressed_size:   {detail.get('compressed_size'):,} bytes")


def _cmd_test_download(args) -> None:
    if args.uri:
        uri = args.uri
    else:
        manifest = load_manifest(_manifest_path(args))
        uri = resolve_entry(manifest, args.bulk).get("download_uri")
        if not uri:
            raise SystemExit(f"no download_uri resolved for bulk type {args.bulk!r}")
    max_bytes = parse_rate(args.max_bytes)
    if max_bytes <= 0:
        raise SystemExit("--max-bytes must be > 0")
    out = config.DATA_DIR / f"test-{args.bulk}.part" if args.keep else None
    stats = test_download(uri, max_bytes=max_bytes,
                          rate_bps=parse_rate(args.rate), out_path=out)
    print(f"GET {stats['uri']}")
    print(f"  status:         {stats['status']} {stats['reason']}")
    print(f"  content-type:   {stats['content_type']}")
    print(f"  content-length: {stats['content_length'] or 'unknown (chunked)'}")
    print(f"  content-range:  {stats['content_range']}")
    print(f"  received:       {stats['bytes']:,} bytes in {stats['seconds']} s "
          f"({stats['rate_bps'] / 1e6:.1f} MB/s)")
    if stats.get("path"):
        print(f"  saved to:       {stats['path']}")


def _cmd_download_bulk(args) -> None:
    if args.uri:
        uri = args.uri
    else:
        manifest = load_manifest(_manifest_path(args))
        uri = resolve_entry(manifest, args.bulk).get("download_uri")
        if not uri:
            raise SystemExit(f"no download_uri resolved for bulk type {args.bulk!r}")
    if args.out:
        out = Path(args.out)
    else:
        out = config.DATA_DIR / Path(uri.split("?", 1)[0]).name
    rate = parse_rate(args.rate)
    print(f"downloading {uri} -> {out} "
          f"({f'{rate / 1e6:.1f} MB/s' if rate else 'unlimited rate'})")
    stats = download_bulk_file(uri, out, rate_bps=rate,
                               chunk_size=parse_rate(args.chunk))
    if stats["resumed"]:
        print(f"done: {stats['bytes']:,} bytes total "
              f"({stats['resumed']:,} resumed, {stats['downloaded']:,} new)")
    else:
        print(f"done: {stats['bytes']:,} bytes")


def _cmd_download(args) -> None:
    conn = connect(_db_path(args))
    kinds = tuple(args.kind.split(","))
    for kind in kinds:
        if kind not in ("art", "normal", "printing"):
            raise SystemExit(f"unknown kind {kind!r}; use art,normal,printing")
    stats = download_images(
        conn, kinds=kinds, workers=args.workers, force=args.force,
        limit=args.limit, delay=args.delay,
    )
    print(f"done: {stats['done']} downloaded, {stats['failed']} failed")
    for error in stats["errors"][:20]:
        print(f"  - {error}")
    conn.close()


def _cmd_verify(args) -> None:
    conn = connect(_db_path(args))
    kinds = tuple(args.kind.split(","))
    for kind in kinds:
        if kind not in ("art", "normal", "printing"):
            raise SystemExit(f"unknown kind {kind!r}; use art,normal,printing")
    stats = verify_images(conn, kinds=kinds, fix=args.fix)
    for kind in kinds:
        s = stats[kind]
        print(f"{kind:<7}: {s['files']:,}/{s['expected']:,} files on disk "
              f"({len(s['missing']):,} missing)")
        for missing_id in s["missing"][:10]:
            print(f"  missing: {missing_id}")
        if len(s["missing"]) > 10:
            print(f"  ... and {len(s['missing']) - 10:,} more")
    if any(stats[k]["missing"] for k in kinds):
        print("run `download --kind <kind>` to fetch the missing images")
    if args.fix:
        print("cleared stale/missing paths in the database")
    conn.close()


def _bulk_target(uri: str) -> Path:
    return config.DATA_DIR / Path(uri.split("?", 1)[0]).name


def _download_bulk(bulk: str, entry: dict, rate: int, chunk: int) -> Path:
    """Download one bulk type, skipping when the local file already matches."""
    uri = entry.get("download_uri")
    if not uri:
        raise SystemExit(f"no download_uri resolved for bulk type {bulk!r}")
    size = entry.get("size")
    size_txt = f"{size / 1e6:8.1f} MB" if isinstance(size, (int, float)) else "       ?"
    print(f"  {bulk:<15} updated {entry.get('updated_at', '-')}  {size_txt}")
    out = _bulk_target(uri)
    if (isinstance(size, (int, float)) and out.is_file()
            and out.stat().st_size == size):
        print(f"  {bulk:<15} already up to date -> {out.name}")
        return out
    stats = download_bulk_file(uri, out, rate_bps=rate, chunk_size=chunk)
    print(f"  {bulk:<15} -> {out} ({stats['bytes'] / 1e6:.1f} MB)")
    return out


def _cmd_update(args) -> None:
    """One-shot Scryfall refresh: manifest, bulk data, optional ingest + images."""
    from .download import connect, download_images

    rate = parse_rate(args.rate)
    chunk = parse_rate(args.chunk)
    manifest_path = config.DATA_DIR / MANIFEST_FILENAME

    print("[1/4] fetching bulk-data manifest")
    manifest = fetch_manifest(out_path=manifest_path)
    print(f"      {len(manifest.get('data', []))} bulk types -> {manifest_path}")

    bulks = ["all_cards"] if args.skip_artwork else ["unique_artwork", "all_cards"]
    files: list[Path] = []
    print("[2/4] resolving and downloading bulk data")
    for bulk in bulks:
        entry = resolve_entry(manifest, bulk)
        files.append(_download_bulk(bulk, entry, rate, chunk))

    if not args.ingest:
        print("[3/4] skipping ingest (pass --ingest to run mtg_artdb ingest)")
    else:
        print("[3/4] ingesting into artdb (mtg_artdb)")
        repo = config.MTG_ROOT / "mtg-db"
        cmd = [sys.executable, "-m", "mtg_artdb", "ingest", *[str(f) for f in files]]
        if args.langs is not None:
            cmd += ["--langs", args.langs]
        if not (repo / "mtg_artdb").is_dir():
            raise SystemExit(f"mtg-db repo not found at {repo}; cannot ingest")
        subprocess.run(cmd, cwd=repo, check=True)

    if not args.images:
        print("[4/4] skipping images (pass --images to download art,normal,printing)")
    else:
        print("[4/4] downloading images (art,normal,printing)")
        conn = connect(_db_path(args))
        stats = download_images(
            conn, kinds=("art", "normal", "printing"),
            workers=args.workers, force=args.force, delay=args.delay,
        )
        print(f"      {stats['done']} downloaded, {stats['failed']} failed")
        for error in stats["errors"][:20]:
            print(f"        - {error}")
        conn.close()

    print("Scryfall update complete.")


def _print_verify(kinds, stats) -> None:
    for kind in kinds:
        s = stats[kind]
        print(f"  {kind:<9}: {s['files']:,}/{s['expected']:,} files on disk "
              f"({len(s['missing']):,} missing)")


def _cmd_update_images(args) -> None:
    """Download all image kinds, then verify every file is on disk."""
    conn = connect(_db_path(args))
    kinds = tuple(args.kind.split(","))
    for kind in kinds:
        if kind not in ("art", "normal", "printing"):
            raise SystemExit(f"unknown kind {kind!r}; use art,normal,printing")

    print(f"downloading images: {', '.join(kinds)}")
    stats = download_images(
        conn, kinds=kinds, workers=args.workers, force=args.force,
        limit=args.limit, delay=args.delay,
    )
    print(f"  downloaded {stats['done']}, failed {stats['failed']}")
    for error in stats["errors"][:20]:
        print(f"    - {error}")

    print("verifying images")
    vstats = verify_images(conn, kinds=kinds, fix=args.fix)
    _print_verify(kinds, vstats)
    conn.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scryfall_fetch",
        description="Download Scryfall bulk data + card images into mtg-db/data.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("fetch-manifest",
                       help="fetch the Scryfall bulk-data manifest to disk")
    p.add_argument("--out", help=f"output path (default: data/{MANIFEST_FILENAME})")
    p.set_defaults(func=_cmd_fetch_manifest)

    p = sub.add_parser("resolve",
                       help="resolve a bulk type from the cached manifest to its URI")
    p.add_argument("--bulk", default="unique_artwork", choices=config.BULK_TYPES)
    p.add_argument("--manifest", help=f"manifest path (default: data/{MANIFEST_FILENAME})")
    p.set_defaults(func=_cmd_resolve)

    p = sub.add_parser("test-download",
                       help="download a small chunk of a bulk file to verify the CDN")
    p.add_argument("--bulk", default="unique_artwork", choices=config.BULK_TYPES)
    p.add_argument("--uri", help="direct URI to test (overrides --bulk)")
    p.add_argument("--max-bytes", default="1m", help="bytes to fetch (default: 1m)")
    p.add_argument("--rate", default="0", help="rate limit (k/m/g suffix, 0 = unlimited)")
    p.add_argument("--keep", action="store_true",
                   help="save the test chunk to data/test-<bulk>.part")
    p.add_argument("--manifest", help=f"manifest path (default: data/{MANIFEST_FILENAME})")
    p.set_defaults(func=_cmd_test_download)

    p = sub.add_parser("download-bulk",
                       help="download a bulk file with rate limiting (resumes .part)")
    p.add_argument("--bulk", default="unique_artwork", choices=config.BULK_TYPES)
    p.add_argument("--uri", help="direct URI to download (overrides --bulk)")
    p.add_argument("--out", help="output path (default: data/<basename of download URI>)")
    p.add_argument("--rate", default="0", help="rate limit (k/m/g suffix, 0 = unlimited)")
    p.add_argument("--chunk", default="1m", help="read chunk size (default: 1m)")
    p.add_argument("--manifest", help=f"manifest path (default: data/{MANIFEST_FILENAME})")
    p.set_defaults(func=_cmd_download_bulk)

    p = sub.add_parser("update",
                       help="one-shot refresh: manifest, bulk data, optional ingest + images")
    p.add_argument("--rate", default="8m", help="bulk download rate limit (default: 8m)")
    p.add_argument("--chunk", default="1m", help="bulk read chunk size (default: 1m)")
    p.add_argument("--skip-artwork", action="store_true",
                   help="download only all_cards (skip unique_artwork)")
    p.add_argument("--ingest", action="store_true",
                   help="run `mtg_artdb ingest` on the downloaded files (mtg-db repo)")
    p.add_argument("--langs", default=None,
                   help="pass --langs to mtg_artdb ingest ('' = every language)")
    p.add_argument("--images", action="store_true",
                   help="download art,normal,printing images after the bulk step")
    p.add_argument("--workers", type=int, default=16, help="image download workers")
    p.add_argument("--delay", type=float, default=0.1,
                   help="seconds between image CDN requests (default: 0.1)")
    p.add_argument("--force", action="store_true", help="re-download existing images")
    p.add_argument("--db", help="artdb path (default: data/scryfall-images/artdb.sqlite)")
    p.set_defaults(func=_cmd_update)

    p = sub.add_parser("update-images",
                       help="download all image kinds, then verify them")
    p.add_argument("--kind", default="art,normal,printing",
                   help="comma-separated: art,normal,printing (default: all three)")
    p.add_argument("--workers", type=int, default=16)
    p.add_argument("--delay", type=float, default=0.1,
                   help="seconds between CDN requests, globally (default: 0.1)")
    p.add_argument("--force", action="store_true", help="re-download existing files")
    p.add_argument("--limit", type=int, help="only process N rows (for testing)")
    p.add_argument("--fix", action="store_true",
                   help="clear stale/missing paths so a later run re-fetches them")
    p.add_argument("--db", help="artdb path (default: data/scryfall-images/artdb.sqlite)")
    p.set_defaults(func=_cmd_update_images)

    p = sub.add_parser("download", help="download artwork images from the Scryfall CDN")
    p.add_argument("--kind", default="art,normal",
                   help="comma-separated: art,normal,printing (printing = full card per printing)")
    p.add_argument("--workers", type=int, default=16)
    p.add_argument("--delay", type=float, default=0.5,
                   help="seconds between CDN requests, globally (default: 0.5, 0 = none)")
    p.add_argument("--force", action="store_true", help="re-download existing files")
    p.add_argument("--limit", type=int, help="only process N artworks (for testing)")
    p.add_argument("--db", help="artdb path (default: data/scryfall-images/artdb.sqlite)")
    p.set_defaults(func=_cmd_download)

    p = sub.add_parser("verify",
                       help="verify downloaded image files exist for all artworks")
    p.add_argument("--kind", default="art,normal",
                   help="comma-separated: art,normal,printing")
    p.add_argument("--fix", action="store_true",
                   help="clear DB paths for missing files so `download` re-fetches them")
    p.add_argument("--db", help="artdb path (default: data/scryfall-images/artdb.sqlite)")
    p.set_defaults(func=_cmd_verify)

    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    args.func(args)
