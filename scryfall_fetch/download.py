"""Idempotent artwork image downloader for the Scryfall CDN.

Records the local file paths in the artdb ``artworks`` table (it opens the
SQLite file directly; no mtg-db import). Mounts/downloads image bytes only.
"""

from __future__ import annotations

import concurrent.futures
import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config

_RETRIES = 3
_BACKOFF = 2.0

# Per-printing full-card images. The `artworks` table stores one image per
# unique illustration, which is lossy for reprints that share art (World
# Championship decks, promos): they all resolve to the representative
# printing's frame. `printing` kind stores the exact full card per printing,
# keyed by scryfall_id and recorded in `printings.normal_path`.
PRINTING_DIRNAME = "printing"
PRINTING_KINDS = ("art", "normal", "printing")

# Scryfall asks for 50-100 ms between API/CDN requests; we default to a
# politer 500 ms, enforced globally across all worker threads.
_MIN_REQUEST_INTERVAL = 0.5
_REQUEST_LOCK = threading.Lock()
_last_request = 0.0

_WRITE_LOCK = threading.Lock()

ART_FIELDS = ("art_url", "art_path")
NORMAL_FIELDS = ("normal_url", "normal_path")


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Open the artdb for image-path updates (WAL, row access by name)."""
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _fetch(url: str, timeout: float = 60.0, delay: float = _MIN_REQUEST_INTERVAL) -> bytes:
    global _last_request
    if delay and delay > 0:
        with _REQUEST_LOCK:
            now = time.monotonic()
            wait = _last_request + delay - now
            _last_request = max(_last_request + delay, now)
        if wait > 0:
            time.sleep(wait)
    req = urllib.request.Request(url, headers={
        "User-Agent": config.USER_AGENT,
        "Accept": "image/*;q=0.9,*/*;q=0.8",
    })
    last_error: Exception | None = None
    for attempt in range(_RETRIES):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as exc:
            last_error = exc
            if attempt < _RETRIES - 1:
                time.sleep(_BACKOFF ** attempt)
    raise RuntimeError(f"failed to fetch {url}: {last_error}")


def _suffix_from_url(url: str) -> str:
    path = url.split("?", 1)[0]
    suffix = Path(path).suffix
    return suffix if suffix in (".jpg", ".jpeg", ".png") else ".jpg"


def _target_path(images_dir: Path, illustration_id: str, kind: str, url: str) -> Path:
    suffix = _suffix_from_url(url)
    name = f"{illustration_id}{f'.{kind}' if kind == 'normal' else ''}{suffix}"
    return images_dir / kind / name


def _download_one(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    kinds: tuple[str, ...],
    images_dir: Path,
    force: bool,
    delay: float = _MIN_REQUEST_INTERVAL,
) -> tuple[str, str]:
    illustration_id, name = row["illustration_id"], row["name"]
    for kind in kinds:
        url_field, path_field = (ART_FIELDS if kind == "art" else NORMAL_FIELDS)
        url, old_path = row[url_field], row[path_field]
        if not url:
            continue
        target = _target_path(images_dir, illustration_id, kind, url)
        if not force and old_path and Path(old_path).is_file() and Path(old_path).stat().st_size > 0:
            continue
        if not force and target.is_file() and target.stat().st_size > 0:
            with _WRITE_LOCK:
                conn.execute(
                    f"UPDATE artworks SET {path_field} = ? WHERE illustration_id = ?",
                    (str(target), illustration_id),
                )
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".part")
        try:
            data = _fetch(url, delay=delay)
            if not data:
                raise RuntimeError("empty response body")
            tmp.write_bytes(data)
            tmp.rename(target)
            with _WRITE_LOCK:
                conn.execute(
                    f"UPDATE artworks SET {path_field} = ? WHERE illustration_id = ?",
                    (str(target), illustration_id),
                )
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
    return illustration_id, name


def _parse_json(value: str | None) -> dict | None:
    if not value:
        return None
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


# Some printings (Alchemy "A-" rebalanced cards, lowres entries) have no
# `normal` render on the CDN even though the metadata lists one. Fall back to
# other full-card variants, best quality first.
_PRINTING_VARIANTS = ("normal", "large", "png", "small")


def _printing_normal_urls(card_json: str | None) -> list[str]:
    """Candidate full-card URLs for a printing, best variant first."""
    card = _parse_json(card_json)
    if not card:
        return []
    sources = [card.get("image_uris") or {}]
    sources.extend((face.get("image_uris") or {}) for face in card.get("card_faces") or [])
    urls: list[str] = []
    for variant in _PRINTING_VARIANTS:
        for uris in sources:
            url = uris.get(variant)
            if url and url not in urls:
                urls.append(url)
    return urls


def _printing_normal_url(card_json: str | None) -> str | None:
    """Preferred full-card URL for a printing, from its source Scryfall object."""
    urls = _printing_normal_urls(card_json)
    return urls[0] if urls else None


def _printing_target_path(images_dir: Path, scryfall_id: str, url: str) -> Path:
    suffix = _suffix_from_url(url)
    return images_dir / PRINTING_DIRNAME / f"{scryfall_id}{suffix}"


def _ensure_printing_column(conn: sqlite3.Connection) -> None:
    """Make sure ``printings.normal_path`` exists (mtg-db also migrates it)."""
    try:
        conn.execute("ALTER TABLE printings ADD COLUMN normal_path TEXT")
    except sqlite3.OperationalError:
        pass


def _printing_existing_file(images_dir: Path, scryfall_id: str) -> Path | None:
    """A previously downloaded full card for this printing, whatever its suffix."""
    for suffix in (".jpg", ".png"):
        candidate = images_dir / PRINTING_DIRNAME / f"{scryfall_id}{suffix}"
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
    return None


def _download_printing_one(
    conn: sqlite3.Connection,
    scryfall_id: str,
    card_json: str | None,
    images_dir: Path,
    force: bool,
    delay: float = _MIN_REQUEST_INTERVAL,
) -> tuple[str, str]:
    name = scryfall_id
    urls = _printing_normal_urls(card_json)
    if not urls:
        return scryfall_id, name

    if not force:
        existing = _printing_existing_file(images_dir, scryfall_id)
        if existing:
            with _WRITE_LOCK:
                conn.execute(
                    "UPDATE printings SET normal_path = ? WHERE scryfall_id = ?",
                    (str(existing), scryfall_id),
                )
            return scryfall_id, name

    last_error: Exception | None = None
    for url in urls:
        target = _printing_target_path(images_dir, scryfall_id, url)
        if not force and target.is_file() and target.stat().st_size > 0:
            existing = target
            with _WRITE_LOCK:
                conn.execute(
                    "UPDATE printings SET normal_path = ? WHERE scryfall_id = ?",
                    (str(existing), scryfall_id),
                )
            return scryfall_id, name
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".part")
        try:
            data = _fetch(url, delay=delay)
            if not data:
                raise RuntimeError("empty response body")
            tmp.write_bytes(data)
            tmp.rename(target)
            with _WRITE_LOCK:
                conn.execute(
                    "UPDATE printings SET normal_path = ? WHERE scryfall_id = ?",
                    (str(target), scryfall_id),
                )
            return scryfall_id, name
        except Exception as exc:  # noqa: BLE001 -- try the next variant
            last_error = exc
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
    if last_error:
        raise last_error
    return scryfall_id, name


def pending_printing_rows(
    conn: sqlite3.Connection,
    force: bool = False,
    limit: int | None = None,
) -> list[sqlite3.Row]:
    query = (
        "SELECT scryfall_id, MAX(card_json) AS card_json, "
        "MAX(normal_path) AS normal_path FROM printings "
        "WHERE scryfall_id IS NOT NULL AND card_json IS NOT NULL "
        "GROUP BY scryfall_id"
    )
    if not force:
        query += " HAVING MAX(normal_path) IS NULL OR MAX(normal_path) = ''"
    if limit:
        query += " LIMIT ?"
    params = [limit] if limit else []
    return conn.execute(query, params).fetchall()


def download_printing_images(
    conn: sqlite3.Connection,
    workers: int = 16,
    force: bool = False,
    limit: int | None = None,
    images_dir: str | Path | None = None,
    delay: float = _MIN_REQUEST_INTERVAL,
) -> dict:
    """Download one full-card image per printing and record it on the row."""
    images_dir = Path(images_dir or config.IMAGES_DIR)
    images_dir.mkdir(parents=True, exist_ok=True)
    _ensure_printing_column(conn)
    rows = pending_printing_rows(conn, force=force, limit=limit)
    stats = {"total": len(rows), "done": 0, "failed": 0, "errors": []}
    if not rows:
        return stats

    db_path = conn.execute("PRAGMA database_list").fetchone()["file"]
    worker_conn = connect(db_path)
    conn.commit()
    done = 0
    start = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(
                _download_printing_one, worker_conn, row["scryfall_id"],
                row["card_json"], images_dir, force, delay,
            ): row
            for row in rows
        }
        for future in concurrent.futures.as_completed(futures):
            row = futures[future]
            try:
                future.result()
                stats["done"] += 1
            except Exception as exc:
                stats["failed"] += 1
                stats["errors"].append(f"{row['scryfall_id']}: {exc}")
            done += 1
            elapsed = time.monotonic() - start
            rate = done / elapsed if elapsed > 0 else 0
            print(f"\r  downloaded {done}/{stats['total']} "
                  f"({rate:5.1f}/s, {stats['failed']} failed)", end="", flush=True)
    print()
    worker_conn.commit()
    worker_conn.close()
    conn.commit()
    return stats


def pending_rows(
    conn: sqlite3.Connection,
    kinds: tuple[str, ...] = ("art",),
    force: bool = False,
    limit: int | None = None,
) -> list[sqlite3.Row]:
    clauses = []
    params: list = []
    for kind in kinds:
        url_field, path_field = (ART_FIELDS if kind == "art" else NORMAL_FIELDS)
        clauses.append(f"({url_field} IS NOT NULL)")
        if not force:
            clauses[-1] += f" AND ({path_field} IS NULL OR {path_field} = '')"
    query = f"SELECT * FROM artworks WHERE {' OR '.join(clauses)}"
    if limit:
        query += " LIMIT ?"
        params.append(limit)
    return conn.execute(query, params).fetchall()


def download_images(
    conn: sqlite3.Connection,
    kinds: tuple[str, ...] = ("art",),
    workers: int = 16,
    force: bool = False,
    limit: int | None = None,
    images_dir: str | Path | None = None,
    delay: float = _MIN_REQUEST_INTERVAL,
) -> dict:
    """Download artwork images and record local paths in the database.

    ``kinds`` may include ``printing`` for per-printing full-card images, which
    are downloaded separately (keyed by scryfall_id) and recorded on the
    ``printings`` table instead of ``artworks``.
    """
    images_dir = Path(images_dir or config.IMAGES_DIR)
    images_dir.mkdir(parents=True, exist_ok=True)

    if "printing" in kinds:
        stats = download_printing_images(
            conn, workers=workers, force=force, limit=limit,
            images_dir=images_dir, delay=delay,
        )
        remaining = tuple(kind for kind in kinds if kind != "printing")
        if remaining:
            artwork_stats = download_images(
                conn, kinds=remaining, workers=workers, force=force,
                limit=limit, images_dir=images_dir, delay=delay,
            )
            for key in ("total", "done", "failed"):
                stats[key] += artwork_stats[key]
            stats["errors"].extend(artwork_stats["errors"])
        return stats

    rows = pending_rows(conn, kinds=kinds, force=force, limit=limit)
    stats = {"total": len(rows), "done": 0, "failed": 0, "errors": []}

    if not rows:
        return stats

    db_path = conn.execute("PRAGMA database_list").fetchone()["file"]
    worker_conn = connect(db_path)

    conn.commit()
    done = 0
    start = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(_download_one, worker_conn, row, kinds, images_dir, force,
                        delay): row
            for row in rows
        }
        for future in concurrent.futures.as_completed(futures):
            row = futures[future]
            try:
                future.result()
                stats["done"] += 1
            except Exception as exc:
                stats["failed"] += 1
                stats["errors"].append(f"{row['name']}: {exc}")
            done += 1
            elapsed = time.monotonic() - start
            rate = done / elapsed if elapsed > 0 else 0
            print(f"\r  downloaded {done}/{stats['total']} "
                  f"({rate:5.1f}/s, {stats['failed']} failed)", end="", flush=True)
    print()
    worker_conn.commit()
    worker_conn.close()
    conn.commit()
    return stats


def verify_images(
    conn: sqlite3.Connection,
    kinds: tuple[str, ...] = ("art", "normal"),
    fix: bool = False,
    images_dir: str | Path | None = None,
) -> dict[str, dict]:
    """Check every artwork with a URL has its image file on disk.

    Returns per kind: expected (rows with a URL), files (present on disk,
    size > 0), missing (URL set but no file). With fix=True, DB paths
    pointing at missing files are cleared and unrecorded files are written
    into the DB, so a later `download` run only fetches what is missing.
    """
    images_dir = Path(images_dir or config.IMAGES_DIR)
    stats: dict[str, dict] = {}
    if "printing" in kinds:
        _ensure_printing_column(conn)
        rows = conn.execute(
            "SELECT scryfall_id, card_json, normal_path FROM printings "
            "WHERE scryfall_id IS NOT NULL AND card_json IS NOT NULL "
            "GROUP BY scryfall_id"
        ).fetchall()
        missing: list[str] = []
        files = 0
        for row in rows:
            urls = _printing_normal_urls(row["card_json"])
            if not urls:
                continue
            target = Path(row["normal_path"]) if row["normal_path"] else (
                _printing_existing_file(images_dir, row["scryfall_id"])
                or _printing_target_path(images_dir, row["scryfall_id"], urls[0])
            )
            if target.is_file() and target.stat().st_size > 0:
                files += 1
                if fix and (not row["normal_path"] or row["normal_path"] != str(target)):
                    conn.execute(
                        "UPDATE printings SET normal_path = ? WHERE scryfall_id = ?",
                        (str(target), row["scryfall_id"]),
                    )
            else:
                missing.append(row["scryfall_id"])
                if fix and row["normal_path"]:
                    conn.execute(
                        "UPDATE printings SET normal_path = NULL WHERE scryfall_id = ?",
                        (row["scryfall_id"],),
                    )
        stats["printing"] = {"expected": len(rows), "files": files, "missing": missing}
        kinds = tuple(kind for kind in kinds if kind != "printing")
    for kind in kinds:
        url_field, path_field = (ART_FIELDS if kind == "art" else NORMAL_FIELDS)
        rows = conn.execute(
            f"SELECT illustration_id, {url_field}, {path_field} FROM artworks "
            f"WHERE {url_field} IS NOT NULL"
        ).fetchall()
        missing: list[str] = []
        files = 0
        for row in rows:
            path = row[path_field]
            target = Path(path) if path else _target_path(
                images_dir, row["illustration_id"], kind, row[url_field])
            if target.is_file() and target.stat().st_size > 0:
                files += 1
                if fix and (not path or path != str(target)):
                    conn.execute(
                        f"UPDATE artworks SET {path_field} = ? WHERE illustration_id = ?",
                        (str(target), row["illustration_id"]),
                    )
            else:
                missing.append(row["illustration_id"])
                if fix and path:
                    conn.execute(
                        f"UPDATE artworks SET {path_field} = NULL WHERE illustration_id = ?",
                        (row["illustration_id"],),
                    )
        stats[kind] = {"expected": len(rows), "files": files, "missing": missing}
    if fix:
        conn.commit()
    return stats
