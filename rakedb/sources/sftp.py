"""SFTP source adapter (Paramiko).

Reliability:
* SSH key + password authentication; secrets never logged; credentials never in config files.
* Recursive directory browsing + date-based selection.
* Resumable downloads (`.part` + atomic rename), retries with exponential backoff.
* File integrity checks (size match; remote `sha256sum` when available).
* Avoids re-downloading unchanged files (remote size+mtime match) — see CacheManager.

Supports ``sftp://[user@]host[:port]/path`` URIs. Source files are read-only.
"""

from __future__ import annotations

import fnmatch
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Self
from urllib.parse import unquote, urlparse

import paramiko

from ..exceptions import SftpAuthenticationError, SftpError, SourceNotFoundError
from .base import RemoteFileInfo, SourceAdapter
from .credentials import SftpCredentials

logger = logging.getLogger("rakedb.sftp")

_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


@dataclass
class SftpUri:
    host: str
    port: int
    username: str | None
    path: str

    @classmethod
    def parse(cls, uri: str) -> SftpUri:
        if uri.startswith("sftp://"):
            u = urlparse(uri)
            username = unquote(u.username) if u.username else None
            host = u.hostname
            if not host and username and "@" in username:
                domain = username.rsplit("@", 1)[1].strip()
                if "." in domain:
                    host = domain
            if not host:
                raise SftpError(
                    f"SFTP URI is missing a host: {uri!r}. Enter the host separately; "
                    f"the username may contain '@'."
                )
            return cls(host=host, port=u.port or 22, username=username, path=unquote(u.path) or "/")
        # bare host:path
        raise SftpError(f"Not an sftp:// URI: {uri!r}")


def parse_sftp_uri(uri: str) -> SftpUri:
    return SftpUri.parse(uri)


class SftpSource(SourceAdapter):
    def __init__(self, *, host: str, credentials: SftpCredentials, port: int = 22,
                 timeout_seconds: float = 30.0, known_hosts_path: str | None = None,
                 strict_host_key_checking: bool = True, max_retries: int = 4, retry_backoff_seconds: float = 1.0,
                 verify_checksum: bool = True):
        self.host = host
        self.port = port
        self.credentials = credentials
        self.timeout_seconds = timeout_seconds
        self.known_hosts_path = known_hosts_path
        self.strict_host_key_checking = strict_host_key_checking
        self.max_retries = max_retries
        self.retry_backoff_seconds = retry_backoff_seconds
        self.verify_checksum = verify_checksum
        self._client: paramiko.SSHClient | None = None
        self._sftp: paramiko.SFTPClient | None = None

    # ------------------------------------------------------------- connection
    def connect(self) -> paramiko.SFTPClient:
        if self._sftp is not None:
            return self._sftp
        client = paramiko.SSHClient()
        if self.strict_host_key_checking:
            client.load_system_host_keys()
            if self.known_hosts_path and Path(self.known_hosts_path).is_file():
                client.load_host_keys(self.known_hosts_path)
            client.set_missing_host_key_policy(paramiko.RejectPolicy())
        else:
            # Convenient but insecure; documented. MITM possible.
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        cred = self.credentials
        kwargs: dict = {
            "hostname": self.host, "port": self.port, "username": cred.username,
            "timeout": self.timeout_seconds, "allow_agent": cred.use_agent, "look_for_keys": cred.use_agent,
        }
        if cred.private_key_path:
            try:
                kwargs["pkey"] = _load_private_key(cred)
            except SftpAuthenticationError:
                # A password can still be used if the key is unreadable/misconfigured.
                if not cred.password:
                    raise
        if cred.password:
            kwargs["password"] = cred.password
        try:
            client.connect(**kwargs)
        except paramiko.AuthenticationException as exc:
            raise SftpAuthenticationError(
                f"SFTP authentication failed for user {cred.username!r} on {self.host}. "
                f"Check SSH key/password; secrets are not logged."
            ) from exc
        except paramiko.SSHException as exc:
            detail = _scrub(str(exc))
            if "no authentication methods" in detail.lower():
                detail += (". No password, key or SSH agent was available. Edit the saved "
                           "connection and save a password (kept in the OS keyring), or configure "
                           "an SSH key/agent or RAKEDB_SFTP_PASSWORD.")
            raise SftpError(f"SFTP SSH error connecting to {self.host}: {detail}") from exc
        except OSError as exc:
            raise SftpError(f"Cannot reach SFTP host {self.host}:{self.port}: {exc}") from exc
        self._client = client
        try:
            self._sftp = client.open_sftp()
        except paramiko.SSHException as exc:
            raise SftpError(f"Could not open SFTP session: {exc}") from exc
        return self._sftp

    def close(self) -> None:
        if self._sftp is not None:
            try:
                self._sftp.close()
            except Exception:  # noqa: BLE001, S110 - close is best-effort
                pass
            self._sftp = None
        if self._client is not None:
            try:
                self._client.close()
            except Exception:  # noqa: BLE001, S110 - close is best-effort
                pass
            self._client = None

    def __enter__(self) -> Self:
        self.connect()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --------------------------------------------------------------- retries
    def _with_retries(self, fn, *args, **kwargs):
        last: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                return fn(*args, **kwargs)
            except (SftpError, OSError, paramiko.SSHException) as exc:
                last = exc
                # auth errors are not retryable
                if isinstance(exc, SftpAuthenticationError):
                    raise
                if attempt < self.max_retries:
                    time.sleep(self.retry_backoff_seconds * (2 ** attempt))
                    # reconnect on transport issues
                    try:
                        self.close()
                        self.connect()
                    except Exception:  # noqa: BLE001, S110 - retry loop keeps last error
                        pass
                else:
                    if isinstance(exc, SftpError):
                        raise
                    raise SftpError(f"SFTP operation failed: {exc}") from exc
        if last:
            raise last  # pragma: no cover

    # ------------------------------------------------------------------ list
    def list_files(self, path: str, *, recursive: bool = True, pattern: str | None = None,
                   date: str | None = None) -> list[RemoteFileInfo]:
        remote = path.rstrip("/") or "/"
        out: list[RemoteFileInfo] = []

        def walk() -> None:
            # Resolve the handle on every attempt: after a transport error the
            # retry reconnects, so the previous (closed) SFTPClient must not be
            # reused or the retry fails with "Socket is closed".
            self._walk(self.connect(), remote, recursive, pattern, date, out)

        self._with_retries(walk)
        # A failed attempt may have appended a partial listing; keep one entry
        # per remote path so a retry cannot duplicate or double-download files.
        unique = {f.path: f for f in out}
        return sorted(unique.values(), key=lambda f: f.path)

    def _walk(self, sftp: paramiko.SFTPClient, remote: str, recursive: bool, pattern: str | None,
              date: str | None, out: list[RemoteFileInfo]) -> None:
        try:
            entries = sftp.listdir_attr(remote)
        except FileNotFoundError as exc:
            raise SourceNotFoundError(f"Remote path not found: {remote}") from exc
        except PermissionError as exc:
            raise SftpError(f"Permission denied reading remote path: {remote}") from exc
        for entry in entries:
            name = entry.filename
            if name in (".", ".."):
                continue
            full = remote.rstrip("/") + "/" + name
            is_dir = _is_dir(entry)
            if is_dir:
                if recursive:
                    self._walk(sftp, full, recursive, pattern, date, out)
                continue
            if pattern and not fnmatch.fnmatch(name, pattern):
                continue
            if date and not _matches_date(full, name, date):
                continue
            out.append(RemoteFileInfo(path=full, name=name, size=entry.st_size or 0,
                                      mtime=float(entry.st_mtime or 0), is_dir=False))

    # ------------------------------------------------------------------ read
    def read_bytes(self, path: str, *, offset: int = 0, length: int | None = None) -> bytes:
        sftp = self.connect()
        def _read() -> bytes:
            with sftp.open(path, "rb") as fh:
                if offset:
                    fh.seek(offset)
                return fh.read(length) if length is not None else fh.read()
        return self._with_retries(_read)

    def remote_size(self, path: str) -> int:
        sftp = self.connect()
        return int(self._with_retries(sftp.stat, path).st_size or 0)

    def remote_mtime(self, path: str) -> float:
        sftp = self.connect()
        return float(self._with_retries(sftp.stat, path).st_mtime or 0.0)

    def remote_checksum(self, path: str) -> str | None:
        """Try `sha256sum` over SSH; return None if unavailable. Never logs secrets."""
        if not self._client:
            return None
        try:
            _, stdout, _ = self._client.exec_command(f"sha256sum {_shell_quote(path)}", timeout=self.timeout_seconds)
            out = stdout.read().decode("utf-8", errors="replace").strip()
            if out:
                candidate = out.split()[0].lower()
                # Only accept a real hex digest; sftp-only servers may return prose.
                if re.fullmatch(r"[0-9a-f]{32,128}", candidate):
                    return candidate
        except Exception:  # noqa: BLE001 - remote checksum is optional
            return None
        return None

    # -------------------------------------------------------------- download
    def download(self, remote: str, local: Path, *, resume: bool = True,
                 expected_size: int | None = None) -> Path:
        """Download ``remote`` to ``local`` (atomic, resumable).

        ``expected_size`` comes from the directory listing. Passing it avoids a
        second SFTP ``stat`` round trip per file, which is a large cost when a
        selection contains thousands of small files.
        """
        local = Path(local)
        local.parent.mkdir(parents=True, exist_ok=True)

        def once() -> Path:
            # Like list_files: fetch a fresh client per attempt so a reconnect
            # after a transient transport failure is actually used.
            return self._download_once(self.connect(), remote, local, resume,
                                       expected_size=expected_size)

        return self._with_retries(once)

    def _download_once(self, sftp: paramiko.SFTPClient, remote: str, local: Path,
                       resume: bool, *, expected_size: int | None = None) -> Path:
        if expected_size is None:
            try:
                remote_size = int(sftp.stat(remote).st_size or 0)
            except FileNotFoundError as exc:
                raise SourceNotFoundError(f"Remote file not found: {remote}") from exc
        else:
            remote_size = max(0, int(expected_size))

        part = local.with_suffix(local.suffix + ".part")
        already = 0
        if resume and part.exists():
            already = part.stat().st_size
            if already > remote_size:
                already = 0
                part.unlink(missing_ok=True)

        # If final file already complete + unchanged, skip. Zero-byte files are
        # valid and must not be re-downloaded forever.
        if local.exists() and local.stat().st_size == remote_size:
            return local

        mode = "ab" if already > 0 else "wb"
        with sftp.open(remote, "rb") as rfh, part.open(mode) as out:
            if already > 0:
                rfh.seek(already)
            while True:
                block = rfh.read(1 << 20)
                if not block:
                    break
                out.write(block)

        # integrity: size match
        final_size = part.stat().st_size
        if final_size != remote_size:
            raise SftpError(
                f"Integrity check failed for {remote}: downloaded {final_size} bytes, expected {remote_size}. "
                f"Will retry/resume."
            )
        if self.verify_checksum:
            remote_sum = self.remote_checksum(remote)
            if remote_sum:
                from .cache import sha256_file
                local_sum = sha256_file(part)
                if local_sum != remote_sum:
                    raise SftpError(f"Checksum mismatch for {remote}: local {local_sum} != remote {remote_sum}.")
        os.replace(part, local)
        return local

    # ------------------------------------------------------------------ pull
    def pull(self, remote_path: str, local_dir: Path, *, recursive: bool = True, pattern: str | None = None,
             date: str | None = None, resume: bool = True) -> list[Path]:
        files = self.list_files(remote_path, recursive=recursive, pattern=pattern, date=date)
        pulled: list[Path] = []
        for info in files:
            rel = info.path[len(remote_path.rstrip('/')):].lstrip('/') if info.path.startswith(remote_path.rstrip('/')) else info.name
            dest = Path(local_dir) / rel
            if self.verify_checksum:
                self.remote_checksum(info.path)
            pulled.append(self.download(info.path, dest, resume=resume))
        return pulled


def _load_private_key(cred) -> paramiko.PKey:
    """Load an RSA/Ed25519/ECDSA private key. Never logs key material."""
    last: Exception | None = None
    for key_cls in (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey):
        try:
            return key_cls.from_private_key_file(cred.private_key_path, password=cred.private_key_passphrase)
        except paramiko.ssh_exception.SSHException as exc:
            last = exc
            continue
        except OSError as exc:
            last = exc
            break
    raise SftpAuthenticationError(
        f"Could not load SSH private key from {cred.private_key_path!r}. "
        f"Check the path, key type, and passphrase. (No key material is logged.)"
    ) from last


def _is_dir(entry: paramiko.SFTPAttributes) -> bool:
    return bool(entry.st_mode and (entry.st_mode & 0o170000) == 0o040000)


def _matches_date(full: str, name: str, date: str) -> bool:
    return date in full or date in name or _sftp_date_match(name, date)


def _shell_quote(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


def _scrub(msg: str) -> str:
    # remove anything that looks like a password/key material
    msg = re.sub(r"(?i)(password|passphrase)\s*[=:]\s*\S+", r"\1=***", msg)
    return msg


def is_json_file(name: str) -> bool:
    from .local import is_json_file as _is_json_file
    return _is_json_file(name)


def _sftp_date_match(name: str, date: str) -> bool:
    m = _DATE_RE.search(name)
    return bool(m and date == m.group(1))

