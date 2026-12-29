"""Pytest fixtures. Realistic nested record dumps + synthetic data."""

from __future__ import annotations

import http.server
import threading
from functools import partial
from pathlib import Path

import pytest

from rakedb.config import RakeDBConfig, load_config
from rakedb.engine import DuckDBEngine

FIXTURES = Path(__file__).parent / "fixtures"
SAMPLE = FIXTURES / "sample_records.jsonl"
DAY1 = FIXTURES / "day1" / "records.jsonl"
DAY2 = FIXTURES / "day2" / "records.jsonl"


@pytest.fixture(autouse=True)
def _isolate_settings_file(tmp_path: Path, monkeypatch) -> None:
    """Never read or write the developer's real ~/.rakedb/settings.json.

    The Settings page persists overrides there; a leftover file must not change
    unrelated test expectations (or be modified by a test run).
    """
    monkeypatch.setenv("RAKEDB_SETTINGS_FILE", str(tmp_path / "settings.json"))


@pytest.fixture
def sample_path() -> Path:
    return SAMPLE


@pytest.fixture
def day1_path() -> Path:
    return DAY1


@pytest.fixture
def day2_path() -> Path:
    return DAY2


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # silence test server
        pass


@pytest.fixture
def http_root(tmp_path: Path):
    """A real local HTTP server serving a temp directory with JSON dumps."""
    root = tmp_path / "www"
    dumps = root / "dumps"
    dumps.mkdir(parents=True)
    (dumps / "a.jsonl").write_text('{"e164":"1","n":1}\n', encoding="utf-8")
    (dumps / "b.jsonl").write_text('{"e164":"2","n":2}\n', encoding="utf-8")
    (dumps / "notes.txt").write_text("not json", encoding="utf-8")
    handler = partial(_QuietHandler, directory=str(root))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", root
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def config(tmp_path: Path) -> RakeDBConfig:
    cfg = load_config()
    cfg.home = str(tmp_path / "home")
    cfg.catalog_path = str(tmp_path / "catalog.db")
    cfg.audit.directory = str(tmp_path / "audit")
    cfg.cache.directory = str(tmp_path / "cache")
    cfg.engine.temp_directory = str(tmp_path / "tmp")
    cfg.converter.output_directory = str(tmp_path / "parquet")
    cfg.home_dir.mkdir(parents=True, exist_ok=True)
    return cfg


@pytest.fixture
def engine(config: RakeDBConfig) -> DuckDBEngine:
    with DuckDBEngine(config.engine, config.json, temp_directory=config.engine.temp_directory) as eng:
        yield eng
