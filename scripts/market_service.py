#!/usr/bin/env python3
"""HTTP job service for the mtg-builder /market section.

The mtg-builder backend talks to this service so the whole stack can run in
Docker.  The scrapers need a browser, and a container cannot open the host's
Chrome, so in Docker they *attach* to a Chrome the user starts on the host with
remote debugging enabled (default ``http://host.docker.internal:9222``).

Endpoints (all JSON):

    GET  /health
    GET  /status
    GET  /jobs
    POST /jobs                {kind: "search", userUrls, wants, filters, ...}
    POST /jobs                {kind: "wants",  name, lists?, url?, filters, exportDir?, ...}
    GET  /jobs/<id>
    POST /jobs/<id>/cancel
    POST /chrome-profile      {action: "copy"|"reset", source?, userDataDir?}

Run it manually with::

    PYTHONPATH=. .venv/bin/python scripts/market_service.py --port 9099

It uses only the standard library for the server; the scrapers are run as
subprocesses of this interpreter.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import threading
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

_log = logging.getLogger("market_service")

REPO = Path(__file__).resolve().parents[1]
SEARCH_SCRIPT = REPO / "scripts" / "scrape_cardmarket_user_offers.py"
WANTS_SCRIPT = REPO / "scripts" / "scrape_cardmarket_wants.py"
WIZARD_SCRIPT = REPO / "scripts" / "run_shopping_wizard.py"
MARKET_DIR = Path(os.environ.get("MARKET_DIR") or (REPO / "var" / "output" / "market"))
OFFERS_DB = Path(
    os.environ.get("CARDMARKET_OFFERS_DB")
    or os.environ.get("MTG_SCRAPER_OFFERS_DB")
    or (REPO / "var" / "output" / "cardmarket_offers.db"))
CDP_DEFAULT = os.environ.get("MARKET_CDP_URL") or None

MAX_JOBS = 30
MAX_LOG_LINES = 5000
CHROME_ACTION_TIMEOUT = 300


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _count_wanted_cards(wants: str) -> int:
    return sum(
        1 for line in wants.splitlines()
        if line.strip() and not line.strip().startswith("#"))


@dataclass
class Job:
    kind: str
    command: str
    sellers: list[str]
    card_count: int
    out_path: Path
    parse: Callable[[Path], Any]
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: str = "running"
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    exit_code: int | None = None
    error: str | None = None
    result: Any = None
    log: list[str] = field(default_factory=list)
    cancel_requested: bool = False
    process: subprocess.Popen | None = None

    def summary(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "status": self.status,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
            "sellers": self.sellers,
            "cardCount": self.card_count,
            "exitCode": self.exit_code,
            "error": self.error,
            "result": self.result,
            "lineCount": len(self.log),
        }

    def detail(self) -> dict:
        data = self.summary()
        data["log"] = list(self.log)
        data["command"] = self.command
        return data


_JOBS: dict[str, Job] = {}
_LOCK = threading.Lock()


def _push(job: Job, line: str) -> None:
    with _LOCK:
        job.log.append(line)
        if len(job.log) > MAX_LOG_LINES:
            del job.log[: len(job.log) - MAX_LOG_LINES]
        job.updated_at = _now()


def _prune() -> None:
    with _LOCK:
        if len(_JOBS) <= MAX_JOBS:
            return
        finished = sorted(
            (job for job in _JOBS.values() if job.status != "running"),
            key=lambda job: job.created_at)
        while len(_JOBS) > MAX_JOBS and finished:
            _JOBS.pop(finished.pop(0).id, None)


def _reader(job: Job, stream) -> None:
    try:
        for raw in iter(stream.readline, b""):
            _push(job, raw.decode("utf-8", "replace").rstrip("\r\n"))
    finally:
        stream.close()


def _finish(job: Job, code: int | None) -> None:
    job.exit_code = code
    if job.cancel_requested:
        job.status = "cancelled"
    elif code == 0:
        job.status = "done"
        try:
            job.result = job.parse(job.out_path)
        except Exception as exc:  # noqa: BLE001
            job.status = "error"
            job.error = f"Scraper finished but the result could not be read: {exc}"
    else:
        job.status = "error"
        job.error = job.error or f"Scraper exited with code {code}"
    _push(job, f"[market] finished: status={job.status} exit={code}")
    _prune()


def _wait(job: Job) -> None:
    if job.process is None:
        return
    code = job.process.wait()
    _finish(job, code)


def _run_job(
        kind: str,
        args: list[str],
        sellers: list[str],
        card_count: int,
        out_path: Path,
        parse: Callable[[Path], Any]) -> dict:
    command = " ".join(args)
    job = Job(kind=kind, command=command, sellers=sellers, card_count=card_count,
              out_path=out_path, parse=parse)
    with _LOCK:
        _JOBS[job.id] = job
    _push(job, f"[market] starting: {command}")
    env = {**os.environ, "PYTHONPATH": str(REPO), "PYTHONUNBUFFERED": "1"}
    error: Exception | None = None
    try:
        job.process = subprocess.Popen(
            args, cwd=str(REPO), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    except OSError as exc:
        error = exc
    if error is not None:
        _push(job, f"[market] failed to start scraper: {error}")
        job.status = "error"
        job.error = str(error)
        _prune()
        return job.summary()
    assert job.process.stdout is not None and job.process.stderr is not None
    threading.Thread(target=_reader, args=(job, job.process.stdout), daemon=True).start()
    threading.Thread(target=_reader, args=(job, job.process.stderr), daemon=True).start()
    threading.Thread(target=_wait, args=(job,), daemon=True).start()
    return job.summary()


def _browser_args(inp: dict) -> list[str]:
    cdp = inp.get("attachCdpUrl") or CDP_DEFAULT
    args: list[str] = []
    if inp.get("chromeUserDataDir"):
        args += ["--chrome-user-data-dir", str(inp["chromeUserDataDir"])]
    if cdp:
        args += ["--browser", "--chrome-cdp-url", str(cdp)]
    elif inp.get("launchChrome") is False:
        args += ["--browser"]
    else:
        args += ["--launch-chrome"]
    return args


def start_search(inp: dict) -> dict:
    sellers = [str(s).strip() for s in (inp.get("userUrls") or []) if str(s).strip()]
    if not sellers:
        raise ValueError("Provide at least one seller URL or username")
    wants = str(inp.get("wants") or "").strip()
    if not wants:
        raise ValueError("Provide at least one wanted card")

    MARKET_DIR.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    wants_path = MARKET_DIR / f"wants-{token}.txt"
    out_path = MARKET_DIR / f"report-{token}.json"
    wants_path.write_text(wants if wants.endswith("\n") else wants + "\n", encoding="utf-8")

    args = [sys.executable, str(SEARCH_SCRIPT),
            "--wants-file", str(wants_path),
            "--output", str(out_path),
            "--delay", str(inp.get("delay", 1))]
    for seller in sellers:
        args += ["--user-url", seller]
    for filt in inp.get("filters") or []:
        if str(filt).strip():
            args += ["--filter", str(filt).strip()]
    if inp.get("maxPages"):
        args += ["--max-pages", str(int(inp["maxPages"]))]
    args += _browser_args(inp)

    return _run_job("search", args, sellers, _count_wanted_cards(wants), out_path,
                    lambda path: json.loads(path.read_text(encoding="utf-8")))


def start_wants(inp: dict) -> dict:
    MARKET_DIR.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    out_path = MARKET_DIR / f"wants-{token}.json"
    args = [sys.executable, str(WANTS_SCRIPT),
            "--output", str(out_path),
            "--delay", str(inp.get("delay", 1))]
    if inp.get("url"):
        args += ["--url", str(inp["url"])]
    if inp.get("exportDir"):
        args += ["--export-dir", str(inp["exportDir"])]
    else:
        args += ["--no-export"]
    for name in inp.get("lists") or []:
        if str(name).strip():
            args += ["--list", str(name).strip()]
    if inp.get("name"):
        args += ["--name", str(inp["name"])]
    for filt in inp.get("filters") or []:
        if str(filt).strip():
            args += ["--filter", str(filt).strip()]
    if inp.get("maxPages"):
        args += ["--max-pages", str(int(inp["maxPages"]))]
    args += _browser_args(inp)
    return _run_job("wants", args, [], 0, out_path,
                    lambda path: json.loads(path.read_text(encoding="utf-8")))


def _normalize_cardmarket_name(name: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^a-z0-9]+", " ", ascii_name.casefold())
    return " ".join(cleaned.split())


def _clean_wizard_cards(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not value:
        raise ValueError("cards must be a non-empty list")
    cards: list[dict[str, Any]] = []
    for index, raw in enumerate(value, start=1):
        if not isinstance(raw, dict):
            raise ValueError(f"card {index}: expected an object")
        name = str(raw.get("name") or "").strip()
        if not name:
            raise ValueError(f"card {index}: missing card name")
        quantity = raw.get("quantity", 1)
        if isinstance(quantity, bool) or not isinstance(quantity, (int, float)):
            raise ValueError(f"card {index}: invalid quantity")
        qty = int(quantity)
        if qty < 1:
            raise ValueError(f"card {index}: quantity must be positive")
        raw_printings = raw.get("printings") or []
        if isinstance(raw_printings, str):
            raw_printings = [raw_printings]
        if not isinstance(raw_printings, list):
            raise ValueError(f"card {index}: printings must be a list")
        printings = []
        for url in raw_printings:
            text = str(url or "").strip()
            if not text:
                continue
            if not re.match(r"^https?://", text, re.IGNORECASE):
                raise ValueError(f"card {index}: printing must be a Cardmarket URL: {text!r}")
            if text not in printings:
                printings.append(text)
        card: dict[str, Any] = {"name": name, "quantity": qty}
        if printings:
            card["printings"] = printings
        cards.append(card)
    return cards


def start_wizard(inp: dict) -> dict:
    cards = _clean_wizard_cards(inp.get("cards"))
    if not WIZARD_SCRIPT.exists():
        raise ValueError(f"Shopping wizard runner not found: {WIZARD_SCRIPT}")
    MARKET_DIR.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    wants_path = MARKET_DIR / f"wizard-{token}.json"
    out_path = MARKET_DIR / f"plan-{token}.json"
    wants_path.write_text(
        json.dumps({"cards": cards}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")

    args = [
        sys.executable, str(WIZARD_SCRIPT),
        "--wants-file", str(wants_path),
        "--plan-out", str(out_path),
        "--db", str(OFFERS_DB),
        "--delay", str(inp.get("delay", 2)),
    ]
    if inp.get("refresh"):
        args.append("--refresh")
    if inp.get("estimate"):
        args.append("--estimate")
    if inp.get("maxAgeHours") is not None:
        args += ["--max-age-hours", str(inp["maxAgeHours"])]
    if inp.get("maxExpansions") is not None:
        args += ["--max-expansions", str(int(inp["maxExpansions"]))]
    if inp.get("skipScrape"):
        args.append("--skip-scrape")
    if inp.get("noShippingFromDb"):
        args.append("--no-shipping-from-db")
    if inp.get("languages"):
        args += ["--languages", str(inp["languages"])]
    args += _browser_args(inp)
    return _run_job("wizard", args, [], len(cards), out_path,
                    lambda path: json.loads(path.read_text(encoding="utf-8")))


def card_products(name: str) -> dict:
    card_name = name.strip()
    if not card_name:
        raise ValueError("name is required")
    products: list[dict[str, str]] = []
    if OFFERS_DB.is_file():
        try:
            conn = sqlite3.connect(f"file:{OFFERS_DB}?mode=ro", uri=True)
            try:
                rows = conn.execute(
                    "SELECT p.expansion, p.url FROM products p "
                    "JOIN cards c ON c.id = p.card_id "
                    "WHERE c.normalized_name = ? "
                    "ORDER BY p.expansion COLLATE NOCASE, p.url",
                    (_normalize_cardmarket_name(card_name),)).fetchall()
            finally:
                conn.close()
            products = [{"expansion": expansion, "url": url} for expansion, url in rows]
        except sqlite3.Error as exc:
            _log.warning("card products lookup failed: %s", exc)
    return {"card": card_name, "products": products}


def get_job(job_id: str) -> dict | None:
    with _LOCK:
        job = _JOBS.get(job_id)
    return job.detail() if job else None


def list_jobs() -> list[dict]:
    with _LOCK:
        jobs = sorted(_JOBS.values(), key=lambda job: job.created_at, reverse=True)
    return [job.summary() for job in jobs]


def cancel_job(job_id: str) -> bool:
    with _LOCK:
        job = _JOBS.get(job_id)
    if job is None or job.status != "running" or job.process is None:
        return False
    job.cancel_requested = True
    _push(job, "[market] cancellation requested — sending SIGINT")
    job.process.terminate()
    return True


def chrome_profile_action(inp: dict) -> dict:
    action = inp.get("action")
    if action not in ("copy", "reset"):
        raise ValueError("action must be 'copy' or 'reset'")
    flag = "--copy-chrome-profile" if action == "copy" else "--reset-chrome-profile"
    args = [sys.executable, str(SEARCH_SCRIPT), flag]
    if inp.get("userDataDir"):
        args += ["--chrome-user-data-dir", str(inp["userDataDir"])]
    if action == "copy" and inp.get("source"):
        args += ["--chrome-source-profile", str(inp["source"])]
    env = {**os.environ, "PYTHONPATH": str(REPO), "PYTHONUNBUFFERED": "1"}
    try:
        proc = subprocess.run(
            args, cwd=str(REPO), capture_output=True, timeout=CHROME_ACTION_TIMEOUT, env=env)
    except subprocess.TimeoutExpired as exc:
        return {"ok": False, "exitCode": None, "log": f"{exc}\n[market] timed out"}
    log = (proc.stdout + proc.stderr).decode("utf-8", "replace").strip()
    return {"ok": proc.returncode == 0, "exitCode": proc.returncode, "log": log}


def status() -> dict:
    script_exists = SEARCH_SCRIPT.exists() and WANTS_SCRIPT.exists() and WIZARD_SCRIPT.exists()
    return {
        "ready": script_exists,
        "python": sys.executable,
        "script": str(SEARCH_SCRIPT),
        "repo": str(REPO),
        "pythonExists": True,
        "scriptExists": script_exists,
        "defaultCdpUrl": CDP_DEFAULT,
        "message": None if script_exists else f"Scraper scripts not found under {REPO}/scripts",
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "mtg-market/1.0"

    def _path(self) -> str:
        path = urlsplit(self.path).path
        # The mtg-builder backend proxies /api/market/*; accept both that and the
        # bare paths so the service is also usable on its own.
        if path.startswith("/api/market"):
            path = path[len("/api/market"):]
        return path.rstrip("/") or "/"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        _log.info("%s - %s", self.address_string(), fmt % args)

    def _send(self, code: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def do_GET(self) -> None:  # noqa: N802
        path = self._path()
        if path == "/health":
            self._send(200, {"status": "ok", "service": "mtg-market-scraper"})
        elif path == "/status":
            self._send(200, status())
        elif path == "/jobs":
            self._send(200, {"jobs": list_jobs()})
        elif path == "/card-products":
            query = parse_qs(urlsplit(self.path).query)
            try:
                self._send(200, card_products(query.get("name", [""])[0]))
            except ValueError as exc:
                self._send(400, {"message": str(exc)})
        elif path.startswith("/jobs/"):
            job = get_job(path.split("/", 2)[2])
            self._send(200, job) if job else self._send(404, {"message": "Job not found"})
        else:
            self._send(404, {"message": f"Route GET {path} not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = self._path()
        body = self._body()
        try:
            if path == "/jobs":
                kind = body.get("kind")
                if kind == "wants":
                    self._send(202, start_wants(body))
                elif kind == "wizard":
                    self._send(202, start_wizard(body))
                else:
                    self._send(202, start_search(body))
            elif path == "/wants":
                self._send(202, start_wants(body))
            elif path == "/wizard":
                self._send(202, start_wizard(body))
            elif path.startswith("/jobs/") and path.endswith("/cancel"):
                job_id = path.split("/")[2]
                if cancel_job(job_id):
                    self._send(200, {"cancelled": True})
                else:
                    self._send(409, {"message": "Job is not running"})
            elif path == "/chrome-profile":
                self._send(200, chrome_profile_action(body))
            else:
                self._send(404, {"message": f"Route POST {path} not found"})
        except ValueError as exc:
            self._send(400, {"message": str(exc)})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9099)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    _log.info("mtg market scraper service on http://%s:%d (repo %s)", args.host, args.port, REPO)
    if CDP_DEFAULT:
        _log.info("default Chrome CDP URL: %s", CDP_DEFAULT)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
