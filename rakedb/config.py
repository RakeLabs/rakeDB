"""Configuration: YAML + environment variables.

Precedence (highest wins): environment variables (``RAKEDB_*``) > persisted
settings file (``<home>/settings.json``, managed by the Settings page) > YAML
file > defaults. Credentials are NEVER read from plaintext config. SFTP secrets come from environment
variables, an SSH agent, an OS keyring, or a key file referenced by path with 0600
permissions. See ``rakedb.sources.credentials``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

import yaml

from .exceptions import ConfigError

DEFAULT_HOME = Path(os.environ.get("RAKEDB_HOME", Path.home() / ".rakedb"))


def _default_config_paths() -> list[Path]:
    candidates = [
        Path(os.environ["RAKEDB_CONFIG"]) if os.environ.get("RAKEDB_CONFIG") else None,
        Path.cwd() / "rakedb.yaml",
        Path.cwd() / "rakedb.yml",
        DEFAULT_HOME / "config.yaml",
    ]
    return [p for p in candidates if p]


@dataclass
class EngineConfig:
    threads: int = 0  # 0 -> let DuckDB decide (num cores)
    memory_limit: str = "4GB"  # DuckDB memory_limit; raise for larger workloads
    temp_directory: str = ""  # spill directory; default ~/.rakedb/tmp
    max_temp_size: str = ""  # e.g. "50GB"; empty -> DuckDB default (90% of free disk)
    max_expression_depth: int = 1000
    statement_timeout_seconds: float = 0.0  # 0 -> no timeout
    max_rows_returned: int = 1_000_000  # safety cap for in-memory results; streaming bypasses
    json_sample_size: int = 20_480  # records sampled for schema inference
    maximum_object_size_bytes: int = 67_108_864  # 64MiB per JSON object
    enable_object_cache: bool = True
    # Analytics workloads can disable to cut memory; result order is then unspecified.
    preserve_insertion_order: bool = True


@dataclass
class JsonConfig:
    mode: str = "permissive"  # "strict" | "permissive"
    format: str = "auto"  # "auto" | "jsonl" | "array" | "object"
    union_by_name: bool = True  # schema evolution across records/files
    null_padding: bool = True
    case_insensitive_keys: bool = True
    max_rejects_kept: int = 100  # malformed records retained for reporting


@dataclass
class CacheConfig:
    directory: str = ""  # default ~/.rakedb/cache
    max_size_bytes: int = 20 * 1024**3  # 20GB LRU/age eviction
    max_age_days: int = 30
    sftp_prefix: str = "sftp"
    skip_unchanged: bool = True  # skip re-download when remote size+mtime match
    # Large-pull safety. Raw files are downloaded in bounded windows and can be
    # staged to compact Parquet instead of being kept forever.
    min_free_bytes: int = 1 * 1024**3  # never fill the disk below this reserve
    # Large pulls are downloaded in bounded windows. A window is capped by both
    # file count and bytes, so thousands of tiny files batch into one DuckDB
    # relation instead of paying per-file planning/caching overhead.
    stream_window_files: int = 256  # max files downloaded ahead in stream/stage mode
    stream_window_bytes: int = 2 * 1024**3  # max bytes downloaded ahead
    staging_directory: str = ""  # default ~/.rakedb/staging
    staging_partition_by_date: bool = False  # one Parquet per source file by default
    # Compaction: stage a whole batch into one Parquet file. 128 files keeps
    # CSV scan parallelism while amortising Parquet writer overhead; larger
    # batches were measured to be slower on wide records.
    staging_batch_files: int = 128
    staging_batch_bytes: int = 512 * 1024**2
    staging_row_group_size: int = 16 * 1024  # smaller groups write much faster for tiny files


@dataclass
class SftpConfig:
    host: str = ""
    port: int = 22
    username: str = ""
    # Secrets are referenced indirectly, never stored here in plaintext:
    password_env: str = ""  # name of env var holding password
    password_keyring_service: str = ""  # optional keyring service name
    private_key_path: str = ""  # path to SSH private key file (0600)
    private_key_passphrase_env: str = ""  # env var name for key passphrase
    known_hosts_path: str = ""  # optional known_hosts; empty -> use system host keys + reject unknown
    strict_host_key_checking: bool = True
    timeout_seconds: float = 30.0
    max_retries: int = 4
    retry_backoff_seconds: float = 1.0
    # Resumable + integrity. Byte size is always checked. A remote sha256sum is
    # optional because it spawns one SSH command per file and can dominate a
    # many-small-files pull; SFTP already protects the transport with MACs.
    verify_checksum: bool = False  # optional remote sha256sum after each download
    skip_unchanged: bool = True  # skip re-download when remote size+mtime match cache index
    max_parallel_downloads: int = 8  # SFTP connections used for large pulls; 1 = sequential


@dataclass
class HttpConfig:
    """HTTP/URL sources. Secrets are referenced by env-var name, never stored."""
    timeout_seconds: float = 30.0
    max_retries: int = 3
    retry_backoff_seconds: float = 1.0
    verify_tls: bool = True
    token_env: str = "RAKEDB_HTTP_TOKEN"  # bearer token from env
    username_env: str = "RAKEDB_HTTP_USERNAME"  # basic auth from env
    password_env: str = "RAKEDB_HTTP_PASSWORD"
    max_listing_files: int = 5000


@dataclass
class ConverterConfig:
    output_directory: str = ""  # default ~/.rakedb/parquet
    compression: str = "zstd"
    row_group_size: int = 122_880
    partition_by_date: bool = True
    date_column: str = "dt"  # Hive partition column name
    date_source: str = "filename"  # "filename" | "record" | "mtime"
    date_regex: str = r"(\d{4}-\d{2}-\d{2})"
    record_date_field: str = ""  # field in record for date when date_source=record
    fallback_date: str = ""  # used when no date found; empty -> 'unknown'
    schedule: str = "daily"  # "daily" | "hourly" | "off"
    schedule_time: str = "02:00"
    max_concurrent_files: int = 4


@dataclass
class AuditConfig:
    enabled: bool = True
    directory: str = ""  # default ~/.rakedb/audit
    log_sql: bool = True  # full SQL recorded; PII masking applied to output, not query text
    mask_pii_in_logs: bool = False
    # Rotate audit.jsonl so a long-running deployment cannot grow without bound.
    max_bytes: int = 50 * 1024**2  # 50 MiB; 0 disables rotation
    backup_count: int = 3  # keep audit.jsonl.1 .. audit.jsonl.N


@dataclass
class PiiConfig:
    enabled: bool = False  # mask PII in output
    msisdn_keep_last: int = 3
    imsi_keep_last: int = 3
    device_keep_last: int = 3
    mask_char: str = "*"
    # extra column names (case-insensitive) to mask in addition to built-ins
    extra_fields: list[str] = field(default_factory=list)


@dataclass
class WebConfig:
    host: str = "127.0.0.1"
    port: int = 8099
    title: str = "rakeDB"
    page_size: int = 100
    max_page_size: int = 1000
    # Authentication. Required when binding beyond localhost.
    auth_enabled: bool = False
    auth_token_env: str = "RAKEDB_WEB_TOKEN"  # bearer token from env
    basic_username: str = "admin"
    basic_password_env: str = "RAKEDB_WEB_PASSWORD"
    allow_localhost_no_auth: bool = True
    # Server-side query timeout for web requests; 0 -> engine default (no timeout).
    query_timeout_seconds: float = 300.0
    # Optional access allowlists (empty list = unrestricted, documented threat model).
    # Paths are checked against local source/glob bases; hosts against sftp:// and http(s):// URLs.
    allowed_source_roots: list[str] = field(default_factory=list)
    allowed_remote_hosts: list[str] = field(default_factory=list)


@dataclass
class RakeDBConfig:
    engine: EngineConfig = field(default_factory=EngineConfig)
    json: JsonConfig = field(default_factory=JsonConfig)
    cache: CacheConfig = field(default_factory=CacheConfig)
    sftp: SftpConfig = field(default_factory=SftpConfig)
    http: HttpConfig = field(default_factory=HttpConfig)
    converter: ConverterConfig = field(default_factory=ConverterConfig)
    audit: AuditConfig = field(default_factory=AuditConfig)
    pii: PiiConfig = field(default_factory=PiiConfig)
    web: WebConfig = field(default_factory=WebConfig)
    home: str = str(DEFAULT_HOME)
    catalog_path: str = ""  # default ~/.rakedb/catalog.db
    log_level: str = "INFO"
    log_json: bool = True

    # ---- derived paths -------------------------------------------------
    @property
    def home_dir(self) -> Path:
        return Path(self.home).expanduser()

    @property
    def cache_dir(self) -> Path:
        return Path(self.cache.directory).expanduser() if self.cache.directory else self.home_dir / "cache"

    @property
    def catalog_file(self) -> Path:
        return Path(self.catalog_path).expanduser() if self.catalog_path else self.home_dir / "catalog.db"

    @property
    def audit_dir(self) -> Path:
        return Path(self.audit.directory).expanduser() if self.audit.directory else self.home_dir / "audit"

    @property
    def parquet_dir(self) -> Path:
        if self.converter.output_directory:
            return Path(self.converter.output_directory).expanduser()
        return self.home_dir / "parquet"

    @property
    def staging_dir(self) -> Path:
        """Compact Parquet area for remote sources staged to save disk."""
        if self.cache.staging_directory:
            return Path(self.cache.staging_directory).expanduser()
        return self.home_dir / "staging"

    @property
    def temp_dir(self) -> Path:
        if self.engine.temp_directory:
            return Path(self.engine.temp_directory).expanduser()
        return self.home_dir / "tmp"


# --------------------------------------------------------------------------
# Loading / merging
# --------------------------------------------------------------------------

def _coerce(value: str, target: Any) -> Any:
    """Coerce an env-var string to the type of an existing dataclass field value."""
    if isinstance(target, bool):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    if isinstance(target, int):
        return int(value)
    if isinstance(target, float):
        return float(value)
    if isinstance(target, list):
        return [v.strip() for v in value.split(",") if v.strip()]
    return value


def _merge(dc: Any, data: dict[str, Any]) -> None:
    """Recursively merge a dict into a dataclass instance in place."""
    if not is_dataclass(dc):
        raise ConfigError(f"Cannot merge config into {dc!r}")
    valid = {f.name for f in fields(dc)}
    for key, value in data.items():
        if key not in valid:
            raise ConfigError(f"Unknown config key {key!r} for {type(dc).__name__}")
        current = getattr(dc, key)
        if is_dataclass(current) and isinstance(value, dict):
            _merge(current, value)
        else:
            setattr(dc, key, value)


def _apply_env(cfg: RakeDBConfig) -> None:
    """Apply ``RAKEDB_*`` environment variables. Nested keys use ``__``.

    Example: ``RAKEDB_ENGINE__MEMORY_LIMIT=8GB``.
    Never reads secrets from config; secret env vars are referenced by name.
    """
    prefix = "RAKEDB_"
    section_names = {f.name for f in fields(cfg)}
    for env_name, raw in os.environ.items():
        if not env_name.startswith(prefix):
            continue
        rest = env_name[len(prefix):]
        # Skip credential *values*; only *_ENV reference names are config keys.
        parts = rest.split("__")
        section = parts[0].lower()
        if section in {"web"} and parts[-1].lower().endswith("_env"):
            target_obj: Any = getattr(cfg, section)
            key = parts[-1].lower()
            setattr(target_obj, key, raw)
            continue
        if len(parts) == 1:
            key = parts[0].lower()
            if key in section_names and not is_dataclass(getattr(cfg, key)):
                setattr(cfg, key, _coerce_env(env_name, raw, getattr(cfg, key)))
            continue
        section = parts[0].lower()
        key = parts[1].lower()
        if section not in section_names:
            continue
        target_obj = getattr(cfg, section)
        if not is_dataclass(target_obj):
            continue
        if not any(f.name == key for f in fields(target_obj)):
            continue
        setattr(target_obj, key, _coerce_env(env_name, raw, getattr(target_obj, key)))


def _coerce_env(env_name: str, raw: str, target: Any) -> Any:
    """Coerce one environment-variable value, reporting bad values as ConfigError."""
    try:
        return _coerce(raw, target)
    except (TypeError, ValueError) as exc:
        raise ConfigError(
            f"Invalid value for environment variable {env_name}: {raw!r} ({exc})"
        ) from exc


def load_config(path: str | os.PathLike[str] | None = None) -> RakeDBConfig:
    """Load configuration: defaults, then YAML, then environment, then settings.

    Persisted settings from the web Settings page (``<home>/settings.json`` or
    ``RAKEDB_SETTINGS_FILE``) sit between environment variables and YAML, so an
    environment variable always wins.
    """
    cfg = RakeDBConfig()
    candidates = [Path(path)] if path else [p for p in _default_config_paths() if p]
    for candidate in candidates:
        if candidate and candidate.is_file():
            try:
                raw = yaml.safe_load(candidate.read_text(encoding="utf-8")) or {}
            except yaml.YAMLError as exc:
                raise ConfigError(f"Failed to parse YAML config {candidate}: {exc}") from exc
            if not isinstance(raw, dict):
                raise ConfigError(f"Top-level YAML in {candidate} must be a mapping")
            _reject_inline_secrets(raw, candidate)
            _merge(cfg, raw)
            break
    _apply_env(cfg)
    # Persisted UI/CLI settings sit between environment variables and the
    # YAML/default baseline. Keep a copy of the baseline so the Settings page
    # can show what was modified and Reset can restore it.
    import copy

    baseline = copy.deepcopy(cfg)
    from .settings import load_settings, set_baseline

    load_settings(cfg)
    set_baseline(cfg, baseline)
    # Materialize derived directories. On POSIX keep the default home private
    # (it holds the catalog, audit log and cached remote data).
    cfg.home_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            cfg.home_dir.chmod(0o700)
        except OSError:
            pass
    return cfg


_SECRET_KEYS = {"password", "passphrase", "private_key", "secret", "token", "api_key"}


def _reject_inline_secrets(data: dict[str, Any], source: Path) -> None:
    """Refuse plaintext secrets in config files; require *_env references instead."""
    def walk(node: Any, trail: str) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                kl = k.lower()
                if kl in _SECRET_KEYS and isinstance(v, str) and v:
                    raise ConfigError(
                        f"Refusing plaintext secret {k!r} in {source} at {trail or 'root'}. "
                        f"Store secrets in environment variables and reference the *name* "
                        f"(e.g. {k}_env: MY_ENV_VAR) or an SSH key file. See docs/SFTP.md."
                    )
                walk(v, f"{trail}.{k}" if trail else k)
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{trail}[{i}]")
    walk(data, "")
