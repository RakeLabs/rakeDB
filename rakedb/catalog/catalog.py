"""SQLite-backed catalog. Lightweight; no extra services."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from ..exceptions import CatalogError

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL DEFAULT 'local',
    path TEXT NOT NULL,
    name TEXT NOT NULL,
    size INTEGER,
    mtime REAL,
    sha256 TEXT,
    format TEXT,
    row_count INTEGER,
    schema_json TEXT,
    origin TEXT,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    UNIQUE(source, path)
);
CREATE TABLE IF NOT EXISTS schemas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_path TEXT NOT NULL,
    schema_json TEXT NOT NULL,
    discovered_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS partitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    parquet_path TEXT NOT NULL,
    source_path TEXT NOT NULL,
    partition_json TEXT,
    row_count INTEGER,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS conversions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_path TEXT NOT NULL,
    output_path TEXT NOT NULL,
    status TEXT NOT NULL,           -- queued | running | done | failed
    started_at REAL,
    finished_at REAL,
    error TEXT,
    rows_in INTEGER,
    rows_out INTEGER,
    partitioned INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_files_path ON files(path);
CREATE INDEX IF NOT EXISTS idx_conversions_source ON conversions(source_path);
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,               -- local | sftp | http
    config_json TEXT NOT NULL,        -- NON-SECRET fields only
    description TEXT,
    created_at REAL NOT NULL,
    last_used REAL
);
CREATE TABLE IF NOT EXISTS saved_queries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    sql TEXT NOT NULL,
    folder TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(name, folder)
);
CREATE INDEX IF NOT EXISTS idx_saved_queries_folder ON saved_queries(folder);
"""


@dataclass
class FileRecord:
    source: str
    path: str
    name: str
    size: int | None = None
    mtime: float | None = None
    sha256: str | None = None
    format: str | None = None
    row_count: int | None = None
    schema_json: dict | None = None
    origin: str | None = None


@dataclass
class PartitionRecord:
    parquet_path: str
    source_path: str
    partition: dict
    row_count: int | None


@dataclass
class SavedSource:
    name: str
    kind: str  # local | sftp | http
    config: dict
    description: str | None = None
    id: int | None = None
    created_at: float | None = None
    last_used: float | None = None

    @property
    def location(self) -> str:
        c = self.config
        if self.kind == "local":
            path = str(c.get("path", ""))
            options = {k: str(c[k]) for k in ("date", "pattern") if c.get(k)}
            if options:
                from urllib.parse import urlencode
                path += f"?{urlencode(options)}"
            return path
        if self.kind == "sftp":
            user = f"{c.get('username')}@" if c.get("username") else ""
            return f"sftp://{user}{c.get('host', '')}:{c.get('port', 22)}{c.get('remote_path', '/')}"
        if self.kind == "http":
            return str(c.get("url", ""))
        return ""


@dataclass
class ConversionRecord:
    source_path: str
    output_path: str
    status: str
    started_at: float | None = None
    finished_at: float | None = None
    error: str | None = None
    rows_in: int | None = None
    rows_out: int | None = None
    partitioned: bool = False
    id: int | None = None


@dataclass
class SavedQuery:
    """A named SQL snippet kept in the catalog (folders + tags, not secret)."""

    name: str
    sql: str
    folder: str = ""
    tags: str = ""
    id: int | None = None
    created_at: float | None = None
    updated_at: float | None = None

    @property
    def tag_list(self) -> list[str]:
        return [t.strip() for t in (self.tags or "").split(",") if t.strip()]


class Catalog:
    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        try:
            self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            # WAL + a busy timeout keep concurrent web requests and the
            # converter from failing with "database is locked".
            for pragma in ("PRAGMA journal_mode=WAL", "PRAGMA busy_timeout=5000",
                           "PRAGMA synchronous=NORMAL"):
                try:
                    self._conn.execute(pragma)
                except sqlite3.Error:
                    pass  # e.g. a filesystem without WAL support: keep the default
            self._conn.executescript(SCHEMA_SQL)
            self._conn.commit()
            try:
                os.chmod(self.db_path, 0o600)
            except OSError:  # pragma: no cover - Windows/filesystem dependent
                pass
        except sqlite3.Error as exc:
            raise CatalogError(f"Failed to open catalog at {self.db_path}: {exc}") from exc

    # ----------------------------------------------------------------- files
    def upsert_file(self, rec: FileRecord) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """INSERT INTO files (source, path, name, size, mtime, sha256, format, row_count, schema_json, origin, first_seen, last_seen)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(source, path) DO UPDATE SET
                       name=excluded.name, size=excluded.size, mtime=excluded.mtime, sha256=excluded.sha256,
                       format=excluded.format, row_count=COALESCE(excluded.row_count, files.row_count),
                       schema_json=COALESCE(excluded.schema_json, files.schema_json), origin=excluded.origin,
                       last_seen=excluded.last_seen""",
                (rec.source, rec.path, rec.name, rec.size, rec.mtime, rec.sha256, rec.format, rec.row_count,
                 json.dumps(rec.schema_json) if rec.schema_json is not None else None, rec.origin, now, now),
            )
            self._conn.commit()

    def list_files(self, *, source: str | None = None, limit: int = 1000) -> list[dict]:
        sql = "SELECT * FROM files"
        params: list = []
        if source:
            sql += " WHERE source=?"
            params.append(source)
        sql += " ORDER BY last_seen DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def get_file(self, source: str, path: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM files WHERE source=? AND path=?", (source, path)).fetchone()
            return dict(row) if row else None

    # -------------------------------------------------------------- schemas
    def record_schema(self, source_path: str, schema: dict) -> None:
        with self._lock:
            self._conn.execute("INSERT INTO schemas (source_path, schema_json, discovered_at) VALUES (?,?,?)",
                               (source_path, json.dumps(schema), time.time()))
            self._conn.commit()

    def latest_schema(self, source_path: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT schema_json FROM schemas WHERE source_path=? ORDER BY discovered_at DESC LIMIT 1",
                                     (source_path,)).fetchone()
            return json.loads(row["schema_json"]) if row else None

    # ----------------------------------------------------------- partitions
    def record_partition(self, rec: PartitionRecord) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO partitions (parquet_path, source_path, partition_json, row_count, created_at) VALUES (?,?,?,?,?)",
                (rec.parquet_path, rec.source_path, json.dumps(rec.partition), rec.row_count, time.time()))
            self._conn.commit()

    def list_partitions(self, source_path: str | None = None) -> list[dict]:
        sql = "SELECT * FROM partitions"
        params: list = []
        if source_path:
            sql += " WHERE source_path=?"
            params.append(source_path)
        sql += " ORDER BY created_at DESC"
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    # ---------------------------------------------------------- conversions
    def start_conversion(self, source_path: str, output_path: str, *, partitioned: bool = True) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO conversions (source_path, output_path, status, started_at, partitioned) VALUES (?,?,?,?,?)",
                (source_path, output_path, "running", time.time(), 1 if partitioned else 0))
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def finish_conversion(self, conv_id: int, *, status: str, rows_in: int | None = None, rows_out: int | None = None,
                          error: str | None = None) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE conversions SET status=?, finished_at=?, rows_in=?, rows_out=?, error=? WHERE id=?",
                (status, time.time(), rows_in, rows_out, (error or None) and error[:2000], conv_id))
            self._conn.commit()

    def list_conversions(self, *, source_path: str | None = None, status: str | None = None) -> list[dict]:
        sql = "SELECT * FROM conversions"
        clauses, params = [], []
        if source_path:
            clauses.append("source_path=?")
            params.append(source_path)
        if status:
            clauses.append("status=?")
            params.append(status)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY started_at DESC"
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    # ------------------------------------------------------- saved sources
    def save_source(self, rec: SavedSource) -> int:
        """Insert or update a saved source (non-secret config only).

        With ``rec.id`` set, the existing row is updated in place (including its
        name); otherwise the row is upserted by name.
        """
        with self._lock:
            if rec.id is not None:
                row = self._conn.execute("SELECT id FROM sources WHERE id=?", (rec.id,)).fetchone()
                if row:
                    clash = self._conn.execute(
                        "SELECT id FROM sources WHERE name=? AND id<>?", (rec.name, rec.id)).fetchone()
                    if clash:
                        raise CatalogError(f"A saved source named {rec.name!r} already exists.")
                    self._conn.execute(
                        "UPDATE sources SET name=?, kind=?, config_json=?, description=? WHERE id=?",
                        (rec.name, rec.kind, json.dumps(rec.config), rec.description, rec.id))
                    self._conn.commit()
                    return int(rec.id)
            existing = self._conn.execute("SELECT id FROM sources WHERE name=?", (rec.name,)).fetchone()
            if existing:
                self._conn.execute(
                    "UPDATE sources SET kind=?, config_json=?, description=? WHERE id=?",
                    (rec.kind, json.dumps(rec.config), rec.description, existing["id"]))
                self._conn.commit()
                return int(existing["id"])
            cur = self._conn.execute(
                "INSERT INTO sources (name, kind, config_json, description, created_at) VALUES (?,?,?,?,?)",
                (rec.name, rec.kind, json.dumps(rec.config), rec.description, time.time()))
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def list_sources(self) -> list[SavedSource]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM sources ORDER BY name").fetchall()
        return [
            SavedSource(name=r["name"], kind=r["kind"], config=json.loads(r["config_json"]),
                        description=r["description"], id=r["id"], created_at=r["created_at"],
                        last_used=r["last_used"])
            for r in rows
        ]

    def get_source(self, source_id: int) -> SavedSource | None:
        with self._lock:
            r = self._conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
        if not r:
            return None
        return SavedSource(name=r["name"], kind=r["kind"], config=json.loads(r["config_json"]),
                           description=r["description"], id=r["id"], created_at=r["created_at"],
                           last_used=r["last_used"])

    def delete_source(self, source_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM sources WHERE id=?", (source_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def touch_source(self, source_id: int) -> None:
        with self._lock:
            self._conn.execute("UPDATE sources SET last_used=? WHERE id=?", (time.time(), source_id))
            self._conn.commit()

    # ------------------------------------------------------- saved queries
    def save_query(self, rec: SavedQuery) -> int:
        """Insert or update a saved query. Same name+folder overwrites (keeps id)."""
        now = time.time()
        with self._lock:
            if rec.id is not None:
                row = self._conn.execute("SELECT id FROM saved_queries WHERE id=?", (rec.id,)).fetchone()
                if row:
                    clash = self._conn.execute(
                        "SELECT id FROM saved_queries WHERE name=? AND folder=? AND id<>?",
                        (rec.name, rec.folder, rec.id)).fetchone()
                    if clash:
                        raise CatalogError(
                            f"A saved query named {rec.name!r} already exists in folder {rec.folder!r}.")
                    self._conn.execute(
                        "UPDATE saved_queries SET name=?, sql=?, folder=?, tags=?, updated_at=? WHERE id=?",
                        (rec.name, rec.sql, rec.folder, rec.tags, now, rec.id))
                    self._conn.commit()
                    return int(rec.id)
            existing = self._conn.execute(
                "SELECT id FROM saved_queries WHERE name=? AND folder=?", (rec.name, rec.folder)).fetchone()
            if existing:
                self._conn.execute(
                    "UPDATE saved_queries SET sql=?, tags=?, updated_at=? WHERE id=?",
                    (rec.sql, rec.tags, now, existing["id"]))
                self._conn.commit()
                return int(existing["id"])
            cur = self._conn.execute(
                "INSERT INTO saved_queries (name, sql, folder, tags, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                (rec.name, rec.sql, rec.folder, rec.tags, now, now))
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def list_queries(self, *, folder: str | None = None, search: str | None = None,
                     limit: int = 500) -> list[SavedQuery]:
        sql = "SELECT * FROM saved_queries"
        clauses: list[str] = []
        params: list[object] = []
        if folder is not None and folder != "":
            clauses.append("folder=?")
            params.append(folder)
        if search:
            clauses.append("(name LIKE ? OR sql LIKE ? OR tags LIKE ?)")
            like = f"%{search}%"
            params.extend([like, like, like])
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY folder, name LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._query_from_row(r) for r in rows]

    def get_query(self, query_id: int) -> SavedQuery | None:
        with self._lock:
            r = self._conn.execute("SELECT * FROM saved_queries WHERE id=?", (query_id,)).fetchone()
        return self._query_from_row(r) if r else None

    def delete_query(self, query_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM saved_queries WHERE id=?", (query_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def query_folders(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT folder FROM saved_queries WHERE folder<>'' ORDER BY folder").fetchall()
        return [str(r["folder"]) for r in rows]

    @staticmethod
    def _query_from_row(r: sqlite3.Row) -> SavedQuery:
        return SavedQuery(name=r["name"], sql=r["sql"], folder=r["folder"], tags=r["tags"],
                          id=r["id"], created_at=r["created_at"], updated_at=r["updated_at"])

    def close(self) -> None:
        with self._lock:
            self._conn.close()
