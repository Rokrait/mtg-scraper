"""Bulk-pipeline tests against a local HTTP server (no external network)."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scryfall_fetch.bulk import (
    download_bulk_file,
    fetch_bulk_entry,
    fetch_manifest,
    load_manifest,
    parse_rate,
    resolve_bulk,
    resolve_entry,
    test_download,
)

PAYLOAD = bytes(range(256)) * 4096  # 1 MiB


class _Handler(BaseHTTPRequestHandler):
    manifest: dict = {}
    payload: bytes = b""
    base: str = ""

    def _serve(self, body: bytes, status: int, content_range: str | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        if content_range:
            self.send_header("Content-Range", content_range)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/manifest":
            self._serve(json.dumps(self.manifest).encode(), 200)
            return
        if self.path.startswith("/bulk-data/"):
            detail = {
                "object": "bulk_data",
                "id": "bulk-1",
                "type": "unique_artwork",
                "compressed_size": len(self.payload),
                "jsonl_download_uri": f"{self.base}/bulk",
            }
            self._serve(json.dumps(detail).encode(), 200)
            return
        if self.path == "/bulk":
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes="):
                spec = rng[6:]
                if spec.endswith("-"):
                    start = int(spec[:-1])
                    end = len(self.payload) - 1
                else:
                    start, end = (int(x) for x in spec.split("-", 1))
                body = self.payload[start:end + 1]
                self._serve(body, 206, f"bytes {start}-{start + len(body) - 1}/{len(self.payload)}")
            else:
                self._serve(self.payload, 200)
            return
        self._serve(b"not found", 404)

    def log_message(self, *args) -> None:
        pass


class BulkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = HTTPServer(("127.0.0.1", 0), _Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        _Handler.base = cls.base
        _Handler.manifest = {
            "data": [
                {
                    "type": "unique_artwork",
                    "id": "bulk-1",
                    "uri": f"{cls.base}/bulk-data/bulk-1",
                    "updated_at": "2024-01-01T00:00:00Z",
                },
                {
                    "type": "default_cards",
                    "download_uri": f"{cls.base}/bulk",
                    "size": 100,
                },
            ]
        }
        _Handler.payload = PAYLOAD

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_parse_rate(self) -> None:
        self.assertEqual(parse_rate("8m"), 8 << 20)
        self.assertEqual(parse_rate("500k"), 500 << 10)
        self.assertEqual(parse_rate("1g"), 1 << 30)
        self.assertEqual(parse_rate("1048576"), 1 << 20)
        self.assertEqual(parse_rate("0"), 0)
        self.assertEqual(parse_rate("1.5m"), int(1.5 * (1 << 20)))
        with self.assertRaises(ValueError):
            parse_rate("fast")
        with self.assertRaises(ValueError):
            parse_rate("-1")

    def test_fetch_manifest_saves_and_resolves(self) -> None:
        path = self.root / "bulk-manifest.json"
        manifest = fetch_manifest(out_path=path, bulk_api_url=f"{self.base}/manifest")
        self.assertEqual(len(manifest["data"]), 2)
        self.assertTrue(path.is_file())
        self.assertEqual(load_manifest(path)["data"][0]["type"], "unique_artwork")

        entry = resolve_bulk(load_manifest(path), "unique_artwork")
        self.assertEqual(entry["uri"], f"{self.base}/bulk-data/bulk-1")
        self.assertIsNone(entry.get("download_uri"))

        detail = resolve_entry(load_manifest(path), "unique_artwork")
        self.assertEqual(detail["download_uri"], f"{self.base}/bulk")
        self.assertEqual(detail["compressed_size"], len(PAYLOAD))

    def test_old_style_entry_resolves_directly(self) -> None:
        path = self.root / "m.json"
        fetch_manifest(out_path=path, bulk_api_url=f"{self.base}/manifest")
        detail = resolve_entry(load_manifest(path), "default_cards")
        self.assertEqual(detail["download_uri"], f"{self.base}/bulk")
        self.assertEqual(detail["size"], 100)

    def test_fetch_bulk_entry_missing_uri(self) -> None:
        with self.assertRaises(ValueError):
            fetch_bulk_entry({"type": "ghost", "name": "Ghost"})

    def test_load_manifest_missing_file(self) -> None:
        with self.assertRaises(FileNotFoundError):
            load_manifest(self.root / "nope.json")

    def test_resolve_unknown_type(self) -> None:
        path = self.root / "m.json"
        fetch_manifest(out_path=path, bulk_api_url=f"{self.base}/manifest")
        with self.assertRaises(ValueError):
            resolve_bulk(load_manifest(path), "no-such-type")

    def test_test_download_fetches_only_range(self) -> None:
        stats = test_download(f"{self.base}/bulk", max_bytes=65536)
        self.assertEqual(stats["status"], 206)
        self.assertEqual(stats["bytes"], 65536)
        self.assertEqual(stats["content_range"], f"bytes 0-65535/{len(PAYLOAD)}")

    def test_test_download_keep_saves_chunk(self) -> None:
        out = self.root / "test-chunk.part"
        stats = test_download(f"{self.base}/bulk", max_bytes=1024, out_path=out)
        self.assertEqual(stats["path"], str(out))
        self.assertEqual(out.read_bytes(), PAYLOAD[:1024])

    def test_download_bulk_full(self) -> None:
        out = self.root / "bulk.json.gz"
        stats = download_bulk_file(f"{self.base}/bulk", out, chunk_size=1 << 18)
        self.assertEqual(out.read_bytes(), PAYLOAD)
        self.assertEqual(stats["resumed"], 0)
        self.assertEqual(stats["bytes"], len(PAYLOAD))
        self.assertFalse(out.with_suffix(out.suffix + ".part").exists())

    def test_download_bulk_resumes_partial_file(self) -> None:
        out = self.root / "bulk.json.gz"
        part = out.with_suffix(out.suffix + ".part")
        part.write_bytes(PAYLOAD[:1000])
        stats = download_bulk_file(f"{self.base}/bulk", out, chunk_size=1 << 18)
        self.assertEqual(out.read_bytes(), PAYLOAD)
        self.assertEqual(stats["resumed"], 1000)
        self.assertEqual(stats["downloaded"], len(PAYLOAD) - 1000)

    def test_download_bulk_rate_limited(self) -> None:
        payload = bytes(range(256)) * 512  # 128 KiB
        _Handler.payload = payload
        try:
            out = self.root / "slow.json.gz"
            start = time.monotonic()
            stats = download_bulk_file(f"{self.base}/bulk", out,
                                       rate_bps=256 << 10, chunk_size=1 << 15)
            elapsed = time.monotonic() - start
            self.assertEqual(out.read_bytes(), payload)
            self.assertEqual(stats["bytes"], len(payload))
            self.assertGreaterEqual(elapsed, 0.25)
        finally:
            _Handler.payload = PAYLOAD


if __name__ == "__main__":
    unittest.main()
