"""Append-only audit log of queries: timestamp, user, sql, source files, duration, status.

One JSON object per line. Credentials are never written. Optional PII masking
applied to query text.
"""

from __future__ import annotations

import getpass
import json
import os
import socket
import threading
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from .config import AuditConfig

_lock = threading.Lock()

# Events that make up the query history shown in the web UI. Clearing history
# prunes these only; operational audit events (saves, pulls, deletes, exports)
# are kept so the audit trail stays meaningful.
HISTORY_EVENTS = frozenset({"query", "query_stream", "query_per_file"})


def history_event_key(record: dict) -> str:
    """Stable key for a history entry (legacy records may lack ``event_id``)."""
    event_id = str(record.get("event_id") or "")
    if event_id:
        return event_id
    import hashlib
    canonical = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "legacy-" + hashlib.sha1(canonical.encode("utf-8")).hexdigest()


@dataclass
class AuditRecord:
    event_id: str
    timestamp_iso: str
    timestamp_unix: float
    event: str  # "query" | "export" | "convert" | "pull" | "find" | "investigate" ...
    user: str
    host: str
    sql: str | None = None
    source_files: list[str] = field(default_factory=list)
    source: str | None = None
    duration_seconds: float | None = None
    row_count: int | None = None
    status: str = "ok"  # ok | error | cancelled
    error: str | None = None
    params: list | None = None
    extra: dict = field(default_factory=dict)


def current_user() -> str:
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001 - platform-specific lookup may fail in containers
        return os.environ.get("USER") or os.environ.get("USERNAME") or "unknown"


def current_host() -> str:
    try:
        return socket.gethostname()
    except Exception:  # noqa: BLE001 - host name is informational only
        return "unknown"


def redact_uri(uri: str | None) -> str | None:
    """Strip userinfo (user:password@) and query strings from a URI before logging."""
    if not uri:
        return uri
    if "://" not in uri:
        return uri
    try:
        parsed = urlparse(uri)
    except ValueError:
        return uri
    if not parsed.scheme or not parsed.netloc:
        return uri
    host = parsed.hostname or ""
    try:
        port = parsed.port
    except ValueError:
        port = None
    netloc = f"{host}:{port}" if port else host
    return f"{parsed.scheme}://{netloc}{parsed.path}"


class AuditLog:
    """Writes append-only JSONL audit records."""

    def __init__(self, config: AuditConfig, directory: Path | None = None):
        self.config = config
        self.directory = Path(directory) if directory else Path(config.directory or ".")
        self.directory.mkdir(parents=True, exist_ok=True)
        self._path = self.directory / "audit.jsonl"

    @property
    def path(self) -> Path:
        return self._path

    def _rotate(self) -> None:
        """Rotate audit.jsonl when it exceeds the configured size."""
        max_bytes = int(self.config.max_bytes or 0)
        if max_bytes <= 0:
            return
        try:
            if self._path.stat().st_size < max_bytes:
                return
        except OSError:
            return
        backups = max(0, int(self.config.backup_count))
        if backups == 0:
            try:
                self._path.unlink(missing_ok=True)
            except OSError:
                pass
            return
        name = self._path.name
        oldest = self._path.with_name(f"{name}.{backups}")
        try:
            oldest.unlink(missing_ok=True)
        except OSError:
            pass
        for index in range(backups - 1, 0, -1):
            src = self._path.with_name(f"{name}.{index}")
            dst = self._path.with_name(f"{name}.{index + 1}")
            try:
                if src.exists():
                    src.replace(dst)
            except OSError:
                pass
        try:
            if self._path.exists():
                self._path.replace(self._path.with_name(f"{name}.1"))
        except OSError:
            pass

    def _mask_text(self, text: str | None) -> str | None:
        if not text or not self.config.mask_pii_in_logs:
            return text
        from .config import PiiConfig
        from .pii import PiiMasker
        return PiiMasker(PiiConfig(enabled=True)).mask_text(text)

    def record(self, *, event: str, sql: str | None = None, source_files: list[str] | None = None,
               source: str | None = None, duration_seconds: float | None = None, row_count: int | None = None,
               status: str = "ok", error: str | None = None, params: list | None = None,
               user: str | None = None, extra: dict | None = None) -> AuditRecord:
        if not self.config.enabled:
            return AuditRecord(event_id="", timestamp_iso="", timestamp_unix=0.0, event=event, user="", host=current_host())
        rec = AuditRecord(
            event_id=uuid.uuid4().hex,
            timestamp_iso=time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + "Z",
            timestamp_unix=time.time(),
            event=event,
            user=user or current_user(),
            host=current_host(),
            sql=self._mask_text(sql) if self.config.log_sql else None,
            source_files=source_files or [],
            source=redact_uri(source),
            duration_seconds=duration_seconds,
            row_count=row_count,
            status=status,
            error=_safe_error(self._mask_text(error)),
            params=params,
            extra=extra or {},
        )
        line = json.dumps(asdict(rec), default=str, ensure_ascii=False)
        with _lock:
            self._rotate()
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            try:
                os.chmod(self._path, 0o600)
            except OSError:  # pragma: no cover - Windows/filesystem dependent
                pass
        return rec

    def prune_history(self, *, before: float) -> int:
        """Remove query-history entries older than ``before`` (unix time).

        Only :data:`HISTORY_EVENTS` are removed; every other audit event is
        kept. The file is rewritten atomically and the returned count is the
        number of entries removed (callers should record their own
        ``history_clear`` event afterwards).
        """
        if not self._path.is_file():
            return 0
        removed = 0
        kept: list[str] = []
        with _lock:
            try:
                lines = self._path.read_text(encoding="utf-8").splitlines()
            except OSError:
                return 0
            for line in lines:
                try:
                    rec = json.loads(line)
                    old = float(rec.get("timestamp_unix") or 0) < before
                except (json.JSONDecodeError, TypeError, ValueError):
                    kept.append(line)
                    continue
                if rec.get("event") in HISTORY_EVENTS and old:
                    removed += 1
                    continue
                kept.append(line)
            if removed:
                tmp = self._path.with_name(self._path.name + ".tmp")
                tmp.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
                os.replace(tmp, self._path)
        return removed

    def delete_history(self, event_ids: set[str]) -> int:
        """Delete specific query-history entries by id (other events are kept)."""
        ids = {str(value) for value in event_ids if value}
        if not ids or not self._path.is_file():
            return 0
        removed = 0
        kept: list[str] = []
        with _lock:
            try:
                lines = self._path.read_text(encoding="utf-8").splitlines()
            except OSError:
                return 0
            for line in lines:
                try:
                    rec = json.loads(line)
                except (json.JSONDecodeError, TypeError, ValueError):
                    kept.append(line)
                    continue
                if rec.get("event") in HISTORY_EVENTS and history_event_key(rec) in ids:
                    removed += 1
                    continue
                kept.append(line)
            if removed:
                tmp = self._path.with_name(self._path.name + ".tmp")
                tmp.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
                os.replace(tmp, self._path)
        return removed

    def clear_history(self) -> int:
        """Remove every query-history entry while keeping other audit events."""
        return self.prune_history(before=float("inf"))

    def tail(self, n: int = 100) -> list[dict]:
        if not self._path.is_file() or n <= 0:
            return []
        out: deque[dict] = deque(maxlen=n)
        try:
            with self._path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        except OSError:
            return []
        return list(out)


def _safe_error(error: str | None) -> str | None:
    if not error:
        return None
    # Never leak connection secrets in audit logs.
    import re
    scrubbed = re.sub(r"(?i)(password|passphrase|token|secret|private_key)\s*[=:]\s*\S+", r"\1=***", error)
    return scrubbed[:2000]
