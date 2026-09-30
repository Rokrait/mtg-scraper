"""Transparent Scryfall bulk-data download pipeline.

Each step is an explicit command, so the flow is visible end to end:

    fetch-manifest  -> save https://api.scryfall.com/bulk-data to disk
    resolve         -> pick a bulk type, print its download URI + size
    test-download   -> fetch a small chunk to verify the CDN and throttle
    download-bulk   -> full download with rate limiting (and resume)

Ingest is NOT here: run mtg-db's ``python -m mtg_artdb ingest <file>`` after.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Iterator

from . import config

MANIFEST_FILENAME = "bulk-manifest.json"

_RATE_SUFFIXES = {"k": 1 << 10, "m": 1 << 20, "g": 1 << 30}


def parse_rate(value: str) -> int:
    """Parse a rate/size like '8m', '500k', '1048576' into bytes. 0 = unlimited."""
    text = str(value).strip().lower()
    if not text:
        return 0
    multiplier = 1
    if text[-1] in _RATE_SUFFIXES:
        multiplier = _RATE_SUFFIXES[text[-1]]
        text = text[:-1]
    try:
        number = float(text)
    except ValueError:
        raise ValueError(
            f"invalid rate/size {value!r}; use bytes or a k/m/g suffix (e.g. '8m')"
        ) from None
    if number < 0:
        raise ValueError(f"invalid rate/size {value!r}: must be >= 0")
    return int(number * multiplier)


def _urlopen(url: str, headers: dict | None = None, timeout: float = 300.0):
    merged = {
        "User-Agent": config.USER_AGENT,
        "Accept": "application/json;q=0.9,*/*;q=0.8",
    }
    if headers:
        merged.update(headers)
    try:
        return urllib.request.urlopen(
            urllib.request.Request(url, headers=merged), timeout=timeout
        )
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")[:500]
        except Exception:
            pass
        raise RuntimeError(
            f"HTTP {exc.code} {exc.reason} for {url}: {body}"
        ) from exc


def _read_throttled(
    resp,
    chunk_size: int,
    rate_bps: int,
) -> Iterator[bytes]:
    """Yield response chunks, sleeping to stay at or below rate_bps."""
    start = time.monotonic()
    done = 0
    while True:
        chunk = resp.read(chunk_size)
        if not chunk:
            break
        yield chunk
        done += len(chunk)
        if rate_bps:
            target = done / rate_bps
            elapsed = time.monotonic() - start
            if elapsed < target:
                time.sleep(target - elapsed)


def fetch_manifest(
    out_path: str | Path | None = None,
    bulk_api_url: str = config.BULK_API_URL,
    timeout: float = 60.0,
) -> dict:
    """Download the bulk-data manifest and save it to disk (atomic write)."""
    out_path = Path(out_path or (config.DATA_DIR / MANIFEST_FILENAME))
    with _urlopen(bulk_api_url, timeout=timeout) as resp:
        manifest = json.load(resp)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".part")
    tmp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    tmp.replace(out_path)
    return manifest


def load_manifest(path: str | Path | None = None) -> dict:
    """Read a previously fetched manifest from disk."""
    path = Path(path or (config.DATA_DIR / MANIFEST_FILENAME))
    if not path.is_file():
        raise FileNotFoundError(
            f"manifest not found: {path} (run fetch-manifest first)"
        )
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_bulk(manifest: dict, bulk_type: str) -> dict:
    """Return the manifest entry for a bulk type."""
    for item in manifest.get("data", []):
        if item.get("type") == bulk_type:
            return item
    available = ", ".join(sorted(i.get("type", "") for i in manifest.get("data", [])))
    raise ValueError(
        f"bulk type {bulk_type!r} not in manifest; available: {available}"
    )


_DOWNLOAD_URI_KEYS = (
    "download_uri",
    "jsonl_download_uri",
    "download_url",
    "compressed_download_uri",
    "download",
)


def _normalize_download_uri(detail: dict) -> dict:
    if detail.get("download_uri"):
        return detail
    for key in _DOWNLOAD_URI_KEYS:
        if detail.get(key):
            detail = dict(detail)
            detail["download_uri"] = detail[key]
            return detail
    return detail


def fetch_bulk_entry(entry: dict, timeout: float = 60.0) -> dict:
    """GET an individual bulk-data URI for the full entry (download_uri, size).

    Newer Scryfall manifests only carry type/id/uri; the per-entry endpoint
    holds the download_uri, size, and encodings.
    """
    uri = entry.get("uri")
    if not uri:
        raise ValueError(
            f"bulk entry {entry.get('type')!r} has neither 'uri' nor 'download_uri'"
        )
    with _urlopen(uri, timeout=timeout) as resp:
        detail = json.load(resp)
    detail.setdefault("type", entry.get("type"))
    return _normalize_download_uri(detail)


def resolve_entry(manifest: dict, bulk_type: str, timeout: float = 60.0) -> dict:
    """Resolve a bulk type to its full entry, fetching the detail record
    when the manifest entry has no download_uri yet."""
    entry = resolve_bulk(manifest, bulk_type)
    if entry.get("download_uri"):
        return entry
    return fetch_bulk_entry(entry, timeout=timeout)


def test_download(
    uri: str,
    max_bytes: int = 1 << 20,
    rate_bps: int = 0,
    out_path: str | Path | None = None,
    timeout: float = 120.0,
) -> dict:
    """Fetch the first max_bytes of a bulk URI via Range and report the result."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be > 0")
    headers = {"Range": f"bytes=0-{max_bytes - 1}"}
    start = time.monotonic()
    with _urlopen(uri, headers=headers, timeout=timeout) as resp:
        stats = {
            "uri": uri,
            "status": resp.status,
            "reason": getattr(resp, "reason", ""),
            "content_type": resp.headers.get("Content-Type", ""),
            "content_length": resp.headers.get("Content-Length", ""),
            "content_range": resp.headers.get("Content-Range") or "-",
        }
        body = bytearray()
        for chunk in _read_throttled(resp, 1 << 16, rate_bps):
            body.extend(chunk)
            if len(body) >= max_bytes:
                break
    elapsed = time.monotonic() - start
    stats["bytes"] = len(body)
    stats["seconds"] = round(elapsed, 2)
    stats["rate_bps"] = int(len(body) / elapsed) if elapsed > 0 else 0
    if out_path:
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(bytes(body))
        stats["path"] = str(out_path)
    return stats


def download_bulk_file(
    uri: str,
    out_path: str | Path,
    rate_bps: int = 0,
    chunk_size: int = 1 << 20,
    timeout: float = 600.0,
) -> dict:
    """Stream a bulk file to disk with rate limiting; resume partial files.

    Writes to a .part file first and renames on completion. If a partial
    .part (or final) file exists, a Range request resumes it when the server
    supports it (HTTP 206); otherwise the download restarts from scratch.
    """
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(out_path.suffix + ".part")

    target = None
    mode = "wb"
    headers = None
    if tmp_path.is_file() and tmp_path.stat().st_size > 0:
        target, mode = tmp_path, "ab"
    elif out_path.is_file() and out_path.stat().st_size > 0:
        target, mode = out_path, "ab"
    if mode == "ab":
        headers = {"Range": f"bytes={target.stat().st_size}-"}

    for attempt in range(2):
        resp = _urlopen(uri, headers=headers, timeout=timeout)
        if mode == "ab" and resp.status != 206:
            resp.close()
            if target is not None:
                target.unlink(missing_ok=True)
            target, mode, headers = None, "wb", None
            continue
        break

    resume_from = target.stat().st_size if target else 0
    done = 0
    start = time.monotonic()
    with resp:
        total = int(resp.headers.get("Content-Length") or 0)
        if resume_from and resp.status == 206:
            total += resume_from
        else:
            resume_from = 0
        fh_path = target if target is not None else tmp_path
        with open(fh_path, mode) as fh:
            for chunk in _read_throttled(resp, chunk_size, rate_bps):
                fh.write(chunk)
                done += len(chunk)
                if total:
                    pct = (resume_from + done) / total * 100
                    mb = (resume_from + done) / 1e6
                    rate = mb / max(time.monotonic() - start, 0.001)
                    print(
                        f"\r  downloading: {pct:5.1f}%  ({mb:6.1f} MB, {rate:5.1f} MB/s)",
                        end="", flush=True,
                    )
    if total:
        print()

    if target is None or target == tmp_path:
        tmp_path.replace(out_path)
    return {
        "path": str(out_path),
        "bytes": resume_from + done,
        "downloaded": done,
        "resumed": resume_from,
        "total": total,
    }
