"""Remote SFTP source resolution: sftp:// -> local cache, engine wiring, web endpoints."""

from __future__ import annotations

import io
import threading
from pathlib import Path
from typing import ClassVar, Self

import pytest
from fastapi.testclient import TestClient

from rakedb.config import CacheConfig, SftpConfig, load_config
from rakedb.engine import DuckDBEngine
from rakedb.exceptions import CacheError, QueryCancelledError, SftpError, SourceError
from rakedb.sources.base import RemoteFileInfo
from rakedb.sources.cache import CacheManager
from rakedb.sources.credentials import SftpCredentials
from rakedb.sources.remote import (
    RemoteFileStream,
    build_sftp_uri,
    local_target,
    parse_sftp_location,
    resolve_remote_source,
)
from rakedb.sources.resolve import resolve_source_uri
from rakedb.sources.sftp import SftpSource
from rakedb.sources.staging import _entry_valid, _source_directory
from rakedb.web.app import create_app

FIXTURES = Path(__file__).parent / "fixtures"
SAMPLE = FIXTURES / "sample_records.jsonl"


@pytest.fixture(autouse=True)
def _isolate_keyring(monkeypatch):
    """Never read the developer's real OS keyring from these tests."""
    monkeypatch.setattr("rakedb.sources.remote.get_keyring_password", lambda **kwargs: None)


class _FakeSftp:
    instances: ClassVar[list[_FakeSftp]] = []

    def __init__(self, files: list[RemoteFileInfo], payloads: dict[str, bytes]):
        self.files = files
        self.payloads = payloads
        self.downloaded: list[str] = []
        self.checksum_calls: list[str] = []
        _FakeSftp.instances.append(self)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def list_files(self, path: str, *, recursive: bool = True, pattern: str | None = None,
                   date: str | None = None) -> list[RemoteFileInfo]:
        return self.files

    def download(self, remote: str, local: Path, *, resume: bool = True,
                 expected_size: int | None = None) -> Path:
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(self.payloads[remote])
        self.downloaded.append(remote)
        return local

    def connect(self) -> None:
        return None

    def close(self) -> None:
        return None

    def remote_checksum(self, path: str) -> str | None:
        self.checksum_calls.append(path)
        return None


def _files() -> tuple[list[RemoteFileInfo], dict[str, bytes]]:
    a = RemoteFileInfo(path="/dumps/2026-12-05/a.jsonl", name="a.jsonl", size=6, mtime=1.0)
    b = RemoteFileInfo(path="/dumps/2026-12-05/b.jsonl", name="b.jsonl", size=6, mtime=1.0)
    return [a, b], {a.path: b'{"a":1}\n', b.path: b'{"b":2}\n'}


def _patch_sftp(monkeypatch) -> None:
    files, payloads = _files()
    _FakeSftp.instances.clear()
    factory = lambda **kwargs: _FakeSftp(files, payloads)
    monkeypatch.setattr("rakedb.sources.remote.SftpSource", factory)
    monkeypatch.setattr("rakedb.sources.sftp.SftpSource", factory)


def test_parse_sftp_location_with_query() -> None:
    loc = parse_sftp_location("sftp://alice@host:2222/dumps?date=2026-12-05&pattern=*.jsonl&recursive=0")
    assert loc.host == "host" and loc.port == 2222 and loc.username == "alice"
    assert loc.path == "/dumps" and loc.date == "2026-12-05" and loc.pattern == "*.jsonl"
    assert loc.recursive is False


def test_parse_sftp_location_missing_host() -> None:
    with pytest.raises(SftpError, match="missing a host"):
        parse_sftp_location("sftp://user@:22/dumps")


def test_parse_sftp_location_infers_host_from_email_login() -> None:
    uri = ("sftp://analyst@example.com@:22"
           "/home/analyst@example.com/data/archive")
    loc = parse_sftp_location(uri)
    assert loc.host == "example.com"
    assert loc.username == "analyst@example.com"
    assert loc.port == 22
    assert loc.path == "/home/analyst@example.com/data/archive"


def test_parse_sftp_location_explicit_host_wins() -> None:
    loc = parse_sftp_location("sftp://user@example.com@sftp.example.com:2222/dumps")
    assert loc.host == "sftp.example.com"
    assert loc.username == "user@example.com"


def test_build_sftp_uri_email_username_roundtrip() -> None:
    uri = build_sftp_uri(
        "example.com",
        "/home/analyst@example.com/data/archive",
        username="analyst@example.com",
    )
    assert "%40" in uri
    loc = parse_sftp_location(uri)
    assert loc.host == "example.com"
    assert loc.username == "analyst@example.com"
    assert loc.path == "/home/analyst@example.com/data/archive"


def test_build_sftp_uri_accepts_user_at_host_and_port() -> None:
    loc = parse_sftp_location(build_sftp_uri("analyst@example.com", "/dumps"))
    assert loc.host == "example.com"
    assert loc.username == "analyst"
    assert parse_sftp_location(build_sftp_uri("example.com:2222", "/dumps")).port == 2222


def test_build_sftp_uri_requires_host() -> None:
    with pytest.raises(SftpError, match="host is required"):
        build_sftp_uri("   ", "/dumps")


def test_local_target_is_deterministic(tmp_path: Path) -> None:
    a = local_target(tmp_path, "host", 22, "/dumps/x.jsonl")
    b = local_target(tmp_path, "host", 22, "/dumps/x.jsonl")
    assert a == b and a.is_relative_to(tmp_path)
    # path traversal is neutralized
    assert ".." not in str(local_target(tmp_path, "host", 22, "/../../etc/passwd"))


def test_download_uses_listing_size_without_stat(tmp_path: Path) -> None:
    """A 5,000-file pull must not pay an extra SFTP stat round trip per file."""
    payload = b"a,b,c\n1,2,3\n"

    class _Remote:
        def __init__(self) -> None:
            self.buf = io.BytesIO(payload)

        def __enter__(self):
            return self

        def __exit__(self, *exc: object) -> None:
            self.buf.close()

        def read(self, size: int = -1) -> bytes:
            return self.buf.read(size)

        def seek(self, pos: int) -> None:
            self.buf.seek(pos)

    class _Client:
        def __init__(self) -> None:
            self.stat_calls: list[str] = []

        def stat(self, path: str):
            self.stat_calls.append(path)
            raise AssertionError("stat must not be called when expected_size is known")

        def open(self, path: str, mode: str) -> _Remote:
            assert path == "/dumps/a.csv" and mode == "rb"
            return _Remote()

    client = _Client()
    source = SftpSource(host="h", credentials=SftpCredentials(username="u"),
                        verify_checksum=False, max_retries=0)
    source.connect = lambda: client  # type: ignore[method-assign]
    local = tmp_path / "a.csv"
    source.download("/dumps/a.csv", local, expected_size=len(payload))
    assert local.read_bytes() == payload
    assert client.stat_calls == []

    # A complete zero-byte file is valid and must not be downloaded again.
    empty = tmp_path / "empty.csv"
    empty.write_bytes(b"")
    source.download("/dumps/a.csv", empty, expected_size=0)
    assert empty.stat().st_size == 0


def test_stage_compacts_each_batch_into_one_parquet(tmp_path: Path, monkeypatch) -> None:
    _patch_sftp(monkeypatch)
    staging = tmp_path / "staging"
    selection = resolve_source_uri(
        "sftp://u@host/dumps", cache=CacheManager(tmp_path / "cache", CacheConfig()),
        staging_dir=str(staging), mode="stage",
        sftp_config=SftpConfig(verify_checksum=False, max_parallel_downloads=1),
        credentials=SftpCredentials(username="u"),
    )
    parquet = list((selection.data_directory).glob("*.parquet"))
    assert len(parquet) == 1, parquet
    assert selection.staged == 2 and selection.rows == 2


def test_stage_batch_size_is_configurable(tmp_path: Path, monkeypatch) -> None:
    _patch_sftp(monkeypatch)
    staging = tmp_path / "staging"
    config = CacheConfig(staging_batch_files=1)
    selection = resolve_source_uri(
        "sftp://u@host/dumps", cache=CacheManager(tmp_path / "cache", config),
        staging_dir=str(staging), mode="stage",
        sftp_config=SftpConfig(verify_checksum=False, max_parallel_downloads=1),
        credentials=SftpCredentials(username="u"),
    )
    parquet = list((selection.data_directory).glob("*.parquet"))
    assert len(parquet) == 2, parquet
    assert selection.staged == 2 and selection.rows == 2
    assert selection.data_directory.parent.parent == staging


def test_staging_directory_is_stable_across_uri_encodings(tmp_path: Path) -> None:
    """Saved (percent-encoded) and typed URIs must share one staging store."""
    raw = "sftp://user@example.com@host:22/dumps?pattern=*.jsonl"
    encoded = "sftp://user%40example.com@host:22/dumps?pattern=%2A.jsonl"
    a = _source_directory(tmp_path, uri=raw, date=None, pattern=None, recursive=None)
    b = _source_directory(tmp_path, uri=encoded, date=None, pattern=None, recursive=None)
    assert a == b


def test_staging_migrates_legacy_raw_uri_directory(tmp_path: Path) -> None:
    import hashlib
    raw = "sftp://user@example.com@host:22/dumps?pattern=*.jsonl"
    encoded = "sftp://user%40example.com@host:22/dumps?pattern=%2A.jsonl"
    legacy = tmp_path / ("host_22_" + hashlib.sha1(f"{raw}|None|None|None".encode()).hexdigest()[:10])
    legacy.mkdir()
    (legacy / "manifest.json").write_text("{}", encoding="utf-8")
    directory = _source_directory(tmp_path, uri=encoded, date=None, pattern=None, recursive=None)
    assert directory != legacy and directory.is_dir()
    assert not legacy.exists()


def test_resolve_pulls_then_skips(tmp_path: Path, monkeypatch) -> None:
    _patch_sftp(monkeypatch)
    cache = CacheManager(tmp_path, CacheConfig())
    cfg = SftpConfig(verify_checksum=False, skip_unchanged=True)
    creds = SftpCredentials(username="u")
    first = resolve_remote_source("sftp://u@host/dumps?date=2026-12-05", cache=cache, sftp_config=cfg,
                                  credentials=creds)
    assert len(first.local_paths) == 2 and first.pulled == 2 and first.skipped == 0
    assert all(p.exists() for p in first.local_paths)
    second = resolve_remote_source("sftp://u@host/dumps?date=2026-12-05", cache=cache, sftp_config=cfg,
                                   credentials=creds)
    assert second.pulled == 0 and second.skipped == 2
    assert _FakeSftp.instances[-1].downloaded == []


def test_resolve_skips_remote_checksum_for_new_files(tmp_path: Path, monkeypatch) -> None:
    """A 8000-file first pull must not run sha256sum over SSH once per file."""
    _patch_sftp(monkeypatch)
    cache = CacheManager(tmp_path, CacheConfig())
    cfg = SftpConfig(verify_checksum=True, skip_unchanged=True)
    resolve_remote_source("sftp://u@host/dumps", cache=cache, sftp_config=cfg,
                          credentials=SftpCredentials(username="u"))
    assert _FakeSftp.instances[-1].checksum_calls == []
    # Second run: size+mtime match, so still no per-file SSH round trip.
    resolve_remote_source("sftp://u@host/dumps", cache=cache, sftp_config=cfg,
                          credentials=SftpCredentials(username="u"))
    assert _FakeSftp.instances[-1].checksum_calls == []


def test_resolve_batches_cache_index(tmp_path: Path, monkeypatch) -> None:
    _patch_sftp(monkeypatch)
    cache = CacheManager(tmp_path, CacheConfig())
    cfg = SftpConfig(verify_checksum=False)
    resolve_remote_source("sftp://u@host/dumps", cache=cache, sftp_config=cfg,
                          credentials=SftpCredentials(username="u"))
    # A fresh manager (as in a new process) must see the flushed entries.
    reloaded = CacheManager(tmp_path, CacheConfig())
    assert len(reloaded.entries()) == 2


def test_resolve_parallel_downloads(tmp_path: Path, monkeypatch) -> None:
    _patch_sftp(monkeypatch)
    cache = CacheManager(tmp_path, CacheConfig())
    cfg = SftpConfig(verify_checksum=False, max_parallel_downloads=2)
    sel = resolve_remote_source("sftp://u@host/dumps", cache=cache, sftp_config=cfg,
                                credentials=SftpCredentials(username="u"))
    assert sel.pulled == 2 and sel.skipped == 0
    assert sorted(p.name for p in sel.local_paths) == ["a.jsonl", "b.jsonl"]
    assert all(p.exists() for p in sel.local_paths)
    # Every downloaded file is indexed exactly once.
    assert len(CacheManager(tmp_path, CacheConfig()).entries()) == 2


def test_resolve_refuses_direct_pull_larger_than_cache(tmp_path: Path, monkeypatch) -> None:
    """A selection bigger than the cache must fail loudly, not evict files mid-query."""
    _patch_sftp(monkeypatch)
    cache = CacheManager(tmp_path, CacheConfig(max_size_bytes=5, min_free_bytes=0))
    with pytest.raises(CacheError, match="evict files before the query reads them"):
        resolve_remote_source("sftp://u@host/dumps", cache=cache,
                              sftp_config=SftpConfig(verify_checksum=False),
                              credentials=SftpCredentials(username="u"))


def test_remote_stream_uses_bounded_windows_and_deletes_after_release(tmp_path: Path, monkeypatch) -> None:
    _patch_sftp(monkeypatch)
    cache = CacheManager(tmp_path, CacheConfig(stream_window_files=1, stream_window_bytes=10**9))
    released: list[Path] = []
    batches: list[int] = []
    with RemoteFileStream("sftp://u@host/dumps", cache=cache,
                          sftp_config=SftpConfig(verify_checksum=False, max_parallel_downloads=1),
                          credentials=SftpCredentials(username="u"), window_files=1) as stream:
        for batch in stream.batches():
            batches.append(len(batch))
            assert all(p.exists() for p in batch)
            released.extend(batch)
            stream.release(batch)
    assert batches == [1, 1]
    # Raw files downloaded by this stream are removed once the consumer releases them.
    assert not any(p.exists() for p in released)
    assert cache.entries() == []


def test_remote_stream_cancel_cleans_the_current_window(tmp_path: Path, monkeypatch) -> None:
    """Stopping a stream must not leave the partially downloaded window on disk."""
    _patch_sftp(monkeypatch)
    cache = CacheManager(tmp_path, CacheConfig(stream_window_files=2, stream_window_bytes=10**9))
    cancel = threading.Event()
    stream = RemoteFileStream("sftp://u@host/dumps", cache=cache,
                              sftp_config=SftpConfig(verify_checksum=False, max_parallel_downloads=1),
                              credentials=SftpCredentials(username="u"),
                              window_files=2, cancel_event=cancel)
    stream.open()
    original = _FakeSftp.download

    def download(self, remote, local, *, resume=True, expected_size=None):
        out = original(self, remote, local, resume=resume, expected_size=expected_size)
        cancel.set()  # cancel after the first file of the window lands
        return out

    monkeypatch.setattr(_FakeSftp, "download", download)
    with pytest.raises(QueryCancelledError):
        next(iter(stream.batches()))
    stream.close()
    assert not list(tmp_path.rglob("*.jsonl"))
    assert cache.entries() == [], cache.entries()


def test_stage_remote_source_writes_parquet_and_deletes_raw(tmp_path: Path, monkeypatch) -> None:
    _patch_sftp(monkeypatch)
    cache = CacheManager(tmp_path / "cache", CacheConfig())
    staging = tmp_path / "staging"
    selection = resolve_source_uri(
        "sftp://u@host/dumps", cache=cache, staging_dir=str(staging), mode="stage",
        sftp_config=SftpConfig(verify_checksum=False, max_parallel_downloads=1),
        credentials=SftpCredentials(username="u"),
    )
    assert selection.staged == 2 and selection.rows == 2 and selection.pulled == 2
    assert list(staging.rglob("*.parquet"))
    # Raw copies are gone after their Parquet output is committed.
    assert not list((tmp_path / "cache").rglob("*.jsonl"))
    eng = DuckDBEngine()
    try:
        n = eng.query(f"SELECT count(*) FROM read_parquet('{selection.parquet_glob}')").rows[0][0]
    finally:
        eng.close()
    assert n == 2


def test_stage_resumes_without_redownloading(tmp_path: Path, monkeypatch) -> None:
    _patch_sftp(monkeypatch)
    cache = CacheManager(tmp_path / "cache", CacheConfig())
    kwargs = {"cache": cache, "staging_dir": str(tmp_path / "staging"), "mode": "stage",
              "sftp_config": SftpConfig(verify_checksum=False, max_parallel_downloads=1),
              "credentials": SftpCredentials(username="u")}
    first = resolve_source_uri("sftp://u@host/dumps", **kwargs)
    assert first.staged == 2 and first.pulled == 2
    _FakeSftp.instances.clear()
    second = resolve_source_uri("sftp://u@host/dumps", **kwargs)
    assert second.staged == 0 and second.pulled == 0 and second.skipped == 2
    assert _FakeSftp.instances[-1].downloaded == []


def test_engine_resolves_remote_source(engine: DuckDBEngine) -> None:
    engine._remote_resolver = lambda uri: [str(SAMPLE)]
    assert engine.query_json("sftp://u@host/dumps", "SELECT count(*) FROM {source}").rows[0][0] == 3


def test_engine_remote_without_resolver_errors() -> None:
    with DuckDBEngine() as eng, pytest.raises(SourceError):
        eng.query_json("sftp://u@host/dumps", "SELECT count(*) FROM {source}")


# --------------------------------------------------------------------------
# web
# --------------------------------------------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    cfg = load_config()
    cfg.home = str(tmp_path / "home")
    cfg.home_dir.mkdir(parents=True, exist_ok=True)
    cfg.audit.directory = str(tmp_path / "audit")
    cfg.cache.directory = str(tmp_path / "cache")
    cfg.web.auth_enabled = False
    cfg.web.allow_localhost_no_auth = True
    return TestClient(create_app(cfg), client=("127.0.0.1", 50000))


def test_sftp_page(client: TestClient) -> None:
    r = client.get("/sftp")
    assert r.status_code == 200
    assert 'id="sftpForm"' in r.text and "Remote path" in r.text
    assert 'type="password"' in r.text


def test_sftp_connect_requires_host(client: TestClient) -> None:
    """Email-style login in Username must not produce an unparseable URI when Host is blank."""
    r = client.post("/sources/connect", data={
        "kind": "sftp",
        "username": "analyst@example.com",
        "remote_path": "/home/analyst@example.com/data",
    })
    assert r.status_code == 200
    assert "SFTP host is required" in r.text
    assert "username may contain" in r.text


def test_sftp_browse(client: TestClient, monkeypatch) -> None:
    _patch_sftp(monkeypatch)
    r = client.post("/sftp/browse", data={"host": "h", "port": "22", "username": "u", "password": "supersecret",
                                         "remote_path": "/dumps", "pattern": "*.jsonl", "recursive": "true"})
    assert r.status_code == 200
    assert "a.jsonl" in r.text and "b.jsonl" in r.text
    assert "supersecret" not in r.text  # password never rendered


def test_sftp_pull(client: TestClient, monkeypatch) -> None:
    _patch_sftp(monkeypatch)
    r = client.post("/sftp/pull", data={"host": "h", "port": "22", "username": "u", "remote_path": "/dumps",
                                       "recursive": "true"})
    assert r.status_code == 200
    assert "Pulled to local cache" in r.text and "Use as query source" in r.text
    assert "2 files" in r.text


def test_sftp_pull_stage_mode_writes_parquet(client: TestClient, monkeypatch) -> None:
    _patch_sftp(monkeypatch)
    r = client.post("/sftp/pull", data={"host": "h", "port": "22", "username": "u", "remote_path": "/dumps",
                                       "recursive": "true", "mode": "stage"})
    assert r.status_code == 200
    assert "Staged to Parquet" in r.text and "Query directory" in r.text


def test_remote_schema_lists_without_download(client: TestClient, monkeypatch) -> None:
    _patch_sftp(monkeypatch)
    r = client.get("/schema-partial", params={"source": "sftp://u@host/dumps", "compact": "1"})
    assert r.status_code == 200
    assert "remote source" in r.text and "Discover schema" in r.text
    assert _FakeSftp.instances[-1].downloaded == []


def test_remote_scan_lists_without_download(client: TestClient, monkeypatch) -> None:
    _patch_sftp(monkeypatch)
    r = client.get("/scan-partial", params={"source": "sftp://u@host/dumps"})
    assert r.status_code == 200
    assert "a.jsonl" in r.text and "2 files" in r.text
    assert _FakeSftp.instances[-1].downloaded == []


def test_remote_query_auto_streams_a_plain_scan(client: TestClient, monkeypatch) -> None:
    _patch_sftp(monkeypatch)
    r = client.post("/query", data={"sql": "SELECT 1 AS n FROM src", "source": "sftp://u@host/dumps",
                                    "page": "1", "page_size": "10"})
    assert r.status_code == 200
    assert "files streamed" in r.text and "2 rows" in r.text


def test_remote_query_stage_mode_keeps_global_sql(client: TestClient, monkeypatch) -> None:
    _patch_sftp(monkeypatch)
    r = client.post("/query", data={"sql": "SELECT count(*) AS n FROM src", "source": "sftp://u@host/dumps",
                                    "mode": "stage", "page": "1", "page_size": "10"})
    assert r.status_code == 200
    assert "stage" in r.text
    import re
    assert re.search(r"<td[^>]*>\s*2\s*</td>", r.text), "staged COUNT(*) must still be global (2)"


def test_remote_query_forced_stream_on_aggregate_upgrades_to_stage(
        client: TestClient, monkeypatch) -> None:
    """Forcing Stream on a global aggregate must not return per-window counts."""
    _patch_sftp(monkeypatch)
    r = client.post("/query", data={"sql": "SELECT count(*) AS n FROM src",
                                    "source": "sftp://u@host/dumps", "mode": "stream",
                                    "page": "1", "page_size": "10"})
    assert r.status_code == 200
    assert "Stream was switched to Stage" in r.text
    import re
    assert re.search(r"<td[^>]*>\s*2\s*</td>", r.text), "upgraded COUNT(*) must be global (2)"
    assert "streamed" not in r.text


def test_sftp_use_selects_without_connecting(client: TestClient, monkeypatch) -> None:
    _patch_sftp(monkeypatch)
    r = client.post("/sftp/use", data={"host": "h", "port": "22", "username": "u", "remote_path": "/dumps"})
    assert r.status_code == 200
    assert "sftp://u@h:22/dumps" in r.text


def test_source_test_sftp_connects_without_downloading(client: TestClient, monkeypatch) -> None:
    _patch_sftp(monkeypatch)
    r = client.post("/sources/test", data={"kind": "sftp", "host": "h", "port": "22",
                                           "username": "u", "remote_path": "/dumps"})
    assert r.status_code == 200 and "connected" in r.text and "2 file" in r.text
    assert all(not fake.downloaded for fake in _FakeSftp.instances)


def test_staging_manifest_rejects_paths_outside_directory(tmp_path: Path) -> None:
    directory = tmp_path / "stage"
    directory.mkdir()
    (directory / "a.parquet").write_bytes(b"PAR1data")
    outside = tmp_path / "outside.parquet"
    outside.write_bytes(b"PAR1secret")
    assert _entry_valid(directory, {"parquet": "a.parquet"}) is True
    assert _entry_valid(directory, {"parquet": "../outside.parquet"}) is False
    assert _entry_valid(directory, {"parquet": str(outside)}) is False


def test_cancel_unknown_query_is_a_noop(client: TestClient) -> None:
    r = client.post("/query/cancel", data={"run_id": "does-not-exist"})
    assert r.status_code == 200 and r.json()["cancelled"] is False


def test_progress_unknown_run_is_inactive(client: TestClient) -> None:
    r = client.get("/query/progress", params={"run_id": "does-not-exist"})
    assert r.status_code == 200 and r.json() == {"active": False}


def test_sftp_browse_error(client: TestClient, monkeypatch) -> None:
    def boom(**kwargs):
        raise __import__("rakedb.exceptions", fromlist=["SftpError"]).SftpError("cannot connect")
    monkeypatch.setattr("rakedb.sources.sftp.SftpSource", boom)
    r = client.post("/sftp/browse", data={"host": "h", "port": "22", "username": "u", "remote_path": "/dumps"})
    assert "cannot connect" in r.text

