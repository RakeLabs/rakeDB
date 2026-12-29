"""End-to-end SFTP tests against an in-process Paramiko server.

Unlike the mocked transport tests in ``test_sftp.py``, these exercise the real
SSH/SFTP wire protocol: password authentication, strict host-key verification,
recursive listing, resumable download, cache reuse, engine queries via
``sftp://`` and the web browse/pull routes.
"""

from __future__ import annotations

import os
import posixpath
import socket
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import paramiko
import pytest
from fastapi.testclient import TestClient

from rakedb.config import CacheConfig, SftpConfig, load_config
from rakedb.engine import DuckDBEngine
from rakedb.exceptions import SftpAuthenticationError, SftpError
from rakedb.sources.cache import CacheManager
from rakedb.sources.credentials import SftpCredentials
from rakedb.sources.remote import resolve_remote_source
from rakedb.sources.sftp import SftpSource
from rakedb.web.app import create_app

USERNAME = "testuser"
PASSWORD = "testpass"


class _ReadHandle(paramiko.SFTPHandle):
    def __init__(self, handle: Any, file_obj: Any):
        super().__init__(handle)
        self._file = file_obj

    def read(self, offset: int, length: int) -> bytes | int:
        self._file.seek(offset)
        data = self._file.read(length)
        return data if data else paramiko.SFTP_EOF

    def close(self) -> None:
        self._file.close()
        return super().close()


class _FilesystemSftpServer(paramiko.SFTPServerInterface):
    """Read-only SFTP backend rooted at a local directory."""

    def __init__(self, server: paramiko.ServerInterface, root: str = "", **kwargs: Any):
        super().__init__(server, **kwargs)
        self.root = Path(root).resolve()

    def _resolve(self, path: str) -> Path | None:
        clean = posixpath.normpath("/" + path.lstrip("/"))
        parts = [part for part in clean.split("/") if part and part not in (".", "..")]
        target = (self.root / Path(*parts)).resolve()
        if target != self.root and self.root not in target.parents:
            return None
        return target

    def _attrs(self, path: Path) -> paramiko.SFTPAttributes:
        attr = paramiko.SFTPAttributes.from_stat(os.stat(path))
        attr.filename = path.name
        attr.longname = path.name
        return attr

    def list_folder(self, path: str) -> list[paramiko.SFTPAttributes] | int:
        target = self._resolve(path)
        if target is None:
            return paramiko.SFTP_PERMISSION_DENIED
        if not target.exists():
            return paramiko.SFTP_NO_SUCH_FILE
        if not target.is_dir():
            return paramiko.SFTP_NO_SUCH_FILE
        try:
            return [self._attrs(entry) for entry in sorted(target.iterdir(), key=lambda p: p.name)]
        except OSError:
            return paramiko.SFTP_FAILURE

    def stat(self, path: str) -> paramiko.SFTPAttributes | int:
        return self.lstat(path)

    def lstat(self, path: str) -> paramiko.SFTPAttributes | int:
        target = self._resolve(path)
        if target is None:
            return paramiko.SFTP_PERMISSION_DENIED
        try:
            return self._attrs(target)
        except FileNotFoundError:
            return paramiko.SFTP_NO_SUCH_FILE
        except OSError:
            return paramiko.SFTP_FAILURE

    def open(self, path: str, flags: int, attr: paramiko.SFTPAttributes) -> _ReadHandle | int:
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            return paramiko.SFTP_PERMISSION_DENIED
        target = self._resolve(path)
        if target is None:
            return paramiko.SFTP_PERMISSION_DENIED
        try:
            return _ReadHandle(flags, target.open("rb"))
        except FileNotFoundError:
            return paramiko.SFTP_NO_SUCH_FILE
        except OSError:
            return paramiko.SFTP_FAILURE


class _PasswordServer(paramiko.ServerInterface):
    def check_auth_password(self, username: str, password: str) -> int:
        if username == USERNAME and password == PASSWORD:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def get_allowed_auths(self, username: str) -> str:
        return "password"

    def check_channel_request(self, kind: str, chanid: int) -> int:
        if kind == "session":
            return paramiko.OPEN_SUCCEEDED
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED


@dataclass
class _RunningSftpServer:
    host: str
    port: int
    root: Path
    known_hosts: Path
    host_key: paramiko.RSAKey


class _SftpServerThread:
    def __init__(self, root: Path, known_hosts: Path):
        self.root = root
        self.host_key = paramiko.RSAKey.generate(2048)
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self._sock.settimeout(0.2)
        self.host, self.port = self._sock.getsockname()
        self._stop = threading.Event()
        self._transports: list[paramiko.Transport] = []
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        known_hosts.write_text(
            f"[{self.host}]:{self.port} {self.host_key.get_name()} {self.host_key.get_base64()}\n",
            encoding="utf-8",
        )
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._accept_thread.start()

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            worker = threading.Thread(target=self._handle_client, args=(conn,), daemon=True)
            worker.start()
            self._threads.append(worker)

    def _handle_client(self, conn: socket.socket) -> None:
        transport: paramiko.Transport | None = None
        try:
            transport = paramiko.Transport(conn)
            transport.add_server_key(self.host_key)
            transport.set_subsystem_handler("sftp", paramiko.SFTPServer, _FilesystemSftpServer,
                                            root=str(self.root))
            transport.start_server(server=_PasswordServer())
            with self._lock:
                self._transports.append(transport)
            while transport.is_active() and not self._stop.is_set():
                transport.join(timeout=0.2)
        except Exception:  # noqa: BLE001, S110 - client disconnects/aborted handshakes are expected
            pass
        finally:
            if transport is not None:
                transport.close()
            conn.close()

    def stop(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        with self._lock:
            for transport in self._transports:
                try:
                    transport.close()
                except Exception:  # noqa: BLE001, S110 - best-effort shutdown
                    pass
        self._accept_thread.join(timeout=5)
        for worker in self._threads:
            worker.join(timeout=5)


@pytest.fixture(scope="module")
def sftp_server(tmp_path_factory: pytest.TempPathFactory):
    base = tmp_path_factory.mktemp("sftp-e2e")
    root = base / "remote"
    day1 = root / "dumps" / "2026-12-05"
    (day1 / "nested").mkdir(parents=True)
    (root / "dumps" / "2026-12-06").mkdir(parents=True)
    (day1 / "records.jsonl").write_text('{"n": 1}\n{"n": 2}\n', encoding="utf-8")
    (day1 / "nested" / "extra.jsonl").write_text('{"n": 3}\n', encoding="utf-8")
    (root / "dumps" / "2026-12-06" / "records.jsonl").write_text('{"n": 4}\n', encoding="utf-8")
    (root / "dumps" / "notes.txt").write_text("not json", encoding="utf-8")
    known_hosts = base / "known_hosts"
    server = _SftpServerThread(root, known_hosts)
    yield _RunningSftpServer(server.host, server.port, root, known_hosts, server.host_key)
    server.stop()


def _source(server: _RunningSftpServer, **kwargs: Any) -> SftpSource:
    return SftpSource(
        host=server.host,
        port=server.port,
        credentials=kwargs.pop("credentials", SftpCredentials(USERNAME, PASSWORD, use_agent=False)),
        known_hosts_path=str(server.known_hosts),
        strict_host_key_checking=True,
        timeout_seconds=10,
        max_retries=0,
        verify_checksum=True,
        **kwargs,
    )


def test_real_sftp_password_auth_strict_host_key_and_filters(sftp_server: _RunningSftpServer) -> None:
    with _source(sftp_server) as src:
        all_files = src.list_files("/dumps", recursive=True)
        assert {f.name for f in all_files} == {"records.jsonl", "extra.jsonl", "notes.txt"}
        dated = src.list_files("/dumps", recursive=True, date="2026-12-05")
        assert {f.path for f in dated} == {
            "/dumps/2026-12-05/records.jsonl",
            "/dumps/2026-12-05/nested/extra.jsonl",
        }
        jsonl = src.list_files("/dumps", recursive=True, pattern="*.jsonl")
        assert {f.name for f in jsonl} == {"records.jsonl", "extra.jsonl"}
        assert src.read_bytes("/dumps/2026-12-05/records.jsonl").startswith(b'{"n": 1}')


def test_real_sftp_wrong_password_and_host_key_are_rejected(
    sftp_server: _RunningSftpServer, tmp_path: Path
) -> None:
    bad_creds = SftpCredentials(USERNAME, "definitely-wrong", use_agent=False)
    with pytest.raises(SftpAuthenticationError):
        _source(sftp_server, credentials=bad_creds).list_files("/dumps")

    wrong_known_hosts = tmp_path / "wrong_known_hosts"
    wrong_known_hosts.write_text(
        f"[{sftp_server.host}]:{sftp_server.port} ssh-ed25519 "
        "AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n",
        encoding="utf-8",
    )
    with pytest.raises(SftpError):
        SftpSource(
            host=sftp_server.host,
            port=sftp_server.port,
            credentials=SftpCredentials(USERNAME, PASSWORD, use_agent=False),
            known_hosts_path=str(wrong_known_hosts),
            strict_host_key_checking=True,
            timeout_seconds=10,
            max_retries=0,
        ).list_files("/dumps")


def test_real_sftp_pull_cache_engine_and_web(sftp_server: _RunningSftpServer, tmp_path: Path) -> None:
    cache = CacheManager(tmp_path / "cache", CacheConfig(max_size_bytes=10**9, max_age_days=30))
    cfg = SftpConfig(known_hosts_path=str(sftp_server.known_hosts), strict_host_key_checking=True,
                     verify_checksum=True, timeout_seconds=10)
    creds = SftpCredentials(USERNAME, PASSWORD, use_agent=False)
    uri = f"sftp://{USERNAME}@{sftp_server.host}:{sftp_server.port}/dumps?date=2026-12-05&pattern=*.jsonl"

    first = resolve_remote_source(uri, cache=cache, sftp_config=cfg, credentials=creds)
    assert first.pulled == 2 and first.skipped == 0
    assert all(path.is_file() for path in first.local_paths)
    second = resolve_remote_source(uri, cache=cache, sftp_config=cfg, credentials=creds)
    assert second.pulled == 0 and second.skipped == 2

    def resolver(source_uri: str) -> list[str]:
        selection = resolve_remote_source(source_uri, cache=cache, sftp_config=cfg, credentials=creds)
        return [str(path) for path in selection.local_paths]

    with DuckDBEngine(remote_resolver=resolver) as eng:
        result = eng.query_json(uri, "SELECT sum(n) AS total FROM {source}")
    assert result.rows[0][0] == 6

    web_cfg = load_config()
    web_cfg.home = str(tmp_path / "home")
    web_cfg.home_dir.mkdir(parents=True, exist_ok=True)
    web_cfg.audit.directory = str(tmp_path / "audit")
    web_cfg.cache.directory = str(tmp_path / "webcache")
    web_cfg.sftp.known_hosts_path = str(sftp_server.known_hosts)
    web_cfg.sftp.strict_host_key_checking = True
    web_cfg.web.auth_enabled = False
    web_cfg.web.allow_localhost_no_auth = True
    client = TestClient(create_app(web_cfg), client=("127.0.0.1", 50000))
    form = {
        "host": sftp_server.host,
        "port": str(sftp_server.port),
        "username": USERNAME,
        "password": PASSWORD,
        "remote_path": "/dumps",
        "date": "2026-12-05",
        "pattern": "*.jsonl",
        "recursive": "true",
    }
    browse = client.post("/sftp/browse", data=form)
    assert browse.status_code == 200 and "records.jsonl" in browse.text
    assert PASSWORD not in browse.text
    pull = client.post("/sftp/pull", data=form)
    assert pull.status_code == 200 and "Pulled to local cache" in pull.text
    assert PASSWORD not in pull.text
