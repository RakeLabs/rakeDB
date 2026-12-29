"""Storage maintenance: measuring and clearing cache/staging/temp areas."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from rakedb.config import RakeDBConfig, load_config
from rakedb.exceptions import RakeDBError
from rakedb.maintenance import (
    AREA_KEYS,
    clear_areas,
    format_bytes,
    normalize_keys,
    storage_areas,
)


@pytest.fixture
def cfg(tmp_path: Path) -> RakeDBConfig:
    config = load_config()
    config.home = str(tmp_path / "home")
    config.home_dir.mkdir(parents=True, exist_ok=True)
    return config


@pytest.fixture(autouse=True)
def _sandbox_system_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Never measure or clear the real OS temp directory from a test."""
    sandbox = tmp_path / "system-temp"
    sandbox.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(sandbox))
    return sandbox


def _seed(root: Path) -> None:
    (root / "nested").mkdir(parents=True, exist_ok=True)
    (root / "nested" / "one.jsonl").write_bytes(b"x" * 100)
    (root / "two.bin").write_bytes(b"y" * 50)


def test_storage_areas_measure_all_areas(cfg: RakeDBConfig) -> None:
    _seed(cfg.cache_dir)
    _seed(cfg.staging_dir)
    _seed(cfg.temp_dir)
    areas = {a.key: a for a in storage_areas(cfg)}
    assert set(areas) == set(AREA_KEYS)
    for area in areas.values():
        assert area.bytes == 150 and area.files == 2
        assert area.exists


def test_clear_only_selected_area(cfg: RakeDBConfig) -> None:
    _seed(cfg.cache_dir)
    _seed(cfg.staging_dir)
    outcomes = clear_areas(cfg, ["cache"])
    assert [o.key for o in outcomes] == ["cache"]
    assert outcomes[0].freed_bytes == 150
    assert not any(cfg.cache_dir.iterdir())
    assert cfg.cache_dir.is_dir()  # the root itself is kept
    assert (cfg.staging_dir / "two.bin").exists()


def test_clear_all_also_removes_legacy_system_temp(cfg: RakeDBConfig, _sandbox_system_temp: Path) -> None:
    legacy = _sandbox_system_temp / "json_map_cache"
    legacy.mkdir()
    (legacy / "old.jsonl").write_bytes(b"z" * 10)
    _seed(cfg.temp_dir)
    clear_areas(cfg, ["all"])
    assert not any(legacy.iterdir())
    assert not any(cfg.temp_dir.iterdir())


def test_nested_paths_measured_once(cfg: RakeDBConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(cfg.temp_dir))
    temp = next(a for a in storage_areas(cfg) if a.key == "temp")
    assert temp.paths == (cfg.temp_dir.resolve(),)


def test_unknown_area_rejected() -> None:
    with pytest.raises(RakeDBError, match="Unknown storage area"):
        normalize_keys(["bogus"])


def test_normalize_defaults_to_everything() -> None:
    assert normalize_keys([]) == set(AREA_KEYS)
    assert normalize_keys(["all"]) == set(AREA_KEYS)
    assert normalize_keys(["temp", "cache"]) == {"temp", "cache"}


def test_clear_refuses_directory_holding_catalog(cfg: RakeDBConfig) -> None:
    cfg.cache.directory = str(cfg.home_dir)
    with pytest.raises(RakeDBError, match="contains rakeDB data"):
        clear_areas(cfg, ["cache"])


def test_format_bytes() -> None:
    assert format_bytes(0) == "0 B"
    assert format_bytes(1023) == "1023 B"
    assert format_bytes(1536) == "1.5 KB"
    assert format_bytes(5 * 1024 ** 3) == "5.0 GB"
