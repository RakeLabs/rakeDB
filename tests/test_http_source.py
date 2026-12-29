"""HTTP/URL sources against a real local HTTP server."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rakedb.config import CacheConfig, HttpConfig
from rakedb.engine import DuckDBEngine
from rakedb.exceptions import SourceError
from rakedb.sources.cache import CacheManager
from rakedb.sources.http import HttpSource
from rakedb.sources.resolve import resolve_http_source, resolve_source_uri


def test_http_list_directory(http_root) -> None:
    base, _ = http_root
    with HttpSource() as src:
        files = src.list_files(base + "/dumps/")
    names = {f.name for f in files}
    assert names == {"a.jsonl", "b.jsonl"}


def test_http_list_pattern(http_root) -> None:
    base, _ = http_root
    with HttpSource() as src:
        files = src.list_files(base + "/dumps/", pattern="a*")
    assert [f.name for f in files] == ["a.jsonl"]


def test_http_download_and_resolve(tmp_path: Path, http_root) -> None:
    base, _ = http_root
    cache = CacheManager(tmp_path / "cache", CacheConfig())
    first = resolve_http_source(base + "/dumps/", cache=cache, http_config=HttpConfig())
    assert len(first.local_paths) == 2 and first.pulled == 2
    assert all(p.exists() for p in first.local_paths)
    second = resolve_http_source(base + "/dumps/", cache=cache, http_config=HttpConfig())
    assert second.pulled == 0 and second.skipped == 2


def test_http_host_allowlist_blocks_disallowed_listing(http_root) -> None:
    base, _ = http_root
    with HttpSource(allowed_hosts=["allowed.example"]) as src, pytest.raises(SourceError, match="not allowed"):
        src.list_files(base + "/dumps/")
    with HttpSource(allowed_hosts=["127.0.0.1"]) as src:
        assert {f.name for f in src.list_files(base + "/dumps/")} == {"a.jsonl", "b.jsonl"}


def test_http_host_allowlist_blocks_redirects() -> None:
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_GET(self) -> None:
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.2:1/secret.json")
            self.end_headers()

        do_HEAD = do_GET

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        with HttpSource(allowed_hosts=["127.0.0.1"]) as src, pytest.raises(SourceError, match="not allowed"):
            src.list_files(base + "/redir.json")
    finally:
        server.shutdown()
        server.server_close()


def test_http_host_allowlist_skips_external_listing_links(http_root) -> None:
    base, root = http_root
    links = root / "links"
    links.mkdir()
    (links / "a.jsonl").write_text('{"n":1}\n', encoding="utf-8")
    (links / "index.html").write_text(
        '<a href="http://127.0.0.2:1/evil.json">evil</a>'
        '<a href="/links/a.jsonl">a</a>',
        encoding="utf-8",
    )
    with HttpSource(allowed_hosts=["127.0.0.1"]) as src:
        files = src.list_files(base + "/links/")
    assert [f.name for f in files] == ["a.jsonl"]


def test_http_engine_query(tmp_path: Path, http_root) -> None:
    base, _ = http_root
    cache = CacheManager(tmp_path / "cache", CacheConfig())

    def resolver(uri: str) -> list[str]:
        return [str(p) for p in resolve_source_uri(uri, cache=cache, http_config=HttpConfig()).local_paths]

    with DuckDBEngine(remote_resolver=resolver) as eng:
        n = eng.query_json(base + "/dumps/", "SELECT count(*) FROM {source}").rows[0][0]
        total = eng.query_json(base + "/dumps/", "SELECT sum(n) FROM {source}").rows[0][0]
    assert n == 2 and total == 3


def test_http_direct_file(http_root) -> None:
    base, _ = http_root
    with HttpSource() as src:
        files = src.list_files(base + "/dumps/a.jsonl")
    assert len(files) == 1 and files[0].name == "a.jsonl"



def test_http_head_404_and_pattern_only_url_resolve_the_file() -> None:
    """APIs like evalmatch.com 404 HEAD and the directory, but serve the file."""
    import http.server
    import threading

    payload = b'[{"id": 1}, {"id": 2}]'

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_HEAD(self) -> None:
            self.send_error(404)

        def do_GET(self) -> None:
            if self.path != "/api/cases.json":
                self.send_error(404)
                return
            if self.headers.get("Range"):
                self.send_response(206)
                self.send_header("Content-Range", f"bytes 0-0/{len(payload)}")
                self.send_header("Content-Length", "1")
                self.end_headers()
                self.wfile.write(payload[:1])
            else:
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        with HttpSource() as src:
            direct = src.list_files(base + "/api/cases.json")
            # The editor carries the pattern in the URI; it must not be sent
            # to the server (?pattern=...) and /api/ has no listing to filter.
            via_pattern = src.list_files(base + "/api/?pattern=cases.json")
        assert [f.name for f in direct] == ["cases.json"]
        assert [f.name for f in via_pattern] == ["cases.json"]
        assert direct[0].size == via_pattern[0].size == len(payload)
    finally:
        server.shutdown()
        server.server_close()


def test_http_extensionless_api_document(tmp_path: Path, http_root) -> None:
    """API URLs like /users/hadley/repos have no extension; cached as .json so it is queryable."""
    base, root = http_root
    (root / "api").write_text(json.dumps([{"id": 1}, {"id": 2}]), encoding="utf-8")
    cache = CacheManager(tmp_path / "cache", CacheConfig())
    selection = resolve_http_source(base + "/api", cache=cache, http_config=HttpConfig())
    assert selection.local_paths[0].name == "api.json"
    with DuckDBEngine(remote_resolver=lambda uri: [str(p) for p in resolve_source_uri(uri, cache=cache, http_config=HttpConfig()).local_paths]) as eng:
        n = eng.query_json(str(selection.local_directory), "SELECT count(*) FROM {source}").rows[0][0]
    assert n == 2


