"""Operational safety: read-only, audit log, no secrets in logs, source unmodified."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from rakedb.audit import AuditLog, _safe_error
from rakedb.config import AuditConfig, load_config
from rakedb.engine import DuckDBEngine
from rakedb.exceptions import ReadOnlyViolationError


def test_source_files_readonly(engine: DuckDBEngine, tmp_path: Path) -> None:
    p = tmp_path / "x.jsonl"
    original = '{"e164":"1"}\n'
    p.write_text(original, encoding="utf-8")
    _ = engine.query_json(str(p), "SELECT * FROM {source}").rows
    # source untouched
    assert p.read_text(encoding="utf-8") == original


def test_audit_log_records_query(tmp_path: Path) -> None:
    audit = AuditLog(AuditConfig(enabled=True, directory=str(tmp_path)), tmp_path)
    audit.record(event="query", sql="SELECT 1", source="x.jsonl", duration_seconds=0.1, row_count=1, status="ok", user="op")
    lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    rec = json.loads(lines[0])
    assert rec["event"] == "query" and rec["user"] == "op" and rec["row_count"] == 1 and rec["sql"] == "SELECT 1"


def test_audit_scrubs_secrets(tmp_path: Path) -> None:
    audit = AuditLog(AuditConfig(enabled=True, directory=str(tmp_path)), tmp_path)
    audit.record(event="pull", source="sftp://h/x", status="error", error="auth failed password=hunter2 token=abc")
    rec = json.loads((tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert "hunter2" not in rec["error"] and "abc" not in rec["error"]


def test_audit_redacts_uri_credentials(tmp_path: Path) -> None:
    audit = AuditLog(AuditConfig(enabled=True, directory=str(tmp_path)), tmp_path)
    audit.record(event="pull", source="sftp://alice:secret@example.com:2222/dumps?token=abc", status="ok")
    rec = json.loads((tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert rec["source"] == "sftp://example.com:2222/dumps"
    assert "secret" not in rec["source"] and "alice" not in rec["source"]


def test_audit_rotation_bounds_log(tmp_path: Path) -> None:
    cfg = AuditConfig(enabled=True, directory=str(tmp_path), max_bytes=200, backup_count=2)
    audit = AuditLog(cfg, tmp_path)
    for i in range(20):
        audit.record(event="query", sql=f"SELECT {i}", status="ok", user="op")
    files = sorted(p.name for p in tmp_path.glob("audit.jsonl*"))
    assert "audit.jsonl" in files
    assert len(files) <= 3  # current + 2 backups
    assert all((tmp_path / name).stat().st_size <= 400 for name in files)
    assert len(audit.tail(5)) <= 5


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_audit_log_file_is_owner_only(tmp_path: Path) -> None:
    audit = AuditLog(AuditConfig(enabled=True, directory=str(tmp_path)), tmp_path)
    audit.record(event="query", sql="SELECT 1", user="op")
    assert (tmp_path / "audit.jsonl").stat().st_mode & 0o777 == 0o600


def test_pragma_settings_are_blocked(engine: DuckDBEngine, tmp_path: Path) -> None:
    for sql in (f"PRAGMA temp_directory='{tmp_path}'", f"PRAGMA profiling_output='{tmp_path}/p.out'"):
        with pytest.raises(ReadOnlyViolationError):
            engine.query(sql)
    # A read-only PRAGMA is still allowed.
    assert engine.query("PRAGMA version").rows


def test_safe_error_scrubs() -> None:
    assert "secret" not in _safe_error("password=secret").lower() or "***" in _safe_error("password=secret")


def test_config_rejects_plaintext_secrets(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text("sftp:\n  host: example.com\n  password: hunter2\n", encoding="utf-8")
    from rakedb.exceptions import ConfigError
    with pytest.raises(ConfigError):
        load_config(str(cfg))


def test_readonly_blocks_writes(engine: DuckDBEngine) -> None:
    with pytest.raises(ReadOnlyViolationError):
        engine.query("CREATE TABLE t(i int)")
