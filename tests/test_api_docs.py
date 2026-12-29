"""Offline API reference (/api/docs) and enriched OpenAPI schema."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rakedb.config import load_config
from rakedb.web.app import create_app

FIXTURES = Path(__file__).parent / "fixtures"
SAMPLE = FIXTURES / "sample_records.jsonl"


@pytest.fixture
def client(tmp_path: Path, monkeypatch) -> TestClient:
    cfg = load_config()
    cfg.home = str(tmp_path / "home")
    cfg.audit.directory = str(tmp_path / "audit")
    cfg.web.auth_enabled = False
    cfg.web.allow_localhost_no_auth = True
    cfg.home_dir.mkdir(parents=True, exist_ok=True)
    return TestClient(create_app(cfg), client=("127.0.0.1", 50000))


def test_api_docs_is_self_contained_and_populated(client: TestClient) -> None:
    r = client.get("/api/docs")
    assert r.status_code == 200
    html = r.text
    # No CDN / Swagger UI shell: assets are same-origin only and the page is
    # rendered from the live OpenAPI schema.
    assert "cdn.jsdelivr.net" not in html
    assert "swagger-ui" not in html.lower()
    for marker in ("/query", "/sources", "/settings", "/export", "/api/openapi.json",
                   "Run a read-only SQL query", "api-method-post", 'id="apiSearch"'):
        assert marker in html, marker
    # Grouped by curated tags.
    for group in ("Queries", "Sources", "Settings", "Storage"):
        assert f'id="api-{group.lower()}"' in html, group


def test_api_docs_operation_anchor_and_body_fields(client: TestClient) -> None:
    html = client.get("/api/docs").text
    assert 'id="op-post-query"' in html
    # Form field names come from the FastAPI signature, not from hand-written docs.
    assert "<code>sql</code>" in html and "<code>source</code>" in html
    assert "x-www-form-urlencoded" in html


def test_api_openapi_is_enriched(client: TestClient) -> None:
    r = client.get("/api/openapi.json")
    assert r.status_code == 200
    schema = r.json()
    assert schema["info"]["title"] == "rakeDB"
    assert schema["info"]["description"]
    tags = [t["name"] for t in schema["tags"]]
    assert "settings" in tags and "queries" in tags
    query = schema["paths"]["/query"]["post"]
    assert query["tags"] == ["queries"]
    assert query["summary"] == "Run a read-only SQL query"
    assert query["description"]
    assert query["security"]
    settings = schema["paths"]["/settings"]["get"]
    assert settings["tags"] == ["settings"]
    # The reference endpoints themselves are not part of the documented API.
    assert "/api/docs" not in schema["paths"]
    assert "/api/openapi.json" not in schema["paths"]


def test_api_docs_covers_every_schema_operation(client: TestClient) -> None:
    schema = client.get("/api/openapi.json").json()
    html = client.get("/api/docs").text
    from rakedb.web.apidocs import _anchor
    for path, item in schema["paths"].items():
        for method in item:
            if method.upper() not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
                continue
            assert f'id="{_anchor(method.upper(), path)}"' in html, (method, path)
