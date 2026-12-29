"""Configuration behavior that is easy to regress during packaging/rename work."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rakedb.config import RakeDBConfig, load_config
from rakedb.exceptions import ConfigError
from rakedb.web.app import create_app


def test_env_override_applies(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("RAKEDB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("RAKEDB_WEB__PAGE_SIZE", "17")
    cfg = load_config()
    assert cfg.web.page_size == 17


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_load_config_restricts_home_directory_permissions(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("RAKEDB_HOME", str(home))
    load_config()
    assert home.stat().st_mode & 0o777 == 0o700


def test_invalid_env_integer_raises_config_error(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("RAKEDB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("RAKEDB_WEB__PAGE_SIZE", "not-a-number")
    with pytest.raises(ConfigError, match="RAKEDB_WEB__PAGE_SIZE"):
        load_config()


def test_web_engine_registers_engine_macros(tmp_path: Path) -> None:
    cfg = RakeDBConfig()
    cfg.home = str(tmp_path / "home")
    cfg.web.allow_localhost_no_auth = True
    app = create_app(cfg)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        names = {f["name"] for f in client.get("/functions.json").json()}
    assert "list_transform" in names
    assert "rakedb_subscriptions" in names
