"""Web UI: editor, results pagination, schema, files, filters, export, history, auth."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from rakedb.config import load_config
from rakedb.web.app import create_app

FIXTURES = Path(__file__).parent / "fixtures"
SAMPLE = FIXTURES / "sample_records.jsonl"


class _FakeKeyring:
    """In-memory stand-in for the OS keyring (never touch the real one in tests)."""

    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.store.pop((service, username), None)


@pytest.fixture(autouse=True)
def _isolate_keyring(monkeypatch):
    """Even when the real keyring package is installed, tests never use it."""
    monkeypatch.setitem(sys.modules, "keyring", _FakeKeyring())


@pytest.fixture
def fake_keyring(monkeypatch) -> _FakeKeyring:
    fake = _FakeKeyring()
    monkeypatch.setitem(sys.modules, "keyring", fake)
    return fake


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    cfg = load_config()
    cfg.home = str(tmp_path / "home")
    cfg.audit.directory = str(tmp_path / "audit")
    cfg.web.auth_enabled = False
    cfg.web.allow_localhost_no_auth = True
    cfg.home_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(cfg)
    return TestClient(app, client=("127.0.0.1", 50000))


def test_health(client: TestClient) -> None:
    assert client.get("/health").json()["status"] == "ok"


def test_favicon_served(client: TestClient) -> None:
    ico = client.get("/favicon.ico")
    assert ico.status_code == 200
    assert "icon" in ico.headers["content-type"]
    for path in ("/favicon.svg", "/static/favicon.svg", "/static/favicon-dark.svg"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert "svg" in r.headers["content-type"]
    assert 'rel="icon"' in client.get("/").text


def test_logo_served_and_theme_swapped(client: TestClient) -> None:
    for name in ("rakedb-wordmark-on-light.png", "rakedb-wordmark-on-dark.png",
                 "rakedb-icon-on-light.png", "rakedb-icon-on-dark.png"):
        r = client.get(f"/static/img/{name}")
        assert r.status_code == 200, name
        assert r.headers["content-type"].startswith("image/png")
        assert r.content[:8] == b"\x89PNG\r\n\x1a\n"
    html = client.get("/").text
    assert "rakedb-wordmark-on-light.png" in html and "rakedb-wordmark-on-dark.png" in html
    assert "rakedb-icon-on-light.png" in html and "rakedb-icon-on-dark.png" in html
    assert "brand-link" in html


def test_each_page_renders_one_logo_set(client: TestClient) -> None:
    # The sidebar carries the only logo; the four theme/shape variants are
    # toggled with CSS so exactly one is visible in any state.
    pages = ("/", "/sources", "/explore", "/schema", "/json", "/settings", "/api/docs", "/docs")
    for path in pages:
        r = client.get(path)
        assert r.status_code == 200, path
        assert r.text.count("/static/img/rakedb-") == 4, path
        assert "docs-brand-link" not in r.text, path


def test_index_editor(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert "SQL" in r.text and "CodeMirror" in r.text
    assert "CSV" in r.text and "Parquet" in r.text


def test_editor_shell_clean(client: TestClient) -> None:
    r = client.get("/")
    html = r.text
    assert "query-tabs" in html and "action-bar" in html and "splitter" in html
    assert "Explain" in html and "History" in html
    # removed from navigation
    for removed in ("File browser", "Find subscriber", "One-click filters", "DATA_10GB", "MSISDN"):
        assert removed not in html


def test_query_results_typed_grid(client: TestClient) -> None:
    r = client.post("/query", data={"sql": "SELECT e164, len(subscriptions) AS n FROM src ORDER BY e164",
                                    "source": str(SAMPLE), "page": "1", "page_size": "2"})
    assert r.status_code == 200
    assert "Messages" in r.text and "Results" in r.text
    assert "th-type" in r.text          # column type badges
    assert "rownum" in r.text           # row numbers
    assert "251711234567" in r.text


def test_schema_field_insert_has_sql(client: TestClient) -> None:
    r = client.get("/schema-partial", params={"source": str(SAMPLE)})
    assert r.status_code == 200
    # non-element node carries a valid SQL expression, not just the leaf name
    assert 'data-sql="list_transform(subscriptions, lambda e1: e1.bdlRef)"' in r.text
    assert 'data-sql="e164"' in r.text


def test_explain_endpoint(client: TestClient) -> None:
    r = client.post("/explain", data={"sql": "SELECT e164 FROM src", "source": str(SAMPLE)})
    assert r.status_code == 200
    assert "Query plan" in r.text and "planText" in r.text
    assert "READ_JSON" in r.text.upper() or "e164" in r.text


def test_query_results_pagination(client: TestClient) -> None:
    r = client.post("/query", data={"sql": "SELECT e164 FROM src ORDER BY e164", "source": str(SAMPLE), "page": "1", "page_size": "2"})
    assert r.status_code == 200
    assert "251711234567" in r.text
    assert "page 1" in r.text and "3 rows" in r.text


def test_query_readonly_enforced(client: TestClient) -> None:
    r = client.post("/query", data={"sql": "CREATE TABLE t(i int)", "source": str(SAMPLE), "page": "1", "page_size": "10"})
    assert "Error" in r.text or "Read-only" in r.text


def test_schema_browser(client: TestClient) -> None:
    r = client.get("/schema.json", params={"source": str(SAMPLE)})
    assert r.status_code == 200
    names = {c["name"] for c in r.json()["columns"]}
    assert "e164" in names and "subscriptions" in names
    paths = r.json()["nested_fields"]
    assert paths


def test_export_csv(client: TestClient) -> None:
    r = client.post("/export", data={"sql": "SELECT e164 FROM src", "fmt": "csv", "source": str(SAMPLE)})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert b"e164" in r.content


def _pii_client(tmp_path, monkeypatch) -> TestClient:
    cfg = load_config()
    cfg.home = str(tmp_path / "home")
    cfg.home_dir.mkdir(parents=True, exist_ok=True)
    cfg.audit.directory = str(tmp_path / "audit")
    cfg.web.auth_enabled = False
    cfg.web.allow_localhost_no_auth = True
    cfg.pii.enabled = True
    return TestClient(create_app(cfg), client=("127.0.0.1", 50000))


def test_export_pii_masks_text_and_refuses_parquet(tmp_path, monkeypatch) -> None:
    c = _pii_client(tmp_path, monkeypatch)
    r = c.post("/export", data={"sql": "SELECT e164 FROM src ORDER BY e164", "fmt": "csv",
                                "source": str(SAMPLE)})
    assert r.status_code == 200
    assert b"251711234567" not in r.content
    assert b"567" in r.content

    parquet = c.post("/export", data={"sql": "SELECT e164 FROM src", "fmt": "parquet",
                                      "source": str(SAMPLE)})
    assert parquet.status_code == 400
    assert "Parquet" in parquet.json()["detail"]


def test_schema_sample_rows_masked_with_pii(tmp_path, monkeypatch) -> None:
    c = _pii_client(tmp_path, monkeypatch)
    r = c.get("/schema.json", params={"source": str(SAMPLE)})
    assert r.status_code == 200
    text = r.text
    assert "251711234567" not in text
    assert "*" in text


def test_export_temp_directory_removed(tmp_path, monkeypatch) -> None:
    created: list[Path] = []

    def fake_mkdtemp(*args, **kwargs):
        d = tmp_path / "export-tmp"
        d.mkdir()
        created.append(d)
        return str(d)

    monkeypatch.setattr("rakedb.web.app.tempfile.mkdtemp", fake_mkdtemp)
    cfg = load_config()
    cfg.home = str(tmp_path / "home")
    cfg.home_dir.mkdir(parents=True, exist_ok=True)
    cfg.audit.directory = str(tmp_path / "audit")
    cfg.web.auth_enabled = False
    cfg.web.allow_localhost_no_auth = True
    c = TestClient(create_app(cfg), client=("127.0.0.1", 50000))
    r = c.post("/export", data={"sql": "SELECT e164 FROM src", "fmt": "csv", "source": str(SAMPLE)})
    assert r.status_code == 200
    assert created and not created[0].exists()


def test_count_executed_once(client: TestClient, monkeypatch) -> None:
    from rakedb.engine import DuckDBEngine
    seen: list[str] = []
    original = DuckDBEngine.query

    def counting(self, sql, *args, **kwargs):
        seen.append(sql)
        return original(self, sql, *args, **kwargs)

    monkeypatch.setattr(DuckDBEngine, "query", counting)
    r = client.post("/query", data={"sql": "SELECT e164 FROM src", "source": str(SAMPLE),
                                    "page": "1", "page_size": "2"})
    assert r.status_code == 200
    assert sum("COUNT(*)" in s.upper() for s in seen) == 1


def test_empty_client_host_is_not_trusted(tmp_path, monkeypatch) -> None:
    cfg = load_config()
    cfg.home = str(tmp_path / "home")
    cfg.home_dir.mkdir(parents=True, exist_ok=True)
    cfg.audit.directory = str(tmp_path / "audit")
    cfg.web.auth_enabled = False
    cfg.web.allow_localhost_no_auth = True
    app = create_app(cfg)
    c = TestClient(app, client=("", 0))
    assert c.get("/").status_code == 401


def test_auth_enabled_ignores_localhost_bypass(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("RAKEDB_WEB_TOKEN", raising=False)
    monkeypatch.delenv("RAKEDB_WEB_PASSWORD", raising=False)
    cfg = load_config()
    cfg.home = str(tmp_path / "home")
    cfg.home_dir.mkdir(parents=True, exist_ok=True)
    cfg.audit.directory = str(tmp_path / "audit")
    cfg.web.auth_enabled = True
    cfg.web.allow_localhost_no_auth = True
    app = create_app(cfg)
    c = TestClient(app, client=("127.0.0.1", 50000))
    assert c.get("/").status_code == 401


def test_query_history(client: TestClient) -> None:
    client.post("/query", data={"sql": "SELECT 1 AS x", "source": str(SAMPLE), "page": "1", "page_size": "10"})
    r = client.get("/history.json")
    assert r.status_code == 200
    events = r.json()
    assert any(e.get("event") == "query" for e in events)


def test_cross_origin_post_rejected(client: TestClient) -> None:
    r = client.post("/query", data={"sql": "SELECT 1", "source": str(SAMPLE)},
                    headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_source_allowlists_enforced(tmp_path, monkeypatch) -> None:
    cfg = load_config()
    cfg.home = str(tmp_path / "home")
    cfg.home_dir.mkdir(parents=True, exist_ok=True)
    cfg.audit.directory = str(tmp_path / "audit")
    cfg.web.auth_enabled = False
    cfg.web.allow_localhost_no_auth = True
    cfg.web.allowed_source_roots = [str(FIXTURES)]
    cfg.web.allowed_remote_hosts = ["allowed.example"]
    c = TestClient(create_app(cfg), client=("127.0.0.1", 50000))
    assert c.get("/schema.json", params={"source": str(SAMPLE)}).status_code == 200
    outside = tmp_path / "outside.jsonl"
    outside.write_text('{"e164":"1"}\n', encoding="utf-8")
    assert c.get("/schema.json", params={"source": str(outside)}).status_code == 403
    assert c.get("/schema.json", params={"source": "sftp://evil.example/x"}).status_code == 403
    # Listing options must not bypass the allowlist.
    assert c.get("/schema.json", params={"source": f"{FIXTURES}?pattern=*.jsonl"}).status_code == 200
    assert c.get("/schema.json", params={"source": f"{outside}?pattern=*.jsonl"}).status_code == 403


def test_auth_required_when_enabled(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("RAKEDB_WEB_TOKEN", "tok")
    cfg = load_config(); cfg.home = str(tmp_path / "home"); cfg.home_dir.mkdir(parents=True, exist_ok=True)
    cfg.web.auth_enabled = True; cfg.web.allow_localhost_no_auth = False
    cfg.audit.directory = str(tmp_path / "audit")
    app = create_app(cfg)
    c = TestClient(app, client=("127.0.0.1", 50000))
    assert c.get("/").status_code == 401
    assert c.get("/", headers={"Authorization": "Bearer tok"}).status_code == 200



def test_sources_page(client: TestClient) -> None:
    r = client.get("/sources")
    assert r.status_code == 200
    assert "Saved connections" in r.text and "Add connection" in r.text
    assert "Cache &amp; temporary files" in r.text
    assert "/storage/clear" in r.text


def test_storage_json(client: TestClient) -> None:
    r = client.get("/storage.json")
    assert r.status_code == 200
    data = r.json()
    assert {a["key"] for a in data["areas"]} == {"cache", "staging", "temp"}
    assert data["total_bytes"] == sum(a["bytes"] for a in data["areas"])
    assert all(a["paths"] for a in data["areas"])


def test_storage_clear_removes_cache_only(client: TestClient, monkeypatch) -> None:
    import tempfile

    cfg = client.app.state.config
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(cfg.home_dir / "system-temp"))
    (cfg.cache_dir / "nested").mkdir(parents=True, exist_ok=True)
    (cfg.cache_dir / "nested" / "pulled.json").write_bytes(b"x" * 40)
    (cfg.staging_dir / "keep.parquet").parent.mkdir(parents=True, exist_ok=True)
    (cfg.staging_dir / "keep.parquet").write_bytes(b"p" * 7)
    r = client.post("/storage/clear", data={"kind": "cache"})
    assert r.status_code == 200
    assert "Removed" in r.text
    assert not any(cfg.cache_dir.iterdir())
    assert (cfg.staging_dir / "keep.parquet").exists()


def test_index_has_no_implicit_default_source(client: TestClient) -> None:
    """Selecting nothing shows nothing: no fixture path leaks into the editor."""
    html = client.get("/").text
    assert str(SAMPLE) not in html
    assert "sample_records.jsonl" not in html


def test_save_use_delete_source(client: TestClient, tmp_path) -> None:
    r = client.post("/sources/save", data={"kind": "local", "name": "my-dumps", "path": str(FIXTURES)})
    assert r.status_code == 200 and "my-dumps" in r.text
    from rakedb.catalog import Catalog
    cfg = client.app.state.config
    cat = Catalog(cfg.catalog_file)
    saved = cat.list_sources()
    cat.close()
    assert saved and saved[0].name == "my-dumps"
    # use with redirect
    r = client.post("/sources/use", data={"id": str(saved[0].id), "redirect": "1"}, follow_redirects=False)
    assert r.status_code == 303 and "source=" in r.headers["location"]
    # delete
    r = client.post("/sources/delete", data={"id": str(saved[0].id)})
    assert r.status_code == 200


def test_edit_saved_source_updates_in_place(client: TestClient, tmp_path) -> None:
    client.post("/sources/save", data={"kind": "local", "name": "before", "path": str(FIXTURES)})
    from rakedb.catalog import Catalog
    cat = Catalog(client.app.state.config.catalog_file)
    original = next(s for s in cat.list_sources() if s.name == "before")
    cat.close()
    # Edit page is prefilled with the saved values.
    page = client.get(f"/sources?edit={original.id}")
    assert str(FIXTURES) in page.text
    # Saving with the id updates the same row, including a renamed name.
    new_path = tmp_path / "new-place"
    new_path.mkdir()
    r = client.post("/sources/save", data={"id": str(original.id), "kind": "local",
                                           "name": "after", "path": str(new_path)})
    assert r.status_code == 200 and "after" in r.text
    cat = Catalog(client.app.state.config.catalog_file)
    saved = cat.list_sources()
    cat.close()
    assert len(saved) == 1
    assert saved[0].id == original.id and saved[0].name == "after"
    assert saved[0].config["path"] == str(new_path)


def test_edit_saved_source_name_conflict_rejected(client: TestClient) -> None:
    client.post("/sources/save", data={"kind": "local", "name": "one", "path": str(FIXTURES)})
    client.post("/sources/save", data={"kind": "local", "name": "two", "path": str(FIXTURES)})
    from rakedb.catalog import Catalog
    cat = Catalog(client.app.state.config.catalog_file)
    two = next(s for s in cat.list_sources() if s.name == "two")
    cat.close()
    r = client.post("/sources/save", data={"id": str(two.id), "kind": "local",
                                           "name": "one", "path": str(FIXTURES)})
    assert r.status_code == 200
    assert "already exists" in r.text
    cat = Catalog(client.app.state.config.catalog_file)
    names = {s.name for s in cat.list_sources()}
    cat.close()
    assert names == {"one", "two"}


def _save_sftp_with_password(client: TestClient, name: str = "sftp-pw", password: str = "s3cret"):
    r = client.post("/sources/save", data={
        "kind": "sftp", "name": name, "host": "sftp.example.com", "port": "22",
        "username": "alice", "remote_path": "/dumps", "password": password,
    })
    assert r.status_code == 200 and name in r.text
    from rakedb.catalog import Catalog
    cat = Catalog(client.app.state.config.catalog_file)
    try:
        return next(s for s in cat.list_sources() if s.name == name)
    finally:
        cat.close()


def test_save_sftp_password_goes_to_keyring_only(client: TestClient, fake_keyring) -> None:
    saved = _save_sftp_with_password(client)
    assert fake_keyring.store == {("rakedb", "sftp://alice@sftp.example.com:22"): "s3cret"}
    assert "password" not in saved.config
    assert "s3cret" not in str(saved.config)


def test_use_saved_sftp_source_is_lazy(client: TestClient, fake_keyring, monkeypatch) -> None:
    """Use must select the connection, never download the whole remote selection."""
    from urllib.parse import unquote
    saved = _save_sftp_with_password(client)
    assert fake_keyring.store  # password went to the (fake) keyring, not the catalog
    calls: list[str] = []

    def fake_resolve(uri, **kwargs):
        calls.append(uri)
        raise AssertionError("Use must not resolve or download the source")

    monkeypatch.setattr("rakedb.sources.resolve.resolve_source_uri", fake_resolve)
    r = client.post("/sources/use", data={"id": str(saved.id), "redirect": "1"}, follow_redirects=False)
    assert r.status_code == 303
    location = unquote(r.headers["location"])
    assert location.startswith("/?source=sftp://alice@sftp.example.com:22/dumps")
    assert calls == []


def test_delete_saved_sftp_source_removes_keyring_password(client: TestClient, fake_keyring) -> None:
    saved = _save_sftp_with_password(client)
    r = client.post("/sources/delete", data={"id": str(saved.id)})
    assert r.status_code == 200
    assert fake_keyring.store == {}


def test_delete_keeps_password_shared_by_another_source(client: TestClient, fake_keyring) -> None:
    first = _save_sftp_with_password(client, name="sftp-a")
    second = _save_sftp_with_password(client, name="sftp-b")
    client.post("/sources/delete", data={"id": str(first.id)})
    assert fake_keyring.store  # second source still needs it
    client.post("/sources/delete", data={"id": str(second.id)})
    assert fake_keyring.store == {}


def test_save_sftp_password_without_keyring_keeps_connection(client: TestClient, monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "keyring", None)  # import keyring raises ImportError
    r = client.post("/sources/save", data={
        "kind": "sftp", "name": "no-keyring", "host": "sftp.example.com",
        "username": "alice", "remote_path": "/dumps", "password": "s3cret",
    })
    assert r.status_code == 200
    assert "saved without its password" in r.text
    from rakedb.catalog import Catalog
    cat = Catalog(client.app.state.config.catalog_file)
    try:
        saved = cat.list_sources()
    finally:
        cat.close()
    assert saved and saved[0].name == "no-keyring"
    assert "s3cret" not in str(saved[0].config)


def test_http_browse_web(client: TestClient, http_root) -> None:
    base, _ = http_root
    r = client.post("/http/browse", data={"url": base + "/dumps/", "pattern": "*.jsonl", "recursive": "true"})
    assert r.status_code == 200 and "a.jsonl" in r.text and "b.jsonl" in r.text


def test_http_pull_web(client: TestClient, http_root) -> None:
    base, _ = http_root
    r = client.post("/http/pull", data={"url": base + "/dumps/", "pattern": "*.jsonl", "recursive": "true"})
    assert r.status_code == 200 and "Pulled to local cache" in r.text


def test_editor_has_source_tabs(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    for tab in ("Local", "SFTP", "HTTP / URL", "Saved"):
        assert tab in r.text


def test_sources_page_has_password_and_connect(client: TestClient) -> None:
    r = client.get("/sources")
    assert r.status_code == 200
    assert 'name="password"' in r.text and 'name="key_passphrase"' in r.text
    assert "Connect now" in r.text


def test_sources_connect_local(client: TestClient) -> None:
    r = client.post("/sources/connect", data={"kind": "local", "path": str(FIXTURES)}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].startswith("/?source=")


def test_query_per_file_web(client: TestClient) -> None:
    r = client.post("/query", data={"sql": "SELECT count(*) AS n FROM src", "source": str(FIXTURES),
                                    "page": "1", "page_size": "2", "per_file": "true"})
    assert r.status_code == 200
    assert "_rakedb_file" in r.text
    assert "4 rows" in r.text
    # A global aggregate in per-file mode is per-file by contract; say so.
    assert "computed this aggregate once per file" in r.text
    assert "per-file" in r.text


def test_functions_page(client: TestClient) -> None:
    r = client.get("/functions")
    assert r.status_code == 200
    assert "list_transform" in r.text and "rakedb_subscriptions" in r.text
    assert "Session settings" in r.text


def test_functions_json(client: TestClient) -> None:
    r = client.get("/functions.json")
    assert r.status_code == 200
    names = {f["name"] for f in r.json()}
    assert "list_transform" in names and "rakedb_subscriptions" in names


def test_session_json(client: TestClient) -> None:
    r = client.get("/session.json")
    assert r.status_code == 200
    data = r.json()
    assert data["duckdb_version"].startswith("v") and data["settings"]


def test_json_explorer_page(client: TestClient) -> None:
    r = client.get("/json")
    assert r.status_code == 200
    assert "JSON Explorer" in r.text and "jsonDoc" in r.text and "pathJsonPath" in r.text
    assert "jsonSaved" in r.text


def test_json_explorer_lists_saved_connections(client: TestClient) -> None:
    client.post("/sources/save", data={"kind": "local", "name": "my-dump", "path": str(FIXTURES)})
    r = client.get("/json")
    assert "my-dump" in r.text
    assert "data-value" in r.text and str(FIXTURES) in r.text


def test_json_tree_endpoint(client: TestClient, tmp_path) -> None:
    p = tmp_path / "doc.json"
    p.write_text('{"a": {"b": [1, 2]}}', encoding="utf-8")
    r = client.post("/json/tree", data={"source": str(p)})
    assert r.status_code == 200
    data = r.json()
    assert data["document"]["a"]["b"] == [1, 2] and data["file"] == str(p)


def test_json_tree_remote_http(client: TestClient, http_root) -> None:
    base, _root = http_root
    r = client.post("/json/tree", data={"source": base + "/dumps"})
    assert r.status_code == 200
    data = r.json()
    if data.get("error"):
        pytest.skip(f"HTTP listing unavailable: {data['error']}")
    assert data["remote"] is True
    assert data["file"].startswith(base)
    assert data["document"] == {"e164": "1", "n": 1}


def test_json_tree_endpoint_error(client: TestClient, tmp_path) -> None:
    r = client.post("/json/tree", data={"source": str(tmp_path / "nope.json")})
    assert r.status_code == 200
    assert "No JSON" in r.json()["error"]



def test_saved_queries_web(client: TestClient) -> None:
    assert client.get("/queries.json").json()["queries"] == []
    r = client.post("/queries/save", data={"name": "daily", "sql": "SELECT 1", "folder": "ops", "tags": "a, b"})
    assert r.status_code == 200 and r.json()["ok"]
    data = client.get("/queries.json").json()
    assert data["queries"][0]["name"] == "daily" and data["queries"][0]["tags"] == ["a", "b"]
    assert data["folders"] == ["ops"]
    qid = data["queries"][0]["id"]
    assert len(client.get("/queries.json?q=daily").json()["queries"]) == 1
    assert client.get("/queries.json?folder=nope").json()["queries"] == []
    assert client.post("/queries/delete", data={"id": qid}).json()["ok"]
    assert client.get("/queries.json").json()["queries"] == []
    assert client.post("/queries/save", data={"name": "   ", "sql": "SELECT 1"}).status_code == 400


def test_profile_endpoint(client: TestClient, tmp_path) -> None:
    p = tmp_path / "rows.jsonl"
    p.write_text("\n".join(json.dumps({"name": f"n{i}", "score": i % 3, "extra": None if i == 0 else {"a": i}})
                           for i in range(10)), encoding="utf-8")
    r = client.post("/profile", data={"sql": "SELECT * FROM src", "source": str(p)})
    assert r.status_code == 200
    assert "score" in r.text and "distinct" in r.text and "top values" in r.text
    assert "(10.0%)" in r.text  # extra is NULL once out of ten rows
    assert "10 rows" in r.text


def test_profile_rejects_writes(client: TestClient) -> None:
    r = client.post("/profile", data={"sql": "DROP TABLE src"})
    assert r.status_code == 200
    assert "read-only" in r.text.lower()


def test_query_with_variables(client: TestClient) -> None:
    r = client.post("/query", data={"sql": "SELECT getvariable('x') AS v", "source": str(SAMPLE),
                                    "page": "1", "page_size": "10", "variables": '{"x": "hello"}'})
    assert r.status_code == 200 and "hello" in r.text


def test_query_with_local_function(client: TestClient) -> None:
    functions = json.dumps([{"name": "add2", "args": "x, y", "body": "x + y"}])
    r = client.post("/query", data={"sql": "SELECT add2(2, 3) AS n", "source": str(SAMPLE),
                                    "page": "1", "page_size": "10", "functions": functions})
    assert r.status_code == 200
    assert "5" in r.text


def test_query_with_invalid_local_function_shows_error(client: TestClient) -> None:
    functions = json.dumps([{"name": "inject", "body": "1) ; SELECT 2"}])
    r = client.post("/query", data={"sql": "SELECT 1", "source": str(SAMPLE),
                                    "page": "1", "page_size": "10", "functions": functions})
    assert r.status_code == 200
    assert "Could not parse function" in r.text or "single SQL expression" in r.text


def test_macros_page_removed(client: TestClient) -> None:
    assert client.get("/macros").status_code == 404
    assert "/macros" not in client.get("/").text


def test_editor_persists_tabs_and_functions(client: TestClient) -> None:
    html = client.get("/").text
    assert "rakedb_tabs_v1" in html and "rakedb_last_source" in html
    assert "rakedb_functions" in html and 'name="functions"' in html


def test_editor_has_variables_and_autocomplete(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert "Variables (" in r.text and "variablesInput" in r.text
    assert "showHint" in r.text and "sqHint" in r.text


def test_editor_has_workbench_tools(client: TestClient) -> None:
    html = client.get("/").text
    for needle in ("cmdPalette", "savedMenu", "snippetsMenu", "shortcutsModal",
                   "formatSql", "runFromEditor"):
        assert needle in html, needle


def test_results_workbench_controls(client: TestClient) -> None:
    r = client.post("/query", data={"sql": "SELECT 1 AS a, {'x': 1} AS nested",
                                    "page": "1", "page_size": "10"})
    assert r.status_code == 200
    for needle in ("gridFilters", "columnsMenu", "jsonModal", "profileBody",
                   "rowSelAll", "cell-expand", "downloadAs"):
        assert needle in r.text, needle


def test_saved_source_last_used_is_formatted(client: TestClient) -> None:
    client.post("/sources/save", data={"kind": "local", "name": "fmt", "path": str(FIXTURES)})
    from rakedb.catalog import Catalog
    cat = Catalog(client.app.state.config.catalog_file)
    saved = next(s for s in cat.list_sources() if s.name == "fmt")
    cat.close()
    client.post("/sources/use", data={"id": str(saved.id)})
    page = client.get("/sources").text
    assert re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", page), "last used must be a readable local time"
    assert str(saved.last_used) not in page, "raw unix timestamp must not be shown"


def test_source_test_local(client: TestClient) -> None:
    r = client.post("/sources/test", data={"kind": "local", "path": str(FIXTURES)})
    assert r.status_code == 200 and "connected" in r.text and "path exists" in r.text
    r = client.post("/sources/test", data={"kind": "local", "path": str(FIXTURES / "missing")})
    assert "failed" in r.text and "Path not found" in r.text


def test_source_test_saved_connection(client: TestClient) -> None:
    client.post("/sources/save", data={"kind": "local", "name": "probe", "path": str(FIXTURES)})
    from rakedb.catalog import Catalog
    cat = Catalog(client.app.state.config.catalog_file)
    saved = next(s for s in cat.list_sources() if s.name == "probe")
    cat.close()
    r = client.post("/sources/test", data={"saved": "1", "id": str(saved.id)})
    assert r.status_code == 200 and "connected" in r.text


def test_source_test_http(client: TestClient, http_root) -> None:
    base, _ = http_root
    r = client.post("/sources/test", data={"kind": "http", "url": base + "/dumps/"})
    assert r.status_code == 200 and "connected" in r.text and "2 file" in r.text


def test_schema_page_offers_saved_connections(client: TestClient) -> None:
    client.post("/sources/save", data={"kind": "local", "name": "schema-src", "path": str(FIXTURES)})
    page = client.get("/schema").text
    assert "schema-src" in page and 'name="redirect_to" value="/schema"' in page
    from rakedb.catalog import Catalog
    cat = Catalog(client.app.state.config.catalog_file)
    saved = next(s for s in cat.list_sources() if s.name == "schema-src")
    cat.close()
    r = client.post("/sources/use", data={"id": str(saved.id), "redirect": "1", "redirect_to": "/schema"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/schema?source=")


def test_history_clear_by_date(client: TestClient) -> None:
    client.post("/query", data={"sql": "SELECT 1 AS x", "source": str(SAMPLE), "page": "1", "page_size": "10"})
    cfg = client.app.state.config
    audit_path = Path(cfg.audit.directory) / "audit.jsonl"
    old_query = {"event": "query", "timestamp_unix": 1.0, "timestamp_iso": "1970-01-01T00:00:00Z",
                 "sql": "SELECT old FROM src"}
    old_other = {"event": "source_save", "timestamp_unix": 1.0, "timestamp_iso": "1970-01-01T00:00:00Z"}
    with audit_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(old_query) + "\n" + json.dumps(old_other) + "\n")
    r = client.post("/history/clear", data={"before": "2020-01-01"}, follow_redirects=False)
    assert r.status_code == 303
    lines = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert not any(e.get("sql") == "SELECT old FROM src" for e in lines), "old query history removed"
    assert any(e.get("event") == "source_save" for e in lines), "other audit events kept"
    assert any(e.get("event") == "history_clear" for e in lines), "the clear action is audited"
    assert any(e.get("event") == "query" for e in lines), "recent query history kept"


def test_finished_result_is_kept_for_navigation(client: TestClient) -> None:
    r = client.post("/query", data={"sql": "SELECT 1 AS x", "source": str(SAMPLE),
                                    "run_id": "keep-me", "page": "1", "page_size": "10"})
    assert r.status_code == 200
    restored = client.get("/query/result", params={"run_id": "keep-me"})
    assert restored.status_code == 200 and "results-card" in restored.text
    missing = client.get("/query/result", params={"run_id": "other"})
    assert "No stored result" in missing.text


def test_editor_reattaches_to_runs(client: TestClient) -> None:
    html = client.get("/").text
    assert "/query/result" in html and "restoreTabResult" in html and "runAt" in html


def test_failed_query_result_is_kept_for_navigation(client: TestClient) -> None:
    r = client.post("/query", data={"sql": "SELECT * FROM missing_table", "source": str(SAMPLE),
                                    "run_id": "failed-run", "page": "1", "page_size": "10"})
    assert r.status_code == 200
    restored = client.get("/query/result", params={"run_id": "failed-run"})
    assert "missing_table" in restored.text


def test_functions_page_manages_local_functions(client: TestClient) -> None:
    r = client.get("/functions")
    assert r.status_code == 200
    assert "Local functions" in r.text and 'id="lfnName"' in r.text
    assert "localFnBody" in r.text and "parseTime" in r.text


def test_sidebar_can_be_collapsed(client: TestClient) -> None:
    html = client.get("/").text
    assert 'id="sidebarToggle"' in html and "toggleSidebar" in html
    assert "rakedb_sidebar_collapsed" in html
    # Static assets are versioned so a stylesheet change is never masked by
    # the browser cache (the collapse rules live in rakedb.css).
    assert "/static/rakedb.css?v=" in html


def test_editor_stop_is_immediate(client: TestClient) -> None:
    html = client.get("/").text
    assert "setStopState" in html and "stopRequested" in html
    assert "Stopping." in html
    assert "btn.disabled = !!stopping" in html


def test_editor_local_tab_saves_pattern_and_date(client: TestClient) -> None:
    html = client.get("/").text
    assert "data-local-inputs" in html
    assert "syncLocalPath" in html and "useLocalSource" in html


def test_docs_browser_serves_markdown(client: TestClient) -> None:
    index = client.get("/docs")
    assert index.status_code == 200
    assert "rakeDB Documentation" in index.text
    assert "SQL reference" in index.text      # navigation section
    assert "docs-group-title" in index.text    # collapsible groups
    assert 'id="docsSearch"' in index.text     # search box
    page = client.get("/docs/sql-guide/introduction.md")
    assert page.status_code == 200
    assert "<h1>" in page.text
    # relative markdown links are rewritten to in-app routes
    assert 'href="/docs/sql-guide/sql-reference.md"' in page.text
    # active page + breadcrumbs + previous/next navigation
    assert 'class="docs-link active"' in page.text
    assert 'class="docs-crumbs"' in page.text
    assert 'class="docs-pager"' in page.text
    # fenced code is syntax-highlighted (Pygments token spans)
    assert "<span class=" in page.text
    assert client.get("/docs/does-not-exist.md").status_code == 404
    # traversal is refused (encoded so the client does not normalize it away)
    assert client.get("/docs/%2E%2E/pyproject.toml").status_code == 404
    # only image assets are served from the docs tree
    assert client.get("/docs-assets/getting-started/introduction.md").status_code == 404
    hits = client.get("/docs-search.json", params={"q": "ORDINALITY"}).json()
    assert any(h["path"] == "sql-guide/json-arrays.md" for h in hits), hits
    assert client.get("/docs-search.json", params={"q": "x"}).json() == []


def test_documentation_link_in_editor(client: TestClient) -> None:
    html = client.get("/").text
    assert 'href="/docs"' in html and "Documentation" in html


def test_validate_local_function(client: TestClient) -> None:
    ok = client.post("/functions/validate", data={"name": "etTime", "args": "t", "body": "t * 3"})
    assert ok.status_code == 200 and ok.json()["ok"] is True
    bad = client.post("/functions/validate", data={"name": "etTime", "args": "etTime", "body": "(t*3)"})
    assert bad.status_code == 200 and bad.json()["ok"] is False
    assert "Referenced column" in bad.json()["error"]


def test_results_offer_grid_json_and_text_views(client: TestClient) -> None:
    r = client.post("/query", data={"sql": "SELECT 1 AS n, 'a' AS s", "source": str(SAMPLE),
                                    "page": "1", "page_size": "10"})
    assert r.status_code == 200
    assert 'id="r-json"' in r.text and 'id="r-text"' in r.text
    assert 'id="jsonView"' in r.text and 'id="textView"' in r.text
    assert 'data-type="' in r.text and 'class="num"' in r.text


def _saved_local(client: TestClient, name: str):
    from rakedb.catalog import Catalog
    cat = Catalog(client.app.state.config.catalog_file)
    try:
        return next(s for s in cat.list_sources() if s.name == name)
    finally:
        cat.close()


def test_saved_local_source_keeps_pattern_and_applies_it(client: TestClient, tmp_path: Path) -> None:
    dumps = tmp_path / "dumps"
    dumps.mkdir()
    (dumps / "a.jsonl").write_text('{"n": 1}\n', encoding="utf-8")
    (dumps / "b.jsonl").write_text('{"n": 2}\n', encoding="utf-8")
    r = client.post("/sources/save", data={"kind": "local", "name": "patterned",
                                           "path": str(dumps), "pattern": "a.jsonl"})
    assert r.status_code == 200
    saved = _saved_local(client, "patterned")
    assert saved.config["path"] == str(dumps)
    assert saved.config["pattern"] == "a.jsonl"

    used = client.post("/sources/use", data={"id": str(saved.id), "redirect": "1"},
                       follow_redirects=False)
    assert used.status_code == 303
    location = unquote(used.headers["location"])
    assert "pattern=a.jsonl" in location
    src = location.split("source=", 1)[1]

    html = client.post("/query", data={"sql": "SELECT * FROM src", "source": src,
                                       "page": "1", "page_size": "10"}).text
    assert re.search(r'class="result-summary">1 row[^s]', html)  # only a.jsonl matched, not both files


def test_save_local_source_accepts_inline_options(client: TestClient, tmp_path: Path) -> None:
    dumps = tmp_path / "dumps"
    dumps.mkdir()
    (dumps / "a.jsonl").write_text('{"n": 1}\n', encoding="utf-8")
    r = client.post("/sources/save", data={"kind": "local", "name": "inline",
                                           "path": f"{dumps}?pattern=a.jsonl&date=2026-12-05"})
    assert r.status_code == 200
    saved = _saved_local(client, "inline")
    assert saved.config["path"] == str(dumps)
    assert saved.config["pattern"] == "a.jsonl" and saved.config["date"] == "2026-12-05"


def test_scan_and_json_tree_honor_local_pattern(client: TestClient, tmp_path: Path) -> None:
    dumps = tmp_path / "dumps"
    dumps.mkdir()
    (dumps / "a.jsonl").write_text('{"n": 1}\n', encoding="utf-8")
    (dumps / "b.jsonl").write_text('{"n": 2}\n', encoding="utf-8")
    src = f"{dumps}?pattern=a.jsonl"
    scan = client.get("/scan", params={"source": src}).json()
    assert scan["file_count"] == 1
    assert scan["files"][0]["name"] == "a.jsonl"
    tree = client.post("/json/tree", data={"source": src})
    assert tree.status_code == 200
    assert tree.json()["file"].endswith("a.jsonl")


def test_history_delete_single_entry(client: TestClient) -> None:
    client.post("/query", data={"sql": "SELECT 1 AS x", "source": str(SAMPLE),
                                "page": "1", "page_size": "10"})
    entries = client.get("/history.json").json()
    entry = next(e for e in entries if e.get("event") == "query")
    r = client.post("/history/delete", data={"event_id": entry["event_id"]},
                    follow_redirects=False)
    assert r.status_code == 303
    remaining = client.get("/history.json").json()
    assert all(e["event_id"] != entry["event_id"] for e in remaining)
    cfg = client.app.state.config
    lines = [json.loads(line) for line in
             (Path(cfg.audit.directory) / "audit.jsonl").read_text(encoding="utf-8").splitlines()
             if line.strip()]
    assert any(e.get("event") == "history_delete" for e in lines)


def test_history_clear_all_keeps_other_audit_events(client: TestClient) -> None:
    client.post("/query", data={"sql": "SELECT 2 AS y", "source": str(SAMPLE),
                                "page": "1", "page_size": "10"})
    client.post("/sources/save", data={"kind": "local", "name": "kept", "path": str(FIXTURES)})
    r = client.post("/history/clear-all", follow_redirects=False)
    assert r.status_code == 303
    assert client.get("/history.json").json() == []
    cfg = client.app.state.config
    lines = [json.loads(line) for line in
             (Path(cfg.audit.directory) / "audit.jsonl").read_text(encoding="utf-8").splitlines()
             if line.strip()]
    assert any(e.get("event") == "source_save" for e in lines)
    assert any(e.get("event") == "history_clear" for e in lines)


# ------------------------------------------------------------ source explorer & workflow continuity
def test_explore_page_empty_state(client: TestClient) -> None:
    r = client.get("/explore")
    assert r.status_code == 200
    assert "Source explorer" in r.text and "Choose a source to explore" in r.text
    assert "workflow-step" in r.text


def test_explore_lists_files_with_handoffs(client: TestClient, tmp_path) -> None:
    folder = tmp_path / "orders"
    folder.mkdir()
    (folder / "a.json").write_text('{"order_id": 1}', encoding="utf-8")
    r = client.get("/explore", params={"source": str(folder)})
    assert r.status_code == 200
    assert "a.json" in r.text and "orders" in r.text
    assert "/json?source=" in r.text and "/schema?source=" in r.text and "Query" in r.text
    r2 = client.get("/explore", params={"source": str(folder), "q": "no-such-file"})
    assert "No matching files" in r2.text


def test_explore_selected_file_flows_into_json_explorer(client: TestClient, tmp_path) -> None:
    p = tmp_path / "doc.json"
    p.write_text('{"order_id": 1}', encoding="utf-8")
    page = client.get("/json", params={"source": str(tmp_path), "file": str(p)}).text
    assert "RAKEDB_JSON_FILE" in page and "doc.json" in page
    assert "explore?source=" in page


def test_editor_exposes_explorer_handoff_and_source_panel(client: TestClient) -> None:
    html = client.get("/").text
    assert 'href="/explore"' in html and "Explorer" in html
    assert 'id="sourcePanel"' in html and "toggleSourceOptions" in html
    assert 'id="globalSource"' in html and "rakedb_source" in html


def test_query_error_state_is_accessible_and_theme_aware(client: TestClient) -> None:
    r = client.post("/query", data={"sql": "SELECT * FROM missing_table_for_ux_test",
                                    "source": str(SAMPLE), "page": "1", "page_size": "10"})
    assert r.status_code == 200
    assert 'class="result-error"' in r.text and 'role="alert"' in r.text
    assert "Query error" in r.text
    assert "background:#fff" not in r.text and "#fecaca" not in r.text


def test_sources_page_has_kind_picker_and_explore_action(client: TestClient) -> None:
    client.post("/sources/save", data={"kind": "local", "name": "orders-eu",
                                       "description": "EU orders archive", "path": str(FIXTURES)})
    page = client.get("/sources").text
    assert "Data sources" in page and "orders-eu" in page and "EU orders archive" in page
    assert "source-kind-grid" in page and 'value="/explore"' in page
    assert 'data-kind="sftp"' in page and 'data-kind="http"' in page


def test_results_summary_uses_singular_row(client: TestClient) -> None:
    r = client.post("/query", data={"sql": "SELECT 1 AS only_row", "source": "", "page": "1", "page_size": "10"})
    assert r.status_code == 200
    assert re.search(r'class="result-summary">1 row[^s]', r.text)
    assert "5000 rows" not in r.text


def test_nav_is_grouped_and_pages_expose_source_context_chip(client: TestClient) -> None:
    html = client.get("/").text
    for group in ("Workspace", "Data", "Reference"):
        assert f'<div class="nav-group">{group}</div>' in html
    for href in ('href="/"', 'href="/history"', 'href="/sources"', 'href="/explore"',
                 'href="/schema"', 'href="/json"', 'href="/functions"', 'href="/docs"'):
        assert href in html
    assert 'id="globalSource"' in html and 'id="globalSourceName"' in html


def test_saved_source_use_can_redirect_to_explorer(client: TestClient, tmp_path: Path) -> None:
    (tmp_path / "a.json").write_text('{"n": 1}', encoding="utf-8")
    client.post("/sources/save", data={"kind": "local", "name": "explore-target", "path": str(tmp_path)})
    saved = _saved_local(client, "explore-target")
    r = client.post("/sources/use", data={"id": str(saved.id), "redirect": "1", "redirect_to": "/explore"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].startswith("/explore?source=")
    landing = client.get(r.headers["location"])
    assert landing.status_code == 200 and "a.json" in landing.text


def test_saved_source_use_ignores_external_redirect_target(client: TestClient, tmp_path: Path) -> None:
    client.post("/sources/save", data={"kind": "local", "name": "safe-target", "path": str(tmp_path)})
    saved = _saved_local(client, "safe-target")
    r = client.post("/sources/use", data={"id": str(saved.id), "redirect": "1",
                                          "redirect_to": "https://evil.example/phish"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/?source=")


def test_saved_source_use_rejects_protocol_relative_redirects(client: TestClient, tmp_path: Path) -> None:
    client.post("/sources/save", data={"kind": "local", "name": "proto-target", "path": str(tmp_path)})
    saved = _saved_local(client, "proto-target")
    for target in ("//evil.example/phish", "/\\evil.example/phish", "/ok\r\nX-Injected: 1"):
        r = client.post("/sources/use", data={"id": str(saved.id), "redirect": "1",
                                              "redirect_to": target},
                        follow_redirects=False)
        assert r.status_code == 303, target
        assert r.headers["location"].startswith("/?source="), target


def test_source_allowlists_cover_query_scan_partial_and_local_test(tmp_path: Path) -> None:
    outside = tmp_path / "outside.jsonl"
    outside.write_text('{"e164":"1"}\n', encoding="utf-8")
    cfg = load_config()
    cfg.home = str(tmp_path / "home")
    cfg.home_dir.mkdir(parents=True, exist_ok=True)
    cfg.audit.directory = str(tmp_path / "audit")
    cfg.catalog_path = str(tmp_path / "catalog.db")
    cfg.cache.directory = str(tmp_path / "cache")
    cfg.engine.temp_directory = str(tmp_path / "tmp")
    cfg.web.auth_enabled = False
    cfg.web.allow_localhost_no_auth = True
    cfg.web.allowed_source_roots = [str(FIXTURES)]
    cfg.web.allowed_remote_hosts = ["allowed.example"]
    with TestClient(create_app(cfg), client=("127.0.0.1", 50000)) as c:
        # Normal /query mode (not per-file) and file:// URIs.
        assert c.post("/query", data={"sql": "SELECT 1", "source": str(outside)}).status_code == 403
        assert c.post("/query", data={"sql": "SELECT 1", "source": outside.as_uri()}).status_code == 403
        assert c.post("/query", data={"sql": "SELECT 1", "source": str(outside),
                                      "per_file": "1"}).status_code == 403
        # /scan-partial listing (local and remote).
        assert c.get("/scan-partial", params={"source": str(outside)}).status_code == 403
        assert c.get("/scan-partial", params={"source": "sftp://evil.example/x"}).status_code == 403
        # /sources/test local branch.
        assert c.post("/sources/test", data={"kind": "local", "path": str(outside)}).status_code == 403
        # Allowed sources keep working.
        assert c.get("/scan-partial", params={"source": str(FIXTURES)}).status_code == 200
        r = c.post("/sources/test", data={"kind": "local", "path": str(FIXTURES)})
        assert r.status_code == 200 and "connected" in r.text
        r = c.post("/query", data={"sql": "SELECT count(*) AS n FROM src", "source": str(SAMPLE)})
        assert r.status_code == 200 and "results-card" in r.text


def test_http_redirect_to_disallowed_host_is_blocked(tmp_path: Path) -> None:
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_HEAD(self) -> None:
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.2:1/secret.json")
            self.end_headers()

        do_GET = do_HEAD

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        cfg = load_config()
        cfg.home = str(tmp_path / "home")
        cfg.home_dir.mkdir(parents=True, exist_ok=True)
        cfg.audit.directory = str(tmp_path / "audit")
        cfg.catalog_path = str(tmp_path / "catalog.db")
        cfg.cache.directory = str(tmp_path / "cache")
        cfg.web.auth_enabled = False
        cfg.web.allow_localhost_no_auth = True
        cfg.web.allowed_remote_hosts = ["127.0.0.1"]
        cfg.web.allowed_source_roots = []
        with TestClient(create_app(cfg), client=("127.0.0.1", 50000)) as c:
            url = f"http://127.0.0.1:{server.server_address[1]}/redir.json"
            r = c.post("/sources/test", data={"kind": "http", "url": url})
            assert r.status_code == 200
            assert "failed" in r.text and "127.0.0.2" in r.text
    finally:
        server.shutdown()
        server.server_close()
