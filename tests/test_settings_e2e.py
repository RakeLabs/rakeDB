"""End-to-end validation of every editable setting.

For all 40 settings this file checks the real Settings page path:

* save over HTTP -> applied to the running config -> persisted to the
  settings file -> rendered back on the page -> reset restores the baseline;
* environment variables win over the settings file;
* invalid values are rejected without side effects.

It then exercises the runtime effect of the settings that can be observed in
this environment: DuckDB limits, pagination, query timeout, JSON handling,
PII masking, audit logging/rotation, HTTP source options, cache directory,
unchanged-file skipping and converter output. SFTP/TLS options need live
endpoints; their values are covered by the round-trip tests and the existing
protocol-level tests (see the final summary in the PR/issue notes).
"""

from __future__ import annotations

import copy
import http.server
import json
import re
import threading
import time
from pathlib import Path

import duckdb
import pytest
from fastapi.testclient import TestClient

from rakedb.config import RakeDBConfig, load_config
from rakedb.settings import (
    SPECS,
    baseline_of,
    env_var_name,
    format_input,
    get_value,
    parse_size,
    set_baseline,
    settings_file_path,
)
from rakedb.web.app import create_app

FIXTURES = Path(__file__).parent / "fixtures"
SAMPLE = FIXTURES / "sample_records.jsonl"

# One representative non-default value per editable setting.
SAMPLE_VALUES = {
    "engine.temp_directory": "spill",
    "cache.directory": "cache-new",
    "cache.staging_directory": "staging-new",
    "converter.output_directory": "parquet-new",
    "engine.memory_limit": "2GB",
    "engine.threads": "2",
    "engine.max_temp_size": "1GB",
    "engine.max_rows_returned": "500",
    "engine.json_sample_size": "1000",
    "web.page_size": "50",
    "web.max_page_size": "500",
    "web.query_timeout_seconds": "60",
    "json.mode": "strict",
    "json.union_by_name": "0",
    "json.null_padding": "0",
    "json.case_insensitive_keys": "0",
    "json.max_rejects_kept": "5",
    "cache.max_size_bytes": "1GB",
    "cache.max_age_days": "7",
    "cache.min_free_bytes": "100MB",
    "cache.skip_unchanged": "0",
    "sftp.timeout_seconds": "10",
    "sftp.max_retries": "2",
    "sftp.retry_backoff_seconds": "0.5",
    "sftp.max_parallel_downloads": "2",
    "sftp.strict_host_key_checking": "0",
    "http.timeout_seconds": "10",
    "http.max_retries": "1",
    "http.retry_backoff_seconds": "0.5",
    "http.verify_tls": "0",
    "http.max_listing_files": "100",
    "pii.enabled": "1",
    "pii.extra_fields": "customer_email, loyalty_id",
    "audit.enabled": "0",
    "audit.log_sql": "0",
    "audit.mask_pii_in_logs": "1",
    "audit.max_bytes": "1MB",
    "audit.backup_count": "1",
    "converter.compression": "snappy",
    "converter.partition_by_date": "0",
}


def _raw(spec, tmp_path: Path) -> str:
    value = SAMPLE_VALUES[spec.path]
    if spec.kind == "path":
        return str(tmp_path / value)
    return value


def _expected(spec, raw: str):
    if spec.kind == "bool":
        return raw == "1"
    if spec.kind == "int":
        return int(raw)
    if spec.kind == "float":
        return float(raw)
    if spec.kind == "size":
        return parse_size(raw)
    if spec.kind == "list":
        return [part.strip() for part in raw.split(",") if part.strip()]
    return raw


def _invalid(spec) -> str | None:
    if spec.kind in {"int", "float"}:
        return "not-a-number"
    if spec.kind == "size":
        return "12XB"
    if spec.kind == "select":
        return "no-such-choice"
    if spec.kind == "bool":
        return "maybe"
    if spec.kind == "path":
        return "relative/path"
    if spec.path in {"engine.memory_limit", "engine.max_temp_size"}:
        return "definitely-not-a-size"
    return None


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
    set_baseline(cfg, copy.deepcopy(cfg))
    return cfg


@pytest.fixture
def client(cfg: RakeDBConfig) -> TestClient:
    return TestClient(create_app(cfg), client=("127.0.0.1", 50000))


def _save(client: TestClient, **values: str):
    return client.post("/settings", data=values, follow_redirects=False)


def _query(client: TestClient, sql: str, source: Path | str = SAMPLE):
    r = client.post("/query", data={"sql": sql, "source": str(source)})
    assert r.status_code == 200
    return r


def _th_names(html: str) -> list[str]:
    return re.findall(r'class="th-name"[^>]*>([^<]+)</span>', html)


# ---------------------------------------------------------------------------
# Every setting: round trip through the Settings page
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("spec", SPECS, ids=[s.path for s in SPECS])
def test_setting_roundtrip(spec, client: TestClient, cfg: RakeDBConfig, tmp_path: Path) -> None:
    raw = _raw(spec, tmp_path)
    expected = _expected(spec, raw)

    r = _save(client, **{spec.path: raw})
    assert r.status_code == 303, r.text[:500]
    assert r.headers["location"].endswith("saved=1")

    # Applied to the running configuration.
    assert get_value(cfg, spec.path) == expected
    # Persisted (only the modified value).
    payload = json.loads(settings_file_path(cfg).read_text(encoding="utf-8"))
    assert payload["settings"] == {spec.path: expected}
    assert payload["updated_by"] == "localhost"

    # Rendered back with a Modified badge.
    page = client.get("/settings").text
    assert format_input(spec, expected) in page
    assert "is-modified" in page

    # Reset restores the YAML/environment baseline and deletes the file.
    r = client.post("/settings/reset", follow_redirects=False)
    assert r.status_code == 303
    assert not settings_file_path(cfg).exists()
    assert get_value(cfg, spec.path) == get_value(baseline_of(cfg), spec.path)


# ---------------------------------------------------------------------------
# Every setting: environment variables win
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("spec", SPECS, ids=[s.path for s in SPECS])
def test_environment_wins_over_settings_file(spec, client: TestClient, cfg: RakeDBConfig,
                                             tmp_path: Path, monkeypatch) -> None:
    env = env_var_name(spec)
    monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv(env, "999")
    before = get_value(cfg, spec.path)

    r = _save(client, **{spec.path: _raw(spec, tmp_path)})
    assert r.status_code == 303
    assert get_value(cfg, spec.path) == before
    assert not settings_file_path(cfg).exists()

    page = client.get("/settings").text
    assert env in page
    assert "is-env" in page


# ---------------------------------------------------------------------------
# Every setting: invalid values are rejected before anything changes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "spec", [s for s in SPECS if _invalid(s)], ids=[s.path for s in SPECS if _invalid(s)]
)
def test_invalid_value_rejected(spec, client: TestClient, cfg: RakeDBConfig) -> None:
    before = get_value(cfg, spec.path)
    r = client.post("/settings", data={spec.path: _invalid(spec)})
    assert r.status_code == 400, r.text[:500]
    assert "Settings not saved" in r.text
    assert get_value(cfg, spec.path) == before
    assert not settings_file_path(cfg).exists()


# ---------------------------------------------------------------------------
# Runtime effects through the web app
# ---------------------------------------------------------------------------

def test_engine_limits_reach_duckdb(client: TestClient, cfg: RakeDBConfig, tmp_path: Path) -> None:
    spill = tmp_path / "spill-live"
    assert _save(client, **{"engine.threads": "3", "engine.memory_limit": "700MB",
                            "engine.max_temp_size": "300MB",
                            "engine.temp_directory": str(spill)}).status_code == 303
    settings = {s["name"]: s["value"] for s in client.get("/session.json").json()["settings"]}
    assert settings["threads"] == "3"
    assert settings["memory_limit"] == "667.5 MiB"  # 700 MB decimal -> MiB display
    assert settings["max_temp_directory_size"] == "286.1 MiB"
    assert settings["temp_directory"].replace("/", "\\").lower() == str(spill).lower()


def test_max_rows_returned_bounds_results(client: TestClient, cfg: RakeDBConfig) -> None:
    from rakedb.engine import DuckDBEngine

    assert _save(client, **{"engine.max_rows_returned": "5"}).status_code == 303
    # The engine cap truncates in-memory results (CLI/library path)...
    with DuckDBEngine(cfg.engine, cfg.json, temp_directory=str(cfg.temp_dir)) as eng:
        result = eng.query("SELECT * FROM range(50)")
    assert result.truncated and len(result.rows) == 5
    # ...and bounds one web page, so the UI cannot exceed it either.
    r = _query(client, "SELECT * FROM range(50)")
    assert "\u00b7 5 per page" in r.text
    assert len(re.findall(r'<td class="rownum">', r.text)) == 5


def test_page_size_and_max_page_size(client: TestClient, cfg: RakeDBConfig) -> None:
    assert _save(client, **{"web.page_size": "7", "web.max_page_size": "9"}).status_code == 303
    # Omitting page_size uses the configured default...
    r = client.post("/query", data={"sql": "SELECT * FROM range(100)", "source": str(SAMPLE)})
    assert "\u00b7 7 per page" in r.text
    # ...and a larger request is clamped to the configured maximum.
    r = client.post("/query", data={"sql": "SELECT * FROM range(100)", "source": str(SAMPLE),
                                    "page_size": "1000"})
    assert "\u00b7 9 per page" in r.text


def test_query_timeout_enforced(client: TestClient, cfg: RakeDBConfig) -> None:
    assert _save(client, **{"web.query_timeout_seconds": "1"}).status_code == 303
    r = _query(client, "SELECT sum(a.i * b.j) FROM range(200000) a(i), range(200000) b(j)")
    assert "time limit" in r.text.lower() and "interrupted" in r.text.lower()


def test_json_mode_strict_vs_permissive(client: TestClient, cfg: RakeDBConfig, tmp_path: Path) -> None:
    bad = tmp_path / "malformed.jsonl"
    bad.write_text('{"a": 1}\nthis is not json\n', encoding="utf-8")
    r = _query(client, "SELECT * FROM src", bad)
    assert "result-error" not in r.text
    assert "1 row" in r.text
    assert _save(client, **{"json.mode": "strict"}).status_code == 303
    r = _query(client, "SELECT * FROM src", bad)
    assert "result-error" in r.text


def test_json_case_insensitive_keys(client: TestClient, cfg: RakeDBConfig, tmp_path: Path) -> None:
    mixed = tmp_path / "case.jsonl"
    mixed.write_text('{"A": 1}\n{"a": 2}\n', encoding="utf-8")
    assert _th_names(_query(client, "SELECT * FROM src", mixed).text) == ["A"]
    assert _save(client, **{"json.case_insensitive_keys": "0"}).status_code == 303
    names = _th_names(_query(client, "SELECT * FROM src", mixed).text)
    assert len(names) == 2 and names[0] == "A"


def test_json_sample_size_changes_inferred_schema(client: TestClient, cfg: RakeDBConfig,
                                                  tmp_path: Path) -> None:
    data = tmp_path / "evolving.jsonl"
    data.write_text("\n".join(['{"a": 1}'] + [f'{{"b": {i}, "c": {i}}}' for i in range(20)]),
                    encoding="utf-8")
    assert _save(client, **{"engine.json_sample_size": "1"}).status_code == 303
    columns = [c["name"] for c in client.get("/schema.json", params={"source": str(data)}).json()["columns"]]
    assert columns == ["a"]
    assert _save(client, **{"engine.json_sample_size": "20480"}).status_code == 303
    columns = [c["name"] for c in client.get("/schema.json", params={"source": str(data)}).json()["columns"]]
    assert columns == ["a", "b", "c"]


def test_pii_masking_and_extra_fields(client: TestClient, cfg: RakeDBConfig, tmp_path: Path) -> None:
    people = tmp_path / "people.jsonl"
    people.write_text('{"phone": "251711234567", "customer_email": "secret@example.com"}\n',
                      encoding="utf-8")
    sql = "SELECT phone, customer_email FROM src"
    raw = _query(client, sql, people).text
    assert "251711234567" in raw and "secret@example.com" in raw
    assert _save(client, **{"pii.enabled": "1", "pii.extra_fields": "customer_email"}).status_code == 303
    masked = _query(client, sql, people).text
    assert "251711234567" not in masked
    assert "*********567" in masked  # msisdn keeps the last 3 digits
    assert "secret@example.com" not in masked
    assert "*" * len("secret@example.com") in masked


def _audit_records(cfg: RakeDBConfig) -> list[dict]:
    path = cfg.audit_dir / "audit.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_audit_settings_control_logging(client: TestClient, cfg: RakeDBConfig) -> None:
    _query(client, "SELECT 1 AS n")
    assert _audit_records(cfg)[-1]["event"] == "query"

    # audit.enabled=false stops new records.
    assert _save(client, **{"audit.enabled": "0"}).status_code == 303
    audit_file = cfg.audit_dir / "audit.jsonl"
    size = audit_file.stat().st_size
    _query(client, "SELECT 2 AS n")
    assert audit_file.stat().st_size == size

    # audit.log_sql=false records the event without SQL text.
    assert _save(client, **{"audit.enabled": "1", "audit.log_sql": "0"}).status_code == 303
    _query(client, "SELECT 3 AS n")
    assert _audit_records(cfg)[-1]["sql"] is None

    # audit.mask_pii_in_logs=true masks phone numbers in logged SQL.
    assert _save(client, **{"audit.log_sql": "1", "audit.mask_pii_in_logs": "1"}).status_code == 303
    _query(client, "SELECT '251711234567' AS phone")
    sql = _audit_records(cfg)[-1]["sql"]
    assert "251711234567" not in sql and "567" in sql


def test_audit_rotation_settings(client: TestClient, cfg: RakeDBConfig) -> None:
    assert _save(client, **{"audit.max_bytes": "1KB", "audit.backup_count": "1"}).status_code == 303
    for _ in range(6):
        _query(client, "SELECT repeat('x', 4000) AS big")
    assert (cfg.audit_dir / "audit.jsonl.1").is_file()


class _SlowHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        time.sleep(3)
        body = b'{"slow": 1}\n'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_http_timeout_setting(client: TestClient, cfg: RakeDBConfig) -> None:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SlowHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/slow.jsonl"
        assert _save(client, **{"http.timeout_seconds": "1", "http.max_retries": "0"}).status_code == 303
        started = time.time()
        r = client.post("/http/pull", data={"url": url, "recursive": "true"})
        elapsed = time.time() - started
        assert r.status_code == 200
        assert elapsed < 12, elapsed
        assert "timed out" in r.text.lower() or "timeout" in r.text.lower()
    finally:
        server.shutdown()
        server.server_close()


def test_http_listing_limit(client: TestClient, cfg: RakeDBConfig, http_root) -> None:
    url, _root = http_root
    r = client.post("/http/browse", data={"url": url + "/dumps/", "recursive": "true"})
    assert "a.jsonl" in r.text and "b.jsonl" in r.text
    assert _save(client, **{"http.max_listing_files": "1"}).status_code == 303
    r = client.post("/http/browse", data={"url": url + "/dumps/", "recursive": "true"})
    assert r.status_code == 200
    assert "a.jsonl" in r.text
    assert "b.jsonl" not in r.text


def test_cache_directory_and_skip_unchanged(client: TestClient, cfg: RakeDBConfig,
                                            http_root, tmp_path: Path) -> None:
    url, _root = http_root
    cache = tmp_path / "cache-live"
    assert _save(client, **{"cache.directory": str(cache)}).status_code == 303
    target = url + "/dumps/a.jsonl"
    r = client.post("/http/pull", data={"url": target, "recursive": "true"})
    assert r.status_code == 200
    assert list(cache.rglob("a.jsonl")), "file was not cached in the configured directory"

    r = client.post("/http/pull", data={"url": target, "recursive": "true"})
    assert re.search(r"Skipped unchanged</span><span>1", r.text)

    assert _save(client, **{"cache.skip_unchanged": "0"}).status_code == 303
    r = client.post("/http/pull", data={"url": target, "recursive": "true"})
    assert re.search(r"Downloaded</span><span>1", r.text)


def test_converter_settings_apply(client: TestClient, cfg: RakeDBConfig, tmp_path: Path) -> None:
    from rakedb.converter import convert_path

    source = tmp_path / "in" / "records-2024-01-02.jsonl"
    source.parent.mkdir()
    source.write_text((FIXTURES / "sample_records.jsonl").read_text(encoding="utf-8"),
                      encoding="utf-8")

    assert _save(client, **{"converter.compression": "snappy",
                            "converter.partition_by_date": "0"}).status_code == 303
    convert_path(source, cfg.parquet_dir, converter_config=cfg.converter, json_config=cfg.json)
    files = sorted(cfg.parquet_dir.rglob("*.parquet"))
    assert files and not any("dt=" in str(p) for p in files)
    with duckdb.connect() as con:
        codecs = {row[0].upper() for row in con.execute(
            f"SELECT DISTINCT compression FROM parquet_metadata('{files[0].as_posix()}')").fetchall()}
    assert "SNAPPY" in codecs, codecs

    out2 = tmp_path / "out-partitioned"
    assert _save(client, **{"converter.output_directory": str(out2),
                            "converter.partition_by_date": "1"}).status_code == 303
    convert_path(source, cfg.parquet_dir, converter_config=cfg.converter, json_config=cfg.json)
    assert list(out2.rglob("dt=2024-01-02/*.parquet"))
