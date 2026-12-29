"""SFTP reliability with a mocked Paramiko transport."""

from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from rakedb.exceptions import SftpError
from rakedb.sources.credentials import SftpCredentials, build_sftp_credentials, resolve_password
from rakedb.sources.sftp import SftpSource, parse_sftp_uri


def test_parse_sftp_uri() -> None:
    u = parse_sftp_uri("sftp://alice@example.com:2222/dumps/2026-12-05")
    assert u.host == "example.com" and u.port == 2222 and u.username == "alice" and u.path == "/dumps/2026-12-05"


def test_credentials_not_in_plaintext_config(monkeypatch) -> None:
    monkeypatch.setenv("RAKEDB_SFTP_PASSWORD", "s3cret")
    # explicit env reference, never inline secret
    cred = build_sftp_credentials(username="alice", private_key_path=None, use_agent=False, password_env="RAKEDB_SFTP_PASSWORD")
    assert cred.username == "alice"
    assert cred.password == "s3cret"
    assert "s3cret" not in repr(cred)  # redacted


def test_resolve_password_from_env(monkeypatch) -> None:
    monkeypatch.setenv("RAKEDB_SFTP_PASSWORD", "s3cret")
    assert resolve_password(env_name=None) == "s3cret"
    assert resolve_password(env_name="MY_SFTP_PW", default_envs=()) is None  # name not set


def test_credentials_repr_redacts() -> None:
    cred = SftpCredentials(username="a", password="secret", private_key_passphrase="pp")
    r = repr(cred)
    assert "secret" not in r and "pp" not in r


def _make_sftp_source_with_mock_sftp(mock_sftp) -> SftpSource:
    src = SftpSource(host="example.com", credentials=SftpCredentials(username="a"), max_retries=1)
    src._sftp = mock_sftp
    src._client = MagicMock()
    return src


def test_recursive_listing_and_date(tmp_path: Path) -> None:
    mock = MagicMock()
    # remote tree: /dumps/2026-12-05/a.jsonl, /dumps/2026-12-05/sub/b.jsonl, /dumps/2026-12-06/c.jsonl
    def listdir_attr(path):
        if path == "/dumps":
            d1 = MagicMock(); d1.filename = "2026-12-05"; d1.st_mode = 0o040000; d1.st_size = 0; d1.st_mtime = 0
            d2 = MagicMock(); d2.filename = "2026-12-06"; d2.st_mode = 0o040000; d2.st_size = 0; d2.st_mtime = 0
            return [d1, d2]
        if path == "/dumps/2026-12-05":
            f1 = MagicMock(); f1.filename = "a.jsonl"; f1.st_mode = 0o100000; f1.st_size = 10; f1.st_mtime = 1
            sub = MagicMock(); sub.filename = "sub"; sub.st_mode = 0o040000; sub.st_size = 0; sub.st_mtime = 0
            return [f1, sub]
        if path == "/dumps/2026-12-05/sub":
            f2 = MagicMock(); f2.filename = "b.jsonl"; f2.st_mode = 0o100000; f2.st_size = 10; f2.st_mtime = 1
            return [f2]
        if path == "/dumps/2026-12-06":
            f3 = MagicMock(); f3.filename = "c.jsonl"; f3.st_mode = 0o100000; f3.st_size = 10; f3.st_mtime = 1
            return [f3]
        return []
    mock.listdir_attr.side_effect = listdir_attr
    src = _make_sftp_source_with_mock_sftp(mock)
    all_files = src.list_files("/dumps", recursive=True)
    assert {f.name for f in all_files} == {"a.jsonl", "b.jsonl", "c.jsonl"}
    dated = src.list_files("/dumps", recursive=True, date="2026-12-05")
    assert {f.name for f in dated} == {"a.jsonl", "b.jsonl"}


def test_resumable_download(tmp_path: Path) -> None:
    content = b"hello world" * 100
    remote_path = "/remote/x.jsonl"
    mock = MagicMock()
    stat = MagicMock(); stat.st_size = len(content); stat.st_mtime = 1
    mock.stat.return_value = stat

    def open_remote(path, mode="rb"):
        f = io.BytesIO(content)
        return _CtxFile(f)

    class _CtxFile(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def open_fn(path, mode="rb"):
        return _CtxFile(content)

    mock.open.side_effect = open_fn
    src = _make_sftp_source_with_mock_sftp(mock)
    src._client.exec_command.return_value = (None, io.BytesIO(b""), io.BytesIO(b""))  # no remote sha256sum
    dest = tmp_path / "x.jsonl"
    src.download(remote_path, dest, resume=True)
    assert dest.read_bytes() == content
    assert dest.stat().st_size == len(content)
    assert not (dest.with_suffix(dest.suffix + ".part")).exists()


def test_remote_checksum_rejects_prose() -> None:
    """SFTP-only servers return a message, not a digest; must not be treated as a checksum."""
    import io as _io
    src = _make_sftp_source_with_mock_sftp(MagicMock())
    src._client.exec_command.return_value = (None, _io.BytesIO(b"This service allows sftp connections only.\n"), _io.BytesIO(b""))
    assert src.remote_checksum("/x.jsonl") is None


def test_remote_checksum_accepts_hex() -> None:
    import io as _io
    src = _make_sftp_source_with_mock_sftp(MagicMock())
    digest = "a" * 64
    src._client.exec_command.return_value = (None, _io.BytesIO((digest + "  /x.jsonl\n").encode()), _io.BytesIO(b""))
    assert src.remote_checksum("/x.jsonl") == digest


def test_list_files_retry_uses_reconnected_handle(monkeypatch) -> None:
    """A retry after a transport error must use the new client, not the closed one."""
    src = SftpSource(host="example.com", credentials=SftpCredentials(username="a"),
                     max_retries=1, retry_backoff_seconds=0)
    stale, fresh = MagicMock(), MagicMock()
    stale.listdir_attr.side_effect = OSError("Socket is closed")
    entry = MagicMock()
    entry.filename = "a.jsonl"
    entry.st_mode = 0o100000
    entry.st_size = 10
    entry.st_mtime = 1
    fresh.listdir_attr.return_value = [entry]
    handles = [stale, fresh]

    def fake_connect():
        return handles.pop(0) if handles else fresh

    monkeypatch.setattr(src, "connect", fake_connect)
    monkeypatch.setattr(src, "close", lambda: None)

    files = src.list_files("/dumps")
    assert [f.name for f in files] == ["a.jsonl"]
    assert not handles  # both the original and the reconnected client were used


def test_download_retry_uses_reconnected_handle(monkeypatch, tmp_path: Path) -> None:
    content = b"payload"
    src = SftpSource(host="example.com", credentials=SftpCredentials(username="a"),
                     max_retries=1, retry_backoff_seconds=0)
    stale, fresh = MagicMock(), MagicMock()
    stale.stat.side_effect = OSError("Socket is closed")
    stat = MagicMock()
    stat.st_size = len(content)
    fresh.stat.return_value = stat

    def open_fn(path, mode="rb"):
        class _CtxFile(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return _CtxFile(content)

    fresh.open.side_effect = open_fn
    handles = [stale, fresh]

    def fake_connect():
        return handles.pop(0) if handles else fresh

    monkeypatch.setattr(src, "connect", fake_connect)
    monkeypatch.setattr(src, "close", lambda: None)

    dest = tmp_path / "x.jsonl"
    assert src.download("/remote/x.jsonl", dest) == dest
    assert dest.read_bytes() == content


def test_transport_error_is_wrapped_as_sftp_error() -> None:
    mock = MagicMock()
    mock.listdir_attr.side_effect = OSError("Socket is closed")
    src = _make_sftp_source_with_mock_sftp(mock)
    src.max_retries = 0
    with pytest.raises(SftpError):
        src.list_files("/dumps")

