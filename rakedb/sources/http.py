"""HTTP/URL source adapter.

Supports direct file URLs and HTML directory listings (Apache/nginx autoindex).
Resumable downloads via Range, retries with backoff, size verification, and
unchanged-file detection (ETag / Last-Modified / size). Auth headers come from
environment variables referenced by name; secrets are never stored or logged.
"""

from __future__ import annotations

import base64
import fnmatch
import os
import re
import time
from collections.abc import Collection
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Self
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlparse

import httpx

from ..config import HttpConfig
from ..exceptions import SourceError, SourceNotFoundError
from .base import RemoteFileInfo, SourceAdapter
from .local import is_parquet_file, is_source_file

_LISTING_LINK = re.compile(r'href=["\']([^"\']+)["\']', re.IGNORECASE)
_MAX_RECURSION_DEPTH = 3
# Cap the fallback probe read for servers that reject HEAD and ignore Range.
_SIZE_PROBE_BYTES = 8 * 1024 * 1024


def http_auth_headers(cfg: HttpConfig) -> dict[str, str]:
    """Build auth headers from env-var references. Never logs or returns secrets elsewhere."""
    headers: dict[str, str] = {}
    token = os.environ.get(cfg.token_env) if cfg.token_env else None
    if token:
        headers["Authorization"] = f"Bearer {token}"
        return headers
    username = os.environ.get(cfg.username_env) if cfg.username_env else None
    password = os.environ.get(cfg.password_env) if cfg.password_env else None
    if username is not None and password is not None:
        raw = f"{username}:{password}".encode()
        headers["Authorization"] = "Basic " + base64.b64encode(raw).decode()
    return headers


def is_file_url(url: str) -> bool:
    name = unquote(urlparse(url).path).lower()
    return is_source_file(name) or is_parquet_file(name)


def split_url_options(url: str) -> tuple[str, str | None, str | None, bool | None]:
    """Split rakeDB's own ``?pattern=/&date=/&recursive=`` from an HTTP URL.

    The editor carries listing options in the source URI (the same convention
    as ``sftp://``), but they are rakeDB options, not part of the request the
    remote server should receive: sending ``/api/?pattern=cases.json`` to a
    server that only knows ``/api/cases.json`` just returns 404.
    """
    parsed = urlparse(url)
    if not parsed.query:
        return url, None, None, None
    qs = parse_qs(parsed.query, keep_blank_values=True)

    def first(key: str) -> str | None:
        values = qs.pop(key, None)
        return values[0] if values else None

    pattern = first("pattern")
    date = first("date")
    recursive_raw = first("recursive")
    if pattern is None and date is None and recursive_raw is None:
        return url, None, None, None
    clean = parsed._replace(query=urlencode(qs, doseq=True)).geturl()
    recursive = None
    if recursive_raw is not None:
        recursive = recursive_raw.lower() not in {"0", "false", "no"}
    return clean, pattern, date, recursive


class HttpSource(SourceAdapter):
    def __init__(self, *, timeout_seconds: float = 30.0, max_retries: int = 3,
                 retry_backoff_seconds: float = 1.0, verify_tls: bool = True,
                 headers: dict[str, str] | None = None, max_listing_files: int = 5000,
                 allowed_hosts: Collection[str] | None = None):
        self.timeout = httpx.Timeout(timeout_seconds)
        self.max_retries = max_retries
        self.backoff = retry_backoff_seconds
        self.max_listing_files = max_listing_files
        self._allowed_hosts = {
            str(h).strip().lower().rstrip(".") for h in (allowed_hosts or ()) if str(h).strip()
        }
        self._headers = {"User-Agent": "rakeDB/1.0", "Accept-Encoding": "identity"}
        self._headers.update(headers or {})
        self._client = httpx.Client(timeout=self.timeout, verify=verify_tls, follow_redirects=True,
                                   headers=self._headers,
                                   event_hooks={"request": [self._check_request_host]})

    # ------------------------------------------------------------- lifecycle
    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------- internals
    def _host_allowed(self, url: str) -> bool:
        """True when ``url`` is http(s) and its host is in the optional allowlist."""
        parsed = urlparse(url)
        if parsed.scheme.lower() not in {"http", "https"}:
            return False
        if not self._allowed_hosts:
            return True
        return (parsed.hostname or "").lower().rstrip(".") in self._allowed_hosts

    def _check_request_host(self, request: httpx.Request) -> None:
        """Request hook: enforces the host allowlist on every hop, including redirects."""
        scheme = request.url.scheme.lower()
        if scheme not in {"http", "https"}:
            raise SourceError(f"Unsupported HTTP URL scheme: {scheme}")
        if not self._allowed_hosts:
            return
        host = (request.url.host or "").lower().rstrip(".")
        if host not in self._allowed_hosts:
            raise SourceError(f"Remote host is not allowed: {host}")

    def _retry(self, fn):
        last: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                return fn()
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                last = exc
                status = getattr(getattr(exc, "response", None), "status_code", None)
                retryable = not isinstance(exc, httpx.HTTPStatusError) or (status or 0) >= 500 or status == 429
                if not retryable or attempt >= self.max_retries:
                    raise
                time.sleep(self.backoff * (2 ** attempt))
        raise last  # pragma: no cover

    def _probe(self, url: str) -> tuple[httpx.Headers, int]:
        """HEAD a file, falling back to a bounded ranged GET.

        Some servers/APIs reject HEAD outright (even for URLs a browser GETs
        fine), so ask for one byte instead. The returned int is the number of
        bytes read when the server ignored the Range and no size header exists
        (0 when the body exceeded the probe cap and the real size is unknown).
        """
        def go():
            r = self._client.head(url)
            if r.status_code not in (400, 403, 404, 405, 501):
                r.raise_for_status()
                return r.headers, 0
            with self._client.stream("GET", url, headers={"Range": "bytes=0-0"}) as streamed:
                streamed.raise_for_status()
                read = 0
                for chunk in streamed.iter_bytes():
                    read += len(chunk)
                    if read >= _SIZE_PROBE_BYTES:
                        return streamed.headers, 0
                return streamed.headers, read
        return self._retry(go)

    def _info(self, url: str) -> RemoteFileInfo:
        try:
            headers, probed = self._probe(url)
        except httpx.HTTPError as exc:
            raise SourceNotFoundError(f"Cannot reach {url}: {exc}") from exc
        size = int(headers.get("content-length") or 0)
        content_range = headers.get("content-range") or ""
        if "/" in content_range:
            total = content_range.rsplit("/", 1)[-1].strip()
            if total.isdigit():
                size = int(total)
        if not size:
            size = probed
        mtime = _parse_last_modified(headers.get("last-modified"))
        name = unquote(urlparse(url).path.rsplit("/", 1)[-1]) or urlparse(url).netloc
        return RemoteFileInfo(path=url, name=name, size=size, mtime=mtime)

    def _walk(self, url: str, recursive: bool, pattern: str | None, date: str | None,
              out: list[RemoteFileInfo], seen: set[str], depth: int) -> None:
        if depth > _MAX_RECURSION_DEPTH or len(out) >= self.max_listing_files:
            return
        if is_file_url(url):
            out.append(self._info(url))
            return
        def go():
            r = self._client.get(url)
            r.raise_for_status()
            return r
        try:
            r = self._retry(go)
        except httpx.HTTPStatusError as exc:
            # APIs without a directory index 404 the listing even though a
            # file named by the pattern exists one level down (/api/ +
            # cases.json -> /api/cases.json). Only for plain filenames.
            single = self._try_pattern_file(url, pattern) if exc.response.status_code == 404 else None
            if single is None:
                raise SourceNotFoundError(f"Cannot list {url}: {exc}") from exc
            out.append(single)
            return
        except httpx.HTTPError as exc:
            raise SourceNotFoundError(f"Cannot list {url}: {exc}") from exc
        ctype = (r.headers.get("content-type") or "").lower()
        if "html" not in ctype:
            # Not a listing: treat as a single JSON document.
            out.append(RemoteFileInfo(path=url, name=urlparse(url).path.rsplit("/", 1)[-1] or "document.json",
                                      size=len(r.content), mtime=_parse_last_modified(r.headers.get("last-modified"))))
            return
        base = str(r.url)
        links = sorted(set(_LISTING_LINK.findall(r.text)))
        for href in links:
            if len(out) >= self.max_listing_files:
                return
            if href.startswith(("javascript:", "mailto:", "#", "../", "..")):
                continue
            full = urljoin(base, href).split("#", 1)[0]
            if full in seen or not self._host_allowed(full):
                continue
            seen.add(full)
            name = unquote(urlparse(full).path.rsplit("/", 1)[-1])
            if not name:
                continue
            if href.endswith("/"):
                if recursive:
                    self._walk(full, recursive, pattern, date, out, seen, depth + 1)
                continue
            if pattern and not fnmatch.fnmatch(name, pattern):
                continue
            if date and date not in full:
                continue
            if not (is_source_file(name) or is_parquet_file(name)):
                continue
            try:
                out.append(self._info(full))
            except SourceNotFoundError:
                out.append(RemoteFileInfo(path=full, name=name, size=0, mtime=0))

    def _try_pattern_file(self, url: str, pattern: str | None) -> RemoteFileInfo | None:
        """Resolve ``<dir>/ + pattern`` as one file when there is no listing."""
        if not pattern or not urlparse(url).path.endswith("/"):
            return None
        if any(ch in pattern for ch in "*?[]"):
            return None
        joined = urljoin(url, pattern)
        if joined == url or not self._host_allowed(joined):
            return None
        try:
            return self._info(joined)
        except SourceNotFoundError:
            return None

    # ---------------------------------------------------------------- adapter
    def list_files(self, path: str, *, recursive: bool = True, pattern: str | None = None,
                   date: str | None = None) -> list[RemoteFileInfo]:
        path, url_pattern, url_date, url_recursive = split_url_options(path)
        pattern = pattern or url_pattern
        date = date or url_date
        if url_recursive is not None:
            recursive = url_recursive
        out: list[RemoteFileInfo] = []
        self._walk(path, recursive, pattern, date, out, set(), 0)
        return out

    def read_bytes(self, path: str, *, offset: int = 0, length: int | None = None) -> bytes:
        headers = {}
        if offset or length is not None:
            end = "" if length is None else str(offset + length - 1)
            headers["Range"] = f"bytes={offset}-{end}"
        r = self._retry(lambda: self._client.get(path, headers=headers))
        r.raise_for_status()
        data = r.content
        return data

    def download(self, remote: str, local: Path, *, resume: bool = True) -> Path:
        local = Path(local)
        local.parent.mkdir(parents=True, exist_ok=True)
        part = local.with_suffix(local.suffix + ".part")
        info = self._info(remote)
        total = info.size
        if local.exists() and total and local.stat().st_size == total:
            return local

        last: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                already = part.stat().st_size if (resume and part.exists()) else 0
                if already and total and already > total:
                    part.unlink(missing_ok=True)
                    already = 0
                headers = {"Range": f"bytes={already}-"} if already else {}
                with self._client.stream("GET", remote, headers=headers) as r:
                    r.raise_for_status()
                    if already and r.status_code != 206:
                        already = 0  # server ignored Range
                    mode = "ab" if already else "wb"
                    with part.open(mode) as fh:
                        for chunk in r.iter_raw():
                            fh.write(chunk)
                if total and part.stat().st_size != total:
                    raise httpx.HTTPError(f"size mismatch: {part.stat().st_size} != {total}")
                os.replace(part, local)
                return local
            except (httpx.HTTPError, OSError) as exc:
                last = exc
                if attempt < self.max_retries:
                    time.sleep(self.backoff * (2 ** attempt))
                else:
                    raise
        if last:
            raise last  # pragma: no cover
        return local  # pragma: no cover


def _parse_last_modified(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        return parsedate_to_datetime(value).timestamp()
    except (TypeError, ValueError):
        return 0.0

