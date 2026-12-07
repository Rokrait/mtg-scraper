"""--refresh-catalog really re-scrapes and never leaves a half-empty catalog."""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "scrape_cardmarket_precon_prices.py"


@pytest.fixture()
def script():
    spec = importlib.util.spec_from_file_location("precon_price_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _catalog(complete: bool, products: int) -> dict:
    return {
        "schema_version": 2,
        "complete": complete,
        "expansions": [{
            "id": "1", "name": "Test Set", "scraped": complete,
            "products": [{"name": f"Deck {n}", "url": f"https://www.cardmarket.com/en/Magic/Products/Preconstructed-Decks/D{n}"}
                         for n in range(products)],
        }],
    }


def _args(catalog: Path) -> argparse.Namespace:
    return argparse.Namespace(
        catalog=catalog, delay=2.0, browser=False, headless=False, launch_chrome=True,
        browser_profile=None, chrome_executable=None, chrome_cdp_url=None,
        chrome_user_data_dir="var/cardmarket-chrome-profile", browser_wait=5.0,
        challenge_wait=180.0, verbose=False)


def _fake_run(write: dict | None, calls: list):
    def run(command, **_kwargs):
        calls.append(command)
        out = Path(command[command.index("--output") + 1])
        if write is not None:
            out.write_text(json.dumps(write), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0)
    return run


def test_refresh_uses_fresh_and_a_staging_file_then_replaces_the_catalog(script, tmp_path, monkeypatch):
    catalog = tmp_path / "cardmarket_preconstructed_decks.json"
    catalog.write_text(json.dumps(_catalog(True, 2)), encoding="utf-8")
    calls: list = []
    monkeypatch.setattr(script.subprocess, "run", _fake_run(_catalog(True, 5), calls))

    assert script._refresh_catalog(_args(catalog)) is True

    command = calls[0]
    assert "--fresh" in command
    staging = script.catalog_staging_path(catalog)
    assert command[command.index("--output") + 1] == str(staging)
    assert len(json.loads(catalog.read_text())["expansions"][0]["products"]) == 5
    assert not staging.exists()


def test_incomplete_refresh_keeps_the_old_catalog(script, tmp_path, monkeypatch):
    catalog = tmp_path / "cardmarket_preconstructed_decks.json"
    catalog.write_text(json.dumps(_catalog(True, 2)), encoding="utf-8")
    calls: list = []
    monkeypatch.setattr(script.subprocess, "run", _fake_run(_catalog(False, 1), calls))

    assert script._refresh_catalog(_args(catalog)) is False

    assert len(json.loads(catalog.read_text())["expansions"][0]["products"]) == 2
    assert script.catalog_staging_path(catalog).exists()


def test_an_unfinished_refresh_resumes_without_fresh(script, tmp_path, monkeypatch):
    catalog = tmp_path / "cardmarket_preconstructed_decks.json"
    catalog.write_text(json.dumps(_catalog(True, 2)), encoding="utf-8")
    script.catalog_staging_path(catalog).write_text(json.dumps(_catalog(False, 1)), encoding="utf-8")
    calls: list = []
    monkeypatch.setattr(script.subprocess, "run", _fake_run(_catalog(True, 4), calls))

    assert script._refresh_catalog(_args(catalog)) is True

    assert "--fresh" not in calls[0]
    assert len(json.loads(catalog.read_text())["expansions"][0]["products"]) == 4


def test_main_stops_with_an_error_when_the_refresh_is_incomplete(script, tmp_path, monkeypatch):
    catalog = tmp_path / "cardmarket_preconstructed_decks.json"
    catalog.write_text(json.dumps(_catalog(True, 2)), encoding="utf-8")
    monkeypatch.setattr(script.subprocess, "run", _fake_run(_catalog(False, 1), []))
    monkeypatch.setattr(script, "_targets", lambda _args: pytest.fail("must not price after a failed refresh"))

    assert script.main(["--refresh-catalog", "--catalog", str(catalog)]) == 1


@pytest.mark.parametrize(("extra", "complete", "ingests", "exit_code"), [
    ([], True, True, 0),
    ([], False, False, 1),
    (["--match", "Deck"], False, False, 0),
    (["--no-ingest"], True, False, 0),
])
def test_refresh_ingests_only_a_complete_full_scrape(
        script, tmp_path, monkeypatch, extra, complete, ingests, exit_code):
    catalog = tmp_path / "custom-catalog.json"
    output = tmp_path / "custom-prices.json"
    db_repo = tmp_path / "mtg-db"
    (db_repo / "mtg_artdb").mkdir(parents=True)
    monkeypatch.setattr(script, "REPO_ROOT", tmp_path / "mtg-scraper")
    catalog.write_text(json.dumps(_catalog(True, 1)), encoding="utf-8")
    monkeypatch.setattr(script, "_refresh_catalog", lambda args: True)
    events = []

    class Scraper:
        def __init__(self, **kwargs):
            pass

        def close(self):
            events.append("closed")

    def scrape(scraper, targets, path, **kwargs):
        events.append("scraped")
        return {"products": {}, "complete": complete}

    def run(command, *, cwd, check):
        assert command == [
            script.sys.executable, "-m", "mtg_artdb", "ingest-precon", "--update-cardmarket",
            "--cardmarket", str(catalog), "--prices", str(output),
        ]
        assert cwd == db_repo and check
        events.append("ingested")

    monkeypatch.setattr(script, "CardmarketPreconPriceScraper", Scraper)
    monkeypatch.setattr(script, "scrape_prices", scrape)
    monkeypatch.setattr(script.subprocess, "run", run)
    assert script.main(["--refresh-catalog", "--catalog", str(catalog), "--output", str(output), *extra]) == exit_code
    assert events == ["scraped", "closed"] + (["ingested"] if ingests else [])
