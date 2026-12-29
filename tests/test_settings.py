"""Settings page/API: rendering, validation, persistence and precedence."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rakedb.config import RakeDBConfig, load_config
from rakedb.settings import SETTINGS_FILE_ENV, SPECS_BY_PATH, baseline_of, set_baseline, settings_file_path
from rakedb.web.app import create_app

FIXTURES = Path(__file__).parent / "fixtures"
SAMPLE = FIXTURES / "sample_records.jsonl"


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch) -> RakeDBConfig:
    monkeypatch.setenv("RAKEDB_SETTINGS_FILE", str(tmp_path / "settings.json"))
    cfg = load_config()
    cfg.home = str(tmp_path / "home")
    cfg.audit.directory = str(tmp_path / "audit")
    cfg.cache.directory = str(tmp_path / "cache")
    cfg.engine.temp_directory = str(tmp_path / "tmp")
    cfg.converter.output_directory = str(tmp_path / "parquet")
    cfg.web.auth_enabled = False
    cfg.web.allow_localhost_no_auth = True
    cfg.home_dir.mkdir(parents=True, exist_ok=True)
    # The fixture edits the config after load; treat that as the baseline.
    set_baseline(cfg, copy.deepcopy(cfg))
    return cfg


@pytest.fixture
def client(cfg: RakeDBConfig) -> TestClient:
    app = create_app(cfg)
    return TestClient(app, client=("127.0.0.1", 50000))


def _settings_file(cfg: RakeDBConfig) -> Path:
    return settings_file_path(cfg)


def test_settings_page_renders_editable_sections(client: TestClient, cfg: RakeDBConfig) -> None:
    r = client.get("/settings")
    assert r.status_code == 200
    html = r.text
    for label in ("Temporary / spill directory", "Download cache directory",
                  "Maximum temp size", "Default page size", "Mask PII in outputs",
                  "Save settings", "Reset to defaults"):
        assert label in html, label
    assert str(_settings_file(cfg)) in html
    # The temp path area is pre-filled with the current effective value.
    assert str(cfg.engine.temp_directory) in html


def test_settings_nav_link(client: TestClient) -> None:
    html = client.get("/").text
    assert 'href="/settings"' in html
    assert '<div class="nav-group">System</div>' in html


def test_settings_json_state(client: TestClient, cfg: RakeDBConfig) -> None:
    data = client.get("/settings.json").json()
    assert set(data) == {"summary", "values", "defaults"}
    assert data["values"]["engine.temp_directory"] == cfg.engine.temp_directory
    assert data["summary"]["file"] == str(_settings_file(cfg))
    assert data["summary"]["modified"] == []


def test_settings_save_persists_and_applies(client: TestClient, cfg: RakeDBConfig, tmp_path: Path) -> None:
    new_tmp = tmp_path / "spill"
    r = client.post("/settings", data={"engine.temp_directory": str(new_tmp),
                                       "web.page_size": "42"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].startswith("/settings?saved=2")
    assert cfg.temp_dir == new_tmp
    assert cfg.web.page_size == 42
    payload = json.loads(_settings_file(cfg).read_text(encoding="utf-8"))
    assert payload["settings"]["engine.temp_directory"] == str(new_tmp)
    assert payload["settings"]["web.page_size"] == 42
    page = client.get(r.headers["location"]).text
    assert "Saved 2 setting changes" in page


def test_settings_save_without_changes_keeps_existing_override(client: TestClient, cfg: RakeDBConfig) -> None:
    client.post("/settings", data={"web.page_size": "42"}, follow_redirects=False)
    assert _settings_file(cfg).is_file()
    # Saving the same value again changes nothing but keeps the override.
    r = client.post("/settings", data={"web.page_size": "42"}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("saved=0")
    assert cfg.web.page_size == 42
    assert json.loads(_settings_file(cfg).read_text(encoding="utf-8"))["settings"]["web.page_size"] == 42


def test_settings_save_of_baseline_value_writes_no_file(client: TestClient, cfg: RakeDBConfig,
                                                        tmp_path: Path) -> None:
    r = client.post("/settings", data={"web.page_size": str(cfg.web.page_size)},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("saved=0")
    assert not _settings_file(cfg).exists()


def test_settings_reject_invalid_value_leaves_file_untouched(client: TestClient, cfg: RakeDBConfig) -> None:
    client.post("/settings", data={"web.page_size": "25"}, follow_redirects=False)
    before = _settings_file(cfg).read_text(encoding="utf-8")
    r = client.post("/settings", data={"engine.memory_limit": "not-a-size", "web.page_size": "26"})
    assert r.status_code == 400
    assert "Settings not saved" in r.text
    assert "DuckDB memory limit" in r.text
    # Submitted values are preserved for correction; nothing was applied or written.
    assert 'value="not-a-size"' in r.text
    assert cfg.engine.memory_limit == "4GB"
    assert cfg.web.page_size == 25
    assert _settings_file(cfg).read_text(encoding="utf-8") == before


@pytest.mark.parametrize("bad_path", ["overlap", "home"])
def test_settings_reject_unsafe_paths(client: TestClient, cfg: RakeDBConfig, tmp_path: Path,
                                     bad_path: str) -> None:
    value = str(cfg.cache_dir) if bad_path == "overlap" else str(cfg.home_dir)
    r = client.post("/settings", data={"engine.temp_directory": value})
    assert r.status_code == 400
    assert "Settings not saved" in r.text
    assert "must be separate" in r.text or "refusing" in r.text or "contains rakeDB data" in r.text
    assert cfg.engine.temp_directory != value
    assert not _settings_file(cfg).exists()


def test_settings_reject_non_writable_path(client: TestClient, cfg: RakeDBConfig, tmp_path: Path) -> None:
    # A file where a directory is expected cannot be created as a directory.
    blocker = tmp_path / "blocker.txt"
    blocker.write_text("x", encoding="utf-8")
    r = client.post("/settings", data={"engine.temp_directory": str(blocker / "sub")})
    assert r.status_code == 400
    assert "cannot create" in r.text
    assert cfg.engine.temp_directory != str(blocker / "sub")


def test_settings_env_managed_fields_are_read_only(client: TestClient, cfg: RakeDBConfig,
                                                   monkeypatch) -> None:
    monkeypatch.setenv("RAKEDB_WEB__PAGE_SIZE", "17")
    cfg.web.page_size = 17
    html = client.get("/settings").text
    assert "RAKEDB_WEB__PAGE_SIZE" in html
    assert "environment" in html
    assert 'name="web.page_size"' in html and "disabled" in html
    r = client.post("/settings", data={"web.page_size": "99"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("saved=0")
    assert cfg.web.page_size == 17


def test_settings_reset_restores_baseline(client: TestClient, cfg: RakeDBConfig, tmp_path: Path) -> None:
    baseline_tmp = cfg.engine.temp_directory
    client.post("/settings", data={"engine.temp_directory": str(tmp_path / "other"),
                                   "pii.enabled": "1"}, follow_redirects=False)
    assert cfg.pii.enabled is True
    r = client.post("/settings/reset", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/settings?reset=1"
    assert not _settings_file(cfg).exists()
    assert cfg.engine.temp_directory == baseline_tmp
    assert cfg.pii.enabled is False


def test_settings_size_and_engine_limits_applied(client: TestClient, cfg: RakeDBConfig) -> None:
    r = client.post("/settings", data={"cache.max_size_bytes": "1GB",
                                       "engine.max_temp_size": "50GB",
                                       "engine.threads": "2"}, follow_redirects=False)
    assert r.status_code == 303
    assert cfg.cache.max_size_bytes == 1024**3
    assert cfg.engine.max_temp_size == "50GB"
    assert cfg.engine.threads == 2


def test_settings_temp_dir_is_used_by_new_queries(client: TestClient, cfg: RakeDBConfig, tmp_path: Path) -> None:
    new_tmp = tmp_path / "query-spill"
    client.post("/settings", data={"engine.temp_directory": str(new_tmp)}, follow_redirects=False)
    r = client.post("/query", data={"sql": "SELECT 1 AS n", "source": str(SAMPLE)})
    assert r.status_code == 200
    assert "1 row" in r.text
    assert new_tmp.is_dir()  # engine() materialises the configured spill directory


def test_settings_rejects_cross_field_error(client: TestClient, cfg: RakeDBConfig) -> None:
    r = client.post("/settings", data={"web.page_size": "500", "web.max_page_size": "10"})
    assert r.status_code == 400
    assert "Default page size cannot be greater than the maximum page size" in r.text


def test_settings_requires_auth(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("RAKEDB_SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setenv("RAKEDB_WEB_PASSWORD", "secret")
    cfg = load_config()
    cfg.home = str(tmp_path / "home")
    cfg.audit.directory = str(tmp_path / "audit")
    cfg.web.auth_enabled = True
    cfg.web.allow_localhost_no_auth = False
    cfg.home_dir.mkdir(parents=True, exist_ok=True)
    with TestClient(create_app(cfg), client=("127.0.0.1", 50000)) as anonymous:
        assert anonymous.get("/settings").status_code == 401
        assert anonymous.get("/settings.json").status_code == 401
        assert anonymous.post("/settings", data={"web.page_size": "9"}).status_code == 401
        assert anonymous.get("/api/docs").status_code == 401
        assert anonymous.get("/api/openapi.json").status_code == 401
        ok = anonymous.get("/settings", auth=("admin", "secret"))
        assert ok.status_code == 200


def test_settings_survive_restart(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("RAKEDB_SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.delenv("RAKEDB_ENGINE__TEMP_DIRECTORY", raising=False)
    first = load_config()
    first.home = str(tmp_path / "home")
    first.home_dir.mkdir(parents=True, exist_ok=True)
    with TestClient(create_app(first), client=("127.0.0.1", 50000)) as client:
        client.post("/settings", data={"engine.temp_directory": str(tmp_path / "kept")},
                    follow_redirects=False)
    assert os.environ.get(SETTINGS_FILE_ENV) == str(tmp_path / "settings.json")
    restarted = load_config()
    restarted.home = str(tmp_path / "home")
    assert restarted.temp_dir == tmp_path / "kept"
    assert baseline_of(restarted) is not None
    assert SPECS_BY_PATH["engine.temp_directory"].kind == "path"
