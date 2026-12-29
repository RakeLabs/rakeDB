"""User-managed runtime settings for the web UI and CLI.

Settings changed in the web UI are validated and written atomically to a small
JSON file (``<home>/settings.json`` by default, or ``RAKEDB_SETTINGS_FILE``).
Only values that differ from the YAML/default baseline are stored, so a later
default change or YAML edit still applies to untouched fields.

Precedence (highest wins): environment variables (``RAKEDB_*``) > settings file
> YAML file > built-in defaults. Values supplied by the environment are shown
read-only in the Settings page and are never written to the settings file.

Secret-bearing configuration (passwords, tokens, key passphrases, auth
credentials, bind address/port, log level) is deliberately not editable here;
those stay in YAML/environment under the deployment's configuration management.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import RakeDBConfig
from .exceptions import ConfigError

SETTINGS_VERSION = 1
SETTINGS_FILE_ENV = "RAKEDB_SETTINGS_FILE"
_BASELINE_ATTR = "_settings_baseline"


def baseline_of(cfg: RakeDBConfig) -> RakeDBConfig | None:
    """YAML/environment/default snapshot taken before settings overrides."""
    return getattr(cfg, _BASELINE_ATTR, None)


def set_baseline(cfg: RakeDBConfig, baseline: RakeDBConfig) -> None:
    setattr(cfg, _BASELINE_ATTR, baseline)


@dataclass(frozen=True)
class SettingSpec:
    """One editable setting and how it is validated and rendered."""

    path: str  # dotted path, e.g. "engine.temp_directory"
    section: str
    label: str
    kind: str  # text | path | int | float | bool | select | size | list
    help: str
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple[tuple[str, str], ...] = ()
    unit: str = ""
    path_guard: bool = False  # refuse roots/home/cwd/areas holding catalog or audit
    placeholder: str = ""


SECTIONS: tuple[tuple[str, str, str], ...] = (
    ("storage", "Storage & paths", "Where rakeDB writes disposable data and converted output."),
    ("engine", "Query engine", "Resource limits for DuckDB query execution."),
    ("workspace", "Web workspace", "Paging and server-side query timeout for the web UI."),
    ("json", "JSON handling", "How JSON/JSONL records are parsed and merged."),
    ("cache", "Download cache", "How remote files are cached, reused and evicted."),
    ("remote", "Remote sources", "SFTP and HTTP timeouts, retries and safety checks."),
    ("privacy", "Privacy & audit", "PII masking and audit-log retention."),
    ("converter", "Converter", "Defaults for Parquet conversion commands."),
)

SPECS: tuple[SettingSpec, ...] = (
    # ---------------------------------------------------------------- storage
    SettingSpec(
        "engine.temp_directory", "storage", "Temporary / spill directory", "path",
        "DuckDB spill files, the flattened JSON map cache and cleaned JSONL. "
        "Leave blank for the default. New queries pick up the change immediately.",
        path_guard=True,
    ),
    SettingSpec(
        "cache.directory", "storage", "Download cache directory", "path",
        "Remote SFTP/HTTP files are downloaded here before querying. Leave blank for the default.",
        path_guard=True,
    ),
    SettingSpec(
        "cache.staging_directory", "storage", "Staged Parquet directory", "path",
        "Compact Parquet copies of large remote selections. Leave blank for the default.",
        path_guard=True,
    ),
    SettingSpec(
        "converter.output_directory", "storage", "Converted Parquet output directory", "path",
        "Default destination for `rakedb convert` / `rakedb pull --stage` output. Leave blank for the default.",
        placeholder="",
        path_guard=True,
    ),
    # ----------------------------------------------------------------- engine
    SettingSpec(
        "engine.memory_limit", "engine", "Memory limit", "text",
        "DuckDB memory_limit (for example 4GB, 8GB). Applied to new query engines.",
        placeholder="4GB",
    ),
    SettingSpec(
        "engine.threads", "engine", "Worker threads", "int",
        "0 lets DuckDB use the available cores. Lower this on shared machines.",
        minimum=0, maximum=1024,
    ),
    SettingSpec(
        "engine.max_temp_size", "engine", "Maximum temp size", "text",
        "Optional DuckDB max_temp_directory_size (for example 50GB). Leave blank for DuckDB's default.",
        placeholder="50GB",
    ),
    SettingSpec(
        "engine.max_rows_returned", "engine", "Maximum in-memory rows", "int",
        "Safety cap for materialised results. Streaming queries bypass this cap.",
        minimum=1, maximum=100_000_000, unit="rows",
    ),
    SettingSpec(
        "engine.json_sample_size", "engine", "JSON schema sample size", "int",
        "Number of records sampled when inferring a schema.",
        minimum=1, maximum=10_000_000, unit="records",
    ),
    # -------------------------------------------------------------- workspace
    SettingSpec(
        "web.page_size", "workspace", "Default page size", "int",
        "Rows requested per results page when the client does not specify a page size.",
        minimum=1, maximum=10_000, unit="rows",
    ),
    SettingSpec(
        "web.max_page_size", "workspace", "Maximum page size", "int",
        "Upper bound accepted for a single results page. Must be at least the default page size.",
        minimum=1, maximum=100_000, unit="rows",
    ),
    SettingSpec(
        "web.query_timeout_seconds", "workspace", "Server query timeout", "float",
        "Upper bound for a web query in seconds. 0 disables the server-side timeout.",
        minimum=0, maximum=86_400, unit="seconds",
    ),
    # ------------------------------------------------------------------- json
    SettingSpec(
        "json.mode", "json", "Malformed record handling", "select",
        "Strict rejects malformed records; permissive keeps valid records and reports rejects.",
        choices=(("permissive", "Permissive"), ("strict", "Strict")),
    ),
    SettingSpec(
        "json.union_by_name", "json", "Merge schema by field name", "bool",
        "Unions records/files by field name so schema evolution across files is kept.",
    ),
    SettingSpec(
        "json.null_padding", "json", "Null-pad missing fields", "bool",
        "Fills fields absent from a record with NULL when merging schemas.",
    ),
    SettingSpec(
        "json.case_insensitive_keys", "json", "Case-insensitive keys", "bool",
        "Treat JSON keys that differ only by case as the same field.",
    ),
    SettingSpec(
        "json.max_rejects_kept", "json", "Malformed records kept", "int",
        "How many rejected records are retained for the reject report.",
        minimum=0, maximum=100_000, unit="records",
    ),
    # ------------------------------------------------------------------ cache
    SettingSpec(
        "cache.max_size_bytes", "cache", "Cache size limit", "size",
        "Downloaded remote files are evicted least-recently-used above this size.",
        minimum=0, maximum=100 * 1024**4,
    ),
    SettingSpec(
        "cache.max_age_days", "cache", "Cache retention", "int",
        "Cached remote files older than this are evicted. 0 disables age eviction.",
        minimum=0, maximum=36_500, unit="days",
    ),
    SettingSpec(
        "cache.min_free_bytes", "cache", "Minimum free disk space", "size",
        "rakeDB never fills the disk below this reserve while caching or staging.",
        minimum=0, maximum=100 * 1024**4,
    ),
    SettingSpec(
        "cache.skip_unchanged", "cache", "Skip unchanged remote files", "bool",
        "Reuse the cached copy when remote size and modification time match.",
    ),
    # ----------------------------------------------------------------- remote
    SettingSpec(
        "sftp.timeout_seconds", "remote", "SFTP timeout", "float",
        "Connection and operation timeout for SFTP sources.",
        minimum=1, maximum=3600, unit="seconds",
    ),
    SettingSpec(
        "sftp.max_retries", "remote", "SFTP retries", "int",
        "Retries after a transient SFTP failure.",
        minimum=0, maximum=20, unit="attempts",
    ),
    SettingSpec(
        "sftp.retry_backoff_seconds", "remote", "SFTP retry backoff", "float",
        "Base delay between SFTP retries.", minimum=0, maximum=600, unit="seconds",
    ),
    SettingSpec(
        "sftp.max_parallel_downloads", "remote", "SFTP parallel downloads", "int",
        "Parallel connections used for large pulls. 1 downloads sequentially.",
        minimum=1, maximum=64,
    ),
    SettingSpec(
        "sftp.strict_host_key_checking", "remote", "Strict host-key checking", "bool",
        "Refuse unknown SSH host keys. Keep enabled unless the deployment manages host keys elsewhere.",
    ),
    SettingSpec(
        "http.timeout_seconds", "remote", "HTTP timeout", "float",
        "Request timeout for HTTP/URL sources.", minimum=1, maximum=3600, unit="seconds",
    ),
    SettingSpec(
        "http.max_retries", "remote", "HTTP retries", "int",
        "Retries after a transient HTTP failure.", minimum=0, maximum=20,
    ),
    SettingSpec(
        "http.retry_backoff_seconds", "remote", "HTTP retry backoff", "float",
        "Base delay between HTTP retries.", minimum=0, maximum=600, unit="seconds",
    ),
    SettingSpec(
        "http.verify_tls", "remote", "Verify TLS certificates", "bool",
        "Verify certificates for HTTPS sources. Disabling this weakens transport security.",
    ),
    SettingSpec(
        "http.max_listing_files", "remote", "Maximum listing files", "int",
        "Stop a directory listing after this many remote files.",
        minimum=1, maximum=1_000_000, unit="files",
    ),
    # ---------------------------------------------------------------- privacy
    SettingSpec(
        "pii.enabled", "privacy", "Mask PII in outputs", "bool",
        "Mask sensitive fields in web results, exports and CLI output. Source data is never modified.",
    ),
    SettingSpec(
        "pii.extra_fields", "privacy", "Additional sensitive field names", "list",
        "Comma-separated column/key names to mask in addition to the built-in set.",
        placeholder="customer_email, loyalty_id",
    ),
    SettingSpec(
        "audit.enabled", "privacy", "Enable audit log", "bool",
        "Record queries, exports, source changes and settings changes.",
    ),
    SettingSpec(
        "audit.log_sql", "privacy", "Log SQL text", "bool",
        "Store the SQL text with each audit record.",
    ),
    SettingSpec(
        "audit.mask_pii_in_logs", "privacy", "Mask PII in audit text", "bool",
        "Best-effort masking of phone/IMSI-style numbers in logged SQL and errors.",
    ),
    SettingSpec(
        "audit.max_bytes", "privacy", "Audit rotation size", "size",
        "Rotate audit.jsonl after this size. 0 disables rotation.",
        minimum=0, maximum=100 * 1024**4,
    ),
    SettingSpec(
        "audit.backup_count", "privacy", "Audit backup files", "int",
        "Number of rotated audit files to keep (audit.jsonl.1 .. N).",
        minimum=0, maximum=100, unit="files",
    ),
    # -------------------------------------------------------------- converter
    SettingSpec(
        "converter.compression", "converter", "Parquet compression", "select",
        "Compression codec written by the converter.",
        choices=(("zstd", "Zstandard (zstd)"), ("snappy", "Snappy"), ("gzip", "Gzip"), ("none", "None")),
    ),
    SettingSpec(
        "converter.partition_by_date", "converter", "Partition by date", "bool",
        "Write one Parquet folder per date when converting.",
    ),
)

SPECS_BY_PATH: dict[str, SettingSpec] = {s.path: s for s in SPECS}
SECTION_TITLES: dict[str, str] = {k: t for k, t, _ in SECTIONS}

_SIZE_UNITS = {
    "": 1,
    "B": 1,
    "K": 1024,
    "KB": 1024,
    "KIB": 1024,
    "M": 1024**2,
    "MB": 1024**2,
    "MIB": 1024**2,
    "G": 1024**3,
    "GB": 1024**3,
    "GIB": 1024**3,
    "T": 1024**4,
    "TB": 1024**4,
    "TIB": 1024**4,
}


# --------------------------------------------------------------------------
# Paths and lookup helpers
# --------------------------------------------------------------------------

def settings_file_path(cfg: RakeDBConfig, path: str | os.PathLike[str] | None = None) -> Path:
    """Location of the persisted settings file (env override, else home)."""
    if path:
        return Path(path).expanduser()
    env = os.environ.get(SETTINGS_FILE_ENV)
    if env:
        return Path(env).expanduser()
    env_home = os.environ.get("RAKEDB_HOME")
    home = Path(env_home).expanduser() if env_home else cfg.home_dir
    return home / "settings.json"


def get_value(cfg: Any, dotted: str) -> Any:
    section, key = dotted.split(".", 1)
    return getattr(getattr(cfg, section), key)


def set_value(cfg: Any, dotted: str, value: Any) -> None:
    section, key = dotted.split(".", 1)
    setattr(getattr(cfg, section), key, value)


def env_var_name(spec: SettingSpec) -> str:
    section, key = spec.path.split(".", 1)
    return f"RAKEDB_{section.upper()}__{key.upper()}"


def env_managed(spec: SettingSpec) -> bool:
    return env_var_name(spec) in os.environ


def default_path_hint(cfg: RakeDBConfig, spec: SettingSpec) -> str:
    """Effective path used when a path setting is blank."""
    home = cfg.home_dir
    mapping = {
        "engine.temp_directory": home / "tmp",
        "cache.directory": home / "cache",
        "cache.staging_directory": home / "staging",
        "converter.output_directory": home / "parquet",
    }
    return str(mapping.get(spec.path, ""))


# --------------------------------------------------------------------------
# Value parsing / formatting
# --------------------------------------------------------------------------

def format_size(value: float) -> str:
    """Human-readable size for inputs, e.g. 21474836480 -> '20 GB'."""
    size = float(max(0.0, float(value or 0)))
    if size == 0:
        return "0"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            text = f"{size:.2f}".rstrip("0").rstrip(".")
            return f"{text} {unit}"
        size /= 1024
    return f"{size:.2f} TB"  # pragma: no cover


def parse_size(raw: str) -> int:
    """Parse '20GB', '20 GB', '512MB' or a plain byte count into bytes."""
    text = str(raw or "").strip().replace("_", "").replace(",", "")
    if not text:
        raise ConfigError("Enter a size such as 20GB or 512MB.")
    number = ""
    unit = ""
    for ch in text:
        if ch.isdigit() or (ch == "." and "." not in number):
            if unit:
                raise ConfigError(f"Invalid size {raw!r}: put the unit after the number.")
            number += ch
        elif ch.isspace():
            continue
        else:
            unit += ch
    if not number:
        raise ConfigError(f"Invalid size {raw!r}: no number found.")
    unit_key = unit.upper()
    if unit_key not in _SIZE_UNITS:
        raise ConfigError(f"Unknown size unit {unit!r}. Use B, KB, MB, GB or TB.")
    try:
        value = float(number) * _SIZE_UNITS[unit_key]
    except ValueError as exc:  # pragma: no cover - guarded above
        raise ConfigError(f"Invalid size {raw!r}.") from exc
    if value < 0:
        raise ConfigError("Size cannot be negative.")
    return int(value)


def _parse_bool(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off", ""}:
        return False
    raise ConfigError(f"Expected true or false, got {raw!r}.")


def _parse_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        items = [str(x).strip() for x in raw]
    else:
        items = [part.strip() for part in str(raw or "").split(",")]
    seen: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.append(item)
    return seen


def format_display(spec: SettingSpec, value: Any) -> str:
    if spec.kind == "bool":
        return "true" if value else "false"
    if spec.kind == "size":
        return format_size(value)
    if spec.kind == "list":
        return ", ".join(str(x) for x in (value or []))
    if value is None:
        return ""
    return str(value)


def format_input(spec: SettingSpec, value: Any) -> str:
    if spec.kind == "bool":
        return "1" if value else "0"
    if spec.kind == "size":
        return format_size(value)
    if spec.kind == "list":
        return ", ".join(str(x) for x in (value or []))
    return "" if value is None else str(value)


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _guard_storage_path(cfg: RakeDBConfig, spec: SettingSpec, path: Path) -> None:
    """Refuse locations that would be dangerous to use as disposable storage."""
    if not spec.path_guard:
        return
    try:
        resolved = path.resolve()
    except OSError as exc:
        raise ConfigError(f"{spec.label}: cannot resolve {path}: {exc}") from exc
    if resolved.parent == resolved:
        raise ConfigError(f"{spec.label}: refusing to use a filesystem root ({resolved}).")
    home = Path.home().resolve()
    try:
        cwd = Path.cwd().resolve()
    except OSError:  # pragma: no cover - cwd can be deleted underneath a process
        cwd = None
    if resolved == home or (cwd is not None and resolved == cwd):
        raise ConfigError(f"{spec.label}: refusing to use your home or working directory ({resolved}).")
    protected = [cfg.catalog_file, cfg.audit_dir, settings_file_path(cfg)]
    for item in protected:
        other = Path(item).expanduser().resolve()
        if other == resolved or resolved in other.parents:
            raise ConfigError(
                f"{spec.label}: {resolved} contains rakeDB data ({other}). Choose a dedicated folder."
            )


def _ensure_writable_dir(spec: SettingSpec, path: Path) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigError(f"{spec.label}: cannot create {path}: {exc}") from exc
    if not path.is_dir():
        raise ConfigError(f"{spec.label}: {path} is not a directory.")
    try:
        fd, probe = tempfile.mkstemp(prefix=".rakedb-write-test-", dir=str(path))
        os.close(fd)
        os.unlink(probe)
    except OSError as exc:
        raise ConfigError(f"{spec.label}: folder is not writable: {path}: {exc}") from exc


def coerce_value(
    spec: SettingSpec,
    raw: Any,
    cfg: RakeDBConfig,
) -> Any:
    """Parse and validate one setting value, raising ConfigError with context."""
    try:
        value: Any
        if spec.kind == "bool":
            value = _parse_bool(raw)
        elif spec.kind == "int":
            text = str(raw).strip()
            if not text:
                raise ConfigError("A whole number is required.")
            try:
                value = int(text)
            except ValueError as exc:
                raise ConfigError(f"Expected a whole number, got {raw!r}.") from exc
        elif spec.kind == "float":
            text = str(raw).strip()
            if not text:
                raise ConfigError("A number is required.")
            try:
                value = float(text)
            except ValueError as exc:
                raise ConfigError(f"Expected a number, got {raw!r}.") from exc
        elif spec.kind == "size":
            value = parse_size(str(raw))
        elif spec.kind == "select":
            value = str(raw).strip()
            allowed = {key for key, _ in spec.choices}
            if value not in allowed:
                raise ConfigError(f"Choose one of: {', '.join(sorted(allowed))}.")
        elif spec.kind == "list":
            value = _parse_list(raw)
        elif spec.kind == "path":
            text = str(raw or "").strip()
            if not text:
                value = ""
            else:
                if "\x00" in text:
                    raise ConfigError("Path contains a null character.")
                expanded = os.path.expandvars(os.path.expanduser(text))
                path = Path(expanded)
                if not path.is_absolute():
                    raise ConfigError(f"Use an absolute path (or ~/...), got {raw!r}.")
                _guard_storage_path(cfg, spec, path)
                value = str(path)
        elif spec.kind == "text":
            value = str(raw or "").strip()
        else:  # pragma: no cover - spec table is static
            raise ConfigError(f"Unsupported setting type {spec.kind!r}.")

        if spec.kind in {"int", "float", "size"} and spec.minimum is not None and float(value) < float(spec.minimum):
            raise ConfigError(f"Must be at least {spec.minimum:g}.")
        if spec.kind in {"int", "float", "size"} and spec.maximum is not None and float(value) > float(spec.maximum):
            raise ConfigError(f"Must be at most {spec.maximum:g}.")
        if spec.path == "engine.memory_limit" and value and not _looks_like_size(value):
            raise ConfigError("Enter a DuckDB memory limit such as 4GB or 512MB.")
        if spec.path == "engine.max_temp_size" and value and not _looks_like_size(value):
            raise ConfigError("Enter a DuckDB temp limit such as 50GB, or leave blank.")
        return value
    except ConfigError as exc:
        message = str(exc)
        if message.startswith(spec.label):
            raise
        raise ConfigError(f"{spec.label}: {message}") from exc


def _looks_like_size(text: str) -> bool:
    try:
        parse_size(text)
    except ConfigError:
        return False
    return True


def _cross_field_errors(candidate: dict[str, Any], cfg: RakeDBConfig) -> list[str]:
    errors: list[str] = []
    page_size = int(candidate.get("web.page_size", 0) or 0)
    max_page = int(candidate.get("web.max_page_size", 0) or 0)
    if page_size and max_page and page_size > max_page:
        errors.append("Default page size cannot be greater than the maximum page size.")

    # Disposable areas must be separate folders: clearing one area must never
    # delete files that belong to another area or to converted Parquet output.
    home = cfg.home_dir
    defaults = {
        "engine.temp_directory": home / "tmp",
        "cache.directory": home / "cache",
        "cache.staging_directory": home / "staging",
        "converter.output_directory": home / "parquet",
    }
    effective: list[tuple[str, Path]] = []
    for dotted, default in defaults.items():
        raw = str(candidate.get(dotted) or "").strip()
        path = Path(raw).expanduser() if raw else default
        try:
            resolved = path.resolve()
        except OSError:  # pragma: no cover - resolve rarely fails on existing paths
            resolved = path
        effective.append((dotted, resolved))
    for index, (left_dotted, left) in enumerate(effective):
        for right_dotted, right in effective[index + 1:]:
            if left == right or left in right.parents or right in left.parents:
                left_label = SPECS_BY_PATH[left_dotted].label
                right_label = SPECS_BY_PATH[right_dotted].label
                errors.append(
                    f"{left_label} and {right_label} must be separate, non-overlapping folders "
                    f"({left} / {right})."
                )
    return errors


# --------------------------------------------------------------------------
# File load / save
# --------------------------------------------------------------------------

def load_settings(
    cfg: RakeDBConfig,
    path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Apply the persisted settings file to ``cfg``; returns applied overrides."""
    target = settings_file_path(cfg, path)
    if not target.is_file():
        return {}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Could not read settings file {target}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"Settings file {target} must contain a JSON object.")
    stored = raw.get("settings", {})
    if not isinstance(stored, dict):
        raise ConfigError(f"Settings file {target}: 'settings' must be an object.")
    applied: dict[str, Any] = {}
    for dotted, value in stored.items():
        spec = SPECS_BY_PATH.get(str(dotted))
        if spec is None:
            raise ConfigError(f"Unknown setting {dotted!r} in {target}.")
        if env_managed(spec):
            # Environment variables always win over the persisted file.
            continue
        parsed = coerce_value(spec, value, cfg)
        set_value(cfg, spec.path, parsed)
        applied[spec.path] = parsed
    return applied


def _read_payload(target: Path) -> dict[str, Any]:
    if not target.is_file():
        return {}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if isinstance(raw, dict) and isinstance(raw.get("settings"), dict):
        return raw
    return {}


def _write_atomic(target: Path, payload: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp_name, 0o600)
        except OSError:  # pragma: no cover - Windows/filesystem dependent
            pass
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _current_values(cfg: RakeDBConfig) -> dict[str, Any]:
    return {spec.path: get_value(cfg, spec.path) for spec in SPECS}


def _baseline_values(baseline: RakeDBConfig | None, cfg: RakeDBConfig) -> dict[str, Any]:
    source = baseline if baseline is not None else cfg
    return {spec.path: get_value(source, spec.path) for spec in SPECS}


def read_form_settings(form: Any) -> dict[str, str]:
    """Extract known setting fields from a form, taking the last value for
    duplicated keys (a hidden 0 plus a checkbox 1)."""
    out: dict[str, str] = {}
    for key in form:
        name = str(key)
        if name in SPECS_BY_PATH:
            values = form.getlist(name) if hasattr(form, "getlist") else [form.get(key)]
            out[name] = str(values[-1]) if values else ""
    return out


def apply_settings(
    cfg: RakeDBConfig,
    baseline: RakeDBConfig | None,
    submitted: dict[str, str],
    *,
    updated_by: str = "",
    path: str | os.PathLike[str] | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """Validate submitted fields, persist overrides and apply them to ``cfg``.

    Missing fields are left unchanged; environment-managed fields are ignored.
    Validation happens before anything is mutated or written, so a rejected
    form leaves both the running configuration and the settings file intact.
    Returns ``(changed_paths, stored_overrides)``.
    """
    before = _current_values(cfg)
    base = _baseline_values(baseline, cfg)
    candidate: dict[str, Any] = dict(before)
    managed = {spec.path for spec in SPECS if env_managed(spec)}
    changed_inputs: list[SettingSpec] = []
    # Phase 1: parse and validate everything without touching the filesystem.
    for dotted, raw in submitted.items():
        spec = SPECS_BY_PATH.get(dotted)
        if spec is None or dotted in managed:
            continue
        candidate[dotted] = coerce_value(spec, raw, cfg)
        changed_inputs.append(spec)

    errors = _cross_field_errors(candidate, cfg)
    if errors:
        raise ConfigError(errors[0])

    # Phase 2: only after every value is valid, make sure new directories can
    # be created and written. A rejected form leaves no stray folders behind.
    for spec in changed_inputs:
        if spec.kind != "path":
            continue
        value = str(candidate.get(spec.path) or "").strip()
        if value and value != str(before.get(spec.path) or ""):
            _ensure_writable_dir(spec, Path(value).expanduser())

    overrides = {
        spec.path: candidate[spec.path]
        for spec in SPECS
        if spec.path not in managed and candidate[spec.path] != base[spec.path]
    }
    target = settings_file_path(cfg, path)
    try:
        if overrides:
            payload = {
                "version": SETTINGS_VERSION,
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "updated_by": updated_by or "",
                "settings": overrides,
            }
            _write_atomic(target, payload)
        else:
            target.unlink(missing_ok=True)
    except OSError as exc:
        raise ConfigError(f"Could not write settings file {target}: {exc}") from exc

    for spec in SPECS:
        if spec.path in managed:
            continue
        set_value(cfg, spec.path, candidate[spec.path])
    changed = [spec.path for spec in SPECS if spec.path not in managed and before[spec.path] != candidate[spec.path]]
    return changed, overrides


def reset_settings(
    cfg: RakeDBConfig,
    baseline: RakeDBConfig | None,
    *,
    path: str | os.PathLike[str] | None = None,
) -> list[str]:
    """Remove the settings file and restore baseline values; returns changed paths."""
    target = settings_file_path(cfg, path)
    try:
        target.unlink(missing_ok=True)
    except OSError as exc:
        raise ConfigError(f"Could not remove settings file {target}: {exc}") from exc
    before = _current_values(cfg)
    base = _baseline_values(baseline, cfg)
    changed: list[str] = []
    for spec in SPECS:
        if env_managed(spec):
            continue
        set_value(cfg, spec.path, base[spec.path])
        if before[spec.path] != base[spec.path]:
            changed.append(spec.path)
    return changed


# --------------------------------------------------------------------------
# Presentation model for the Settings page
# --------------------------------------------------------------------------

def describe_settings(
    cfg: RakeDBConfig,
    baseline: RakeDBConfig | None = None,
    submitted: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Build the grouped view model used by ``settings.html``."""
    base = _baseline_values(baseline, cfg)
    submitted = submitted or {}
    grouped: dict[str, list[dict[str, Any]]] = {key: [] for key, _, _ in SECTIONS}
    for spec in SPECS:
        current = get_value(cfg, spec.path)
        managed = env_managed(spec)
        display_raw = submitted.get(spec.path, format_input(spec, current)) if not managed else format_input(spec, current)
        default_value = base[spec.path]
        default_display = format_display(spec, default_value)
        if spec.kind == "path":
            hint = default_path_hint(cfg, spec)
            default_display = f"Default: {hint}" if hint else ""
            placeholder = hint
        elif spec.kind == "bool":
            default_display = "On" if default_value else "Off"
            placeholder = spec.placeholder
        elif spec.kind == "select":
            labels = dict(spec.choices)
            default_display = labels.get(str(default_value), str(default_value))
            placeholder = spec.placeholder
        else:
            if spec.kind == "list" and not default_display:
                default_display = "none"
            if spec.unit and default_display:
                default_display = f"{default_display} {spec.unit}"
            placeholder = spec.placeholder or format_display(spec, default_value)
        field = {
            "path": spec.path,
            "name": spec.path,
            "label": spec.label,
            "kind": spec.kind,
            "help": spec.help,
            "value": display_raw,
            "current_display": format_display(spec, current),
            "default_display": default_display,
            "default_input": format_input(spec, default_value),
            "modified": (not managed) and current != default_value,
            "env_var": env_var_name(spec),
            "env_managed": managed,
            "choices": [{"value": k, "label": v} for k, v in spec.choices],
            "unit": spec.unit,
            "min": spec.minimum,
            "max": spec.maximum,
            "placeholder": placeholder,
            "checked": current is True,
        }
        if spec.kind == "bool":
            # On a validation error, show what the user actually submitted.
            try:
                field["checked"] = _parse_bool(display_raw)
            except ConfigError:
                field["checked"] = current is True
        grouped[spec.section].append(field)
    sections: list[dict[str, Any]] = []
    for key, title, description in SECTIONS:
        sections.append({
            "key": key,
            "title": title,
            "description": description,
            "fields": grouped.get(key, []),
        })
    return sections


def settings_summary(cfg: RakeDBConfig, baseline: RakeDBConfig | None = None) -> dict[str, Any]:
    base = _baseline_values(baseline, cfg)
    managed = [spec.path for spec in SPECS if env_managed(spec)]
    modified = [
        spec.path for spec in SPECS
        if spec.path not in managed and get_value(cfg, spec.path) != base[spec.path]
    ]
    target = settings_file_path(cfg)
    payload = _read_payload(target)
    return {
        "file": str(target),
        "exists": target.is_file(),
        "modified": modified,
        "env_managed": managed,
        "updated_at": str(payload.get("updated_at") or ""),
        "updated_by": str(payload.get("updated_by") or ""),
    }


def settings_state(cfg: RakeDBConfig, baseline: RakeDBConfig | None = None) -> dict[str, Any]:
    """Machine-readable state for ``GET /settings.json``."""
    base = _baseline_values(baseline, cfg)
    values = {spec.path: get_value(cfg, spec.path) for spec in SPECS}
    defaults = {spec.path: base[spec.path] for spec in SPECS}
    summary = settings_summary(cfg, baseline)
    return {
        "summary": {
            "file": summary["file"],
            "exists": summary["exists"],
            "modified": summary["modified"],
            "env_managed": summary["env_managed"],
            "updated_at": summary["updated_at"],
            "updated_by": summary["updated_by"],
        },
        "values": values,
        "defaults": defaults,
    }
