"""Downloader tests against a local HTTP server (no external network)."""

from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scryfall_fetch.download import connect, download_images, verify_images

ARTWORKS_SCHEMA = """
CREATE TABLE artworks (
    illustration_id  TEXT PRIMARY KEY,
    name             TEXT,
    name_norm        TEXT,
    type_line        TEXT,
    oracle_text      TEXT,
    mana_cost        TEXT,
    rarity           TEXT,
    layout           TEXT,
    lang             TEXT,
    set_code         TEXT,
    set_name         TEXT,
    collector_number TEXT,
    scryfall_id      TEXT,
    oracle_id        TEXT,
    face_index       INTEGER NOT NULL DEFAULT 0,
    art_url          TEXT,
    normal_url       TEXT,
    art_path         TEXT,
    normal_path      TEXT
)
"""

IMG_BYTES = b"\xff\xd8\xff\xe0" + b"x" * 1024


class _Handler(BaseHTTPRequestHandler):
    hits = 0
    lock = threading.Lock()

    def do_GET(self) -> None:
        with _Handler.lock:
            _Handler.hits += 1
        self.send_response(200)
        self.send_header("Content-Length", str(len(IMG_BYTES)))
        self.end_headers()
        self.wfile.write(IMG_BYTES)

    def log_message(self, *args) -> None:
        pass


class DownloadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = HTTPServer(("127.0.0.1", 0), _Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.conn = connect(self.root / "d.sqlite")
        self.conn.executescript(ARTWORKS_SCHEMA)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _insert_artworks(self, n: int) -> None:
        rows = []
        for i in range(n):
            iid = f"art-{i:04d}"
            rows.append((
                iid, f"Card {i}", f"card{i}", None, None, None, None, None,
                "en", "TST", None, str(i), f"sf-{i:04d}", None, 0,
                f"{self.base}/{iid}.jpg", f"{self.base}/{iid}.normal.jpg",
                None, None,
            ))
        self.conn.executemany(
            "INSERT INTO artworks (illustration_id, name, name_norm, type_line, "
            "oracle_text, mana_cost, rarity, layout, lang, set_code, set_name, "
            "collector_number, scryfall_id, oracle_id, face_index, art_url, "
            "normal_url, art_path, normal_path) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        self.conn.commit()

    def test_downloads_and_records_path(self) -> None:
        self._insert_artworks(3)
        images_dir = self.root / "images"
        stats = download_images(self.conn, workers=4, images_dir=images_dir)
        self.assertEqual(stats["done"], 3)
        self.assertEqual(stats["failed"], 0)
        for iid in ("art-0000", "art-0001", "art-0002"):
            target = images_dir / "art" / f"{iid}.jpg"
            self.assertTrue(target.is_file(), target)
            self.assertEqual(target.read_bytes(), IMG_BYTES)
            row = self.conn.execute(
                "SELECT art_path FROM artworks WHERE illustration_id = ?",
                (iid,)).fetchone()
            self.assertEqual(Path(row["art_path"]), target)

    def test_second_run_is_idempotent(self) -> None:
        self._insert_artworks(2)
        images_dir = self.root / "images"
        download_images(self.conn, workers=2, images_dir=images_dir)
        _Handler.hits = 0
        stats = download_images(self.conn, workers=2, images_dir=images_dir)
        self.assertEqual(stats["total"], 0)
        self.assertEqual(_Handler.hits, 0)

    def test_missing_art_path_reuses_existing_file(self) -> None:
        self._insert_artworks(1)
        images_dir = self.root / "images"
        download_images(self.conn, workers=2, images_dir=images_dir)
        self.conn.execute("UPDATE artworks SET art_path = NULL")
        self.conn.commit()
        _Handler.hits = 0
        stats = download_images(self.conn, workers=2, images_dir=images_dir)
        self.assertEqual(stats["done"], 1)
        self.assertEqual(_Handler.hits, 0)

    def test_normal_kind(self) -> None:
        self._insert_artworks(1)
        images_dir = self.root / "images"
        stats = download_images(self.conn, kinds=("normal",), workers=2,
                                images_dir=images_dir)
        self.assertEqual(stats["done"], 1)
        row = self.conn.execute(
            "SELECT normal_path, art_path FROM artworks").fetchone()
        self.assertTrue(row["normal_path"])
        self.assertIsNone(row["art_path"])

    def test_verify_all_present(self) -> None:
        self._insert_artworks(3)
        images_dir = self.root / "images"
        download_images(self.conn, kinds=("art", "normal"), workers=2,
                        images_dir=images_dir)
        stats = verify_images(self.conn, kinds=("art", "normal"),
                              images_dir=images_dir)
        self.assertEqual(stats["art"]["files"], 3)
        self.assertEqual(stats["normal"]["files"], 3)
        self.assertEqual(stats["art"]["missing"], [])
        self.assertEqual(stats["normal"]["missing"], [])

    def test_verify_reports_deleted_file(self) -> None:
        self._insert_artworks(2)
        images_dir = self.root / "images"
        download_images(self.conn, kinds=("art",), workers=2,
                        images_dir=images_dir)
        (images_dir / "art" / "art-0000.jpg").unlink()
        stats = verify_images(self.conn, kinds=("art",), images_dir=images_dir)
        self.assertEqual(stats["art"]["files"], 1)
        self.assertEqual(stats["art"]["missing"], ["art-0000"])

    def test_verify_fix_clears_missing_and_records_existing(self) -> None:
        self._insert_artworks(2)
        images_dir = self.root / "images"
        download_images(self.conn, kinds=("art",), workers=2,
                        images_dir=images_dir)
        (images_dir / "art" / "art-0000.jpg").unlink()
        self.conn.execute(
            "UPDATE artworks SET art_path = NULL WHERE illustration_id = 'art-0001'")
        self.conn.commit()
        verify_images(self.conn, kinds=("art",), fix=True,
                      images_dir=images_dir)
        rows = dict(self.conn.execute(
            "SELECT illustration_id, art_path FROM artworks").fetchall())
        self.assertIsNone(rows["art-0000"])
        self.assertEqual(Path(rows["art-0001"]), images_dir / "art" / "art-0001.jpg")
        _Handler.hits = 0
        stats = download_images(self.conn, kinds=("art",), workers=2,
                                images_dir=images_dir)
        self.assertEqual(stats["done"], 1)
        self.assertEqual(_Handler.hits, 1)


if __name__ == "__main__":
    unittest.main()
