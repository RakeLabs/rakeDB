"""rakeDB CLI (Typer + Rich).

All commands perform real work. Queries are read-only by default; sources are read-only;
every query is written to an append-only audit log; optional PII masking.
"""

from __future__ import annotations

import getpass
import json
import os
import sys
import threading
import time
from functools import partial
from pathlib import Path

import typer
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn

from ..audit import AuditLog, redact_uri
from ..catalog import Catalog
from ..config import RakeDBConfig, load_config
from ..converter import convert_paths
from ..converter.scheduler import ConversionScheduler
from ..engine import DuckDBEngine, JsonMode
from ..engine.engine import JsonRelationOptions
from ..engine.export import normalize_format
from ..exceptions import RakeDBError
from ..logging import configure_logging, get_logger
from ..pii import PiiMasker
from ..sources import CacheManager, SftpSource, build_sftp_credentials, parse_sftp_uri
from ..sources.local import LocalSource
from ..sources.remote import remote_checksum_if_needed
from .output import (
    console,
    err_console,
    error,
    info,
    print_result,
    render_table_str,
    success,
    to_csv,
    to_json,
)

app = typer.Typer(
    name="rakedb",
    help="SQL workbench for large JSON/JSONL, CSV/TSV and Parquet datasets, powered by DuckDB.",
    no_args_is_help=True,
    add_completion=False,
    rich_markup_mode="markdown",
)

log = get_logger("rakedb.cli")

# --------------------------------------------------------------------------
# shared state
# --------------------------------------------------------------------------

class _State:
    config: RakeDBConfig | None = None
    verbose: bool = False


def _cfg() -> RakeDBConfig:
    if _State.config is None:
        _State.config = load_config(os.environ.get("RAKEDB_CONFIG"))
    return _State.config


def _audit() -> AuditLog:
    cfg = _cfg()
    return AuditLog(cfg.audit, cfg.audit_dir)


def _catalog() -> Catalog:
    return Catalog(_cfg().catalog_file)


def _engine(*, date: str | None = None, pattern: str | None = None) -> DuckDBEngine:
    cfg = _cfg()
    cache = CacheManager(cfg.cache_dir, cfg.cache)

    def _resolve(uri: str) -> list[str]:
        from ..sources.resolve import resolve_source_uri
        selection = resolve_source_uri(uri, cache=cache, sftp_config=cfg.sftp, http_config=cfg.http,
                                       date=date, pattern=pattern)
        return [str(p) for p in selection.local_paths]

    return DuckDBEngine(cfg.engine, cfg.json, temp_directory=str(cfg.temp_dir), read_only=True,
                        remote_resolver=_resolve)


def _user() -> str:
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001 - platform-specific lookup may fail
        return "unknown"


# --------------------------------------------------------------------------
# global callback
# --------------------------------------------------------------------------

@app.callback()
def main(
    config: str | None = typer.Option(None, "--config", help="Path to YAML config file."),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Verbose logging."),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="Suppress non-essential output."),
) -> None:
    _State.verbose = verbose
    level = "DEBUG" if verbose else ("WARNING" if quiet else _cfg().log_level if _State.config else "INFO")
    cfg = load_config(config)
    _State.config = cfg
    configure_logging(level=level, json_logs=cfg.log_json)


# --------------------------------------------------------------------------
# version / doctor
# --------------------------------------------------------------------------

@app.command()
def version() -> None:
    """Print version + DuckDB version."""
    import duckdb

    from .. import __version__
    info(f"rakedb {__version__}  (duckdb {duckdb.__version__}, python {sys.version.split()[0]})")


@app.command()
def doctor() -> None:
    """Check environment, DuckDB, cache/catalog dirs, and config."""
    import duckdb

    from .. import __version__
    cfg = _cfg()
    console.print(f"rakedb {__version__}")
    console.print(f"duckdb {duckdb.__version__}; python {sys.version.split()[0]}")
    console.print(f"home={cfg.home_dir}  catalog={cfg.catalog_file}  cache={cfg.cache_dir}")
    try:
        with DuckDBEngine(cfg.engine, cfg.json, temp_directory=str(cfg.temp_dir)) as eng:
            v = eng.query("SELECT 1 AS ok").rows
        console.print(f"duckdb smoke test: {v}")
    except Exception as exc:
        error(f"DuckDB smoke test failed: {exc}")
        raise typer.Exit(1) from exc
    cfg.cache_dir.mkdir(parents=True, exist_ok=True)
    cfg.temp_dir.mkdir(parents=True, exist_ok=True)
    success("Environment OK.")


@app.command()
def clean(
    cache: bool = typer.Option(False, "--cache", help="Clear the download cache (pulled remote files)."),
    staging: bool = typer.Option(False, "--staging", help="Clear staged Parquet."),
    temp: bool = typer.Option(False, "--temp", help="Clear query temp, JSON map cache and cleaned JSONL."),
    all_areas: bool = typer.Option(False, "--all", help="Clear cache, staging and temp (the default)."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show sizes only; remove nothing."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Remove without asking for confirmation."),
) -> None:
    """Remove cache, staging and temporary files to free disk space."""
    from ..maintenance import clear_areas, format_bytes, normalize_keys, storage_areas

    cfg = _cfg()
    keys = normalize_keys(
        (["all"] if all_areas else [])
        + (["cache"] if cache else [])
        + (["staging"] if staging else [])
        + (["temp"] if temp else [])
    )
    areas = [a for a in storage_areas(cfg) if a.key in keys]
    total = sum(a.bytes for a in areas)
    for area in areas:
        console.print(f"{area.label:<22} {format_bytes(area.bytes):>10}  {area.files:>7} files")
        for path in area.paths:
            console.print(f"  [dim]{path}[/dim]")
    console.print(f"{'Total':<22} {format_bytes(total):>10}")
    if dry_run:
        info("Dry run: nothing removed.")
        return
    if total == 0:
        success("Nothing to remove.")
        return
    if not yes and not typer.confirm(f"Remove {format_bytes(total)} of cache/temp files?"):
        info("Nothing removed.")
        return
    outcomes = clear_areas(cfg, sorted(keys))
    freed = sum(o.freed_bytes for o in outcomes)
    success(f"Removed {format_bytes(freed)}.")
    for outcome in outcomes:
        for item in outcome.skipped:
            info(f"[yellow]Kept {item}[/yellow]")


# --------------------------------------------------------------------------
# query
# --------------------------------------------------------------------------

@app.command()
def query(
    sql: str | None = typer.Argument(None, help="SQL query. Omit for interactive mode."),
    source: str | None = typer.Option(None, "--source", "-s", help="Create temp view 'src' from this JSON/JSONL source (glob allowed)."),
    fmt: str = typer.Option("table", "--format", "-f", help="table | json | csv"),
    output: str | None = typer.Option(None, "--output", "-o", help="Write rendered output to file instead of stdout."),
    limit: int = typer.Option(1000, "--limit", "-n", help="Max rows to render."),
    max_rows: int | None = typer.Option(None, "--max-rows", help="Engine cap on returned rows."),
    timeout: float | None = typer.Option(None, "--timeout", help="Statement timeout seconds."),
    strict: bool = typer.Option(False, "--strict", help="Strict JSON: any malformed record aborts."),
    mask_pii: bool = typer.Option(False, "--mask-pii", help="Mask phone/device ids, names and other PII in output."),
    explain: bool = typer.Option(False, "--explain", help="Show DuckDB EXPLAIN plan instead of executing."),
    date: str | None = typer.Option(None, "--date", help="For sftp:// sources: select dumps matching YYYY-MM-DD."),
    remote_pattern: str | None = typer.Option(None, "--pattern", help="For sftp:// sources: remote filename glob."),
    var: list[str] = typer.Option([], "--var", help="DuckDB variable name=value; use getvariable('name'). Repeatable."),  # noqa: B008
    per_file: bool = typer.Option(False, "--per-file", help="Run the query once per source file (isolated, bounded) and tag rows with _rakedb_file."),
    read_only: bool = typer.Option(True, "--read-only/--no-read-only", help="Read-only mode (default on)."),
    no_audit: bool = typer.Option(False, "--no-audit", help="Don't write audit record."),
) -> None:
    """Run SQL. `rakedb query \"SELECT ...\"`. Omit SQL for interactive mode.

    Sources: `read_json_auto('path.jsonl', ...)`, `read_json(...)`, `read_parquet(...)`,
    globs like `read_json_auto('dumps/2026-12-05/*.jsonl')`, or `--source PATH` + `FROM src`.
    """
    cfg = _cfg()
    if strict:
        cfg.json.mode = JsonMode.STRICT.value
    variables: dict[str, str] = {}
    for item in var:
        if "=" not in item:
            error(f"--var expects name=value, got {item!r}")
            raise typer.Exit(2)
        key, value = item.split("=", 1)
        variables[key.strip()] = value
    eng = _engine(date=date, pattern=remote_pattern)
    masker = PiiMasker(cfg.pii, enabled=mask_pii or cfg.pii.enabled)
    audit = _audit()
    try:
        if source:
            from ..engine.engine import JsonRelationOptions
            opts = JsonRelationOptions(mode=JsonMode.STRICT if strict else JsonMode.PERMISSIVE)
            eng.create_view("src", source, options=opts)
            eng.create_view("source", source, options=opts)
        if sql is None:
            _interactive(eng, fmt=fmt, limit=limit, masker=masker, read_only=read_only)
            return
        if explain:
            plan = eng.explain(sql, variables=variables)
            console.print(plan)
            return
        if per_file:
            if not source:
                error("--per-file requires --source (a file, folder, glob, or URI).")
                raise typer.Exit(2)
            # Remote SFTP sources are streamed in bounded windows: each file is
            # downloaded, queried, and released before the next window starts.
            stream = None
            files_iter = None
            total_files = None
            on_file_done = None
            if source.startswith("sftp://"):
                from ..sources.remote import RemoteFileStream
                stream = RemoteFileStream(
                    source, cache=CacheManager(cfg.cache_dir, cfg.cache), sftp_config=cfg.sftp,
                    date=date, pattern=remote_pattern,
                )
                stream.open()
                total_files = stream.total

                def _streamed_files():
                    try:
                        for batch in stream.batches():
                            for local_path in batch:
                                yield str(local_path)
                    finally:
                        stream.close()

                files_iter = _streamed_files()

                def on_file_done(_f):
                    stream.release([_f])
            with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"),
                          BarColumn(), TextColumn("{task.completed}/{task.total}"),
                          console=err_console) as progress:
                task = progress.add_task("Processing files", total=total_files)
                try:
                    pf = eng.query_per_file(
                        source, sql, max_rows=max_rows if max_rows is not None else limit,
                        variables=variables, files=files_iter, total_files=total_files,
                        on_file_done=on_file_done,
                        progress=lambda f, i, n: progress.update(task, total=n, completed=i, description=Path(f).name),
                    )
                finally:
                    if stream is not None:
                        stream.close()
            cols, rows = masker.mask_table(pf.columns, pf.rows)
            if fmt == "json":
                rendered = to_json(cols, rows)
            elif fmt == "csv":
                rendered = to_csv(cols, rows)
            else:
                rendered = render_table_str(cols, rows)
            if output:
                _write_rendered(output, rendered)
                success(f"Wrote {len(rows)} rows to {output}")
            else:
                console.print(rendered)
            err_console.print(f"[dim]{len(rows)} rows from {pf.files_ok}/{pf.files_total} files in {pf.duration_seconds:.2f}s[/dim]")
            for err in pf.errors[:5]:
                err_console.print(f"[yellow]skipped {Path(err['file']).name}: {err['error'][:140]}[/yellow]")
            if not no_audit:
                audit.record(event="query_per_file", sql=sql, source=redact_uri(source),
                             duration_seconds=pf.duration_seconds, row_count=len(rows),
                             status="ok" if not pf.errors else "partial",
                             source_files=[redact_uri(source) or ""] if source else [], user=_user(),
                             extra={"files": pf.files_total, "files_failed": pf.files_failed})
            return
        started = time.perf_counter()
        status = "ok"
        err_msg = None
        row_count: int | None = None
        try:
            result = eng.query(sql, max_rows=max_rows if max_rows is not None else max(limit, 100000), read_only=read_only,
                               timeout_seconds=timeout, variables=variables)
            row_count = result.row_count
        except RakeDBError as exc:
            status = "error"
            err_msg = str(exc)
            raise
        finally:
            duration = time.perf_counter() - started
            if not no_audit:
                audit.record(event="query", sql=sql, source=redact_uri(source), duration_seconds=duration,
                             row_count=row_count if status == "ok" else None, status=status, error=err_msg,
                             source_files=[redact_uri(source) or ""] if source else [], user=_user())
        cols = result.columns
        rows = result.rows[:limit] if limit is not None else result.rows
        cols, rows = masker.mask_table(cols, rows)
        if output:
            rendered = _render(fmt, cols, rows, title=None)
            _write_rendered(output, rendered)
            success(f"Wrote {len(rows)} rows to {output}")
        else:
            _emit(fmt, cols, rows)
        if result.truncated:
            err_console.print(f"[yellow]Note: result truncated to {result.row_count} rows (engine cap).[/yellow]")
        err_console.print(f"[dim]{result.row_count} rows in {result.duration_seconds:.3f}s[/dim]")
    except RakeDBError as exc:
        error(str(exc))
        raise typer.Exit(1) from exc
    finally:
        eng.close()


def _write_rendered(output: str, rendered: str) -> None:
    """Write rendered output without Windows newline translation (CSV stays valid)."""
    with open(output, "w", encoding="utf-8", newline="") as fh:
        fh.write(rendered)


def _render(fmt: str, cols, rows, *, title=None) -> str:
    fmt = fmt.lower()
    if fmt == "json":
        return to_json(cols, rows)
    if fmt == "csv":
        return to_csv(cols, rows)
    from .output import render_table_str
    return render_table_str(cols, rows, title=title)


def _emit(fmt: str, cols, rows, *, title=None) -> None:
    fmt = fmt.lower()
    if fmt == "json":
        console.print(to_json(cols, rows))
    elif fmt == "csv":
        print(to_csv(cols, rows))
    else:
        print_result(cols, rows, title=title)


def _interactive(eng: DuckDBEngine, *, fmt: str, limit: int, masker: PiiMasker, read_only: bool) -> None:
    """Simple interactive SQL REPL."""
    info("rakeDB interactive mode. End statements with ';'. Type \\q or 'quit' to exit. '\\d src' to describe.")
    buf = ""
    audit = _audit()
    while True:
        try:
            line = input("rakedb> " if not buf else "     ... ")
        except (EOFError, KeyboardInterrupt):
            print()
            break
        stripped = line.strip()
        if stripped in {"\\q", "quit", "exit", ".quit"}:
            break
        if stripped.startswith("\\d"):
            target = stripped[2:].strip() or "src"
            try:
                cur = eng.connection.execute(f"DESCRIBE {target}")
                print_result([d[0] for d in cur.description], cur.fetchall())
            except RakeDBError as exc:
                error(str(exc))
            continue
        buf += line + "\n"
        if not stripped.endswith(";"):
            continue
        sql = buf.strip().rstrip(";").strip()
        buf = ""
        if not sql:
            continue
        started = time.perf_counter()
        try:
            result = eng.query(sql, max_rows=max(limit, 1000), read_only=read_only)
            cols, rows = masker.mask_table(result.columns, result.rows[:limit])
            print_result(cols, rows)
            err_console.print(f"[dim]{result.row_count} rows in {result.duration_seconds:.3f}s[/dim]")
            audit.record(event="query", sql=sql, duration_seconds=time.perf_counter() - started,
                         row_count=result.row_count, status="ok", user=_user())
        except RakeDBError as exc:
            error(str(exc))
            audit.record(event="query", sql=sql, duration_seconds=time.perf_counter() - started,
                         status="error", error=str(exc), user=_user())


# --------------------------------------------------------------------------
# explore
# --------------------------------------------------------------------------

@app.command()
def explore(
    path: str = typer.Argument(..., help="JSON/JSONL file, directory, or glob."),
    sample: int = typer.Option(5, "--sample", help="Sample rows to show."),
    nested: bool = typer.Option(True, "--nested/--no-nested", help="Show nested field tree."),
    fmt: str = typer.Option("table", "--format", "-f", help="table | json"),
    strict: bool = typer.Option(False, "--strict", help="Strict JSON mode."),
) -> None:
    """Schema discovery + nested field exploration + sample nested structure."""
    cfg = _cfg()
    eng = _engine()
    if strict:
        cfg.json.mode = JsonMode.STRICT.value
    try:
        from ..engine.engine import JsonRelationOptions
        opts = JsonRelationOptions(mode=JsonMode.STRICT if strict else JsonMode.PERMISSIVE)
        schema = eng.describe_json(path, options=opts, sample_limit=max(sample, 10))
        data = schema.to_dict()
        if cfg.pii.enabled:
            masker = PiiMasker(cfg.pii)
            data["sample_rows"] = [masker.mask_obj(row) for row in data.get("sample_rows", [])]
            schema.sample_rows = data["sample_rows"]
        if fmt == "json":
            console.print_json(json.dumps(data, default=str))
            return
        console.rule(f"[bold]Schema: {path}[/bold]")
        info(f"rows (estimate): {schema.row_count_estimate}")
        print_result(["column", "type"], [[c.name, c.type] for c in schema.columns], title="Top-level columns")
        if nested:
            print_result(["nested path", "kind", "scalar", "nullable"],
                         [[p, _kind(p), "", ""] for p in schema.flat_field_paths()], title="Nested field paths")
            _print_tree(schema)
        if schema.sample_rows:
            shown = schema.sample_rows[:sample]
            console.rule("[bold]Sample nested structure[/bold]")
            console.print_json(json.dumps(shown, default=str))
    except RakeDBError as exc:
        error(str(exc))
        raise typer.Exit(1) from exc
    finally:
        eng.close()


def _kind(path: str) -> str:
    return "array-element" if path.endswith("[]") else ("array" if "[]" in path else "field")


def _print_tree(schema) -> None:
    from rich.tree import Tree
    tree = Tree("[bold]nested[/bold]")
    for node in schema.nested_fields:
        _add_node(tree, node)
    console.print(tree)


def _add_node(parent, node) -> None:
    label = f"{node.name}: {node.kind}"
    if node.scalar_type:
        label += f" ({node.scalar_type})"
    branch = parent.add(label)
    for c in node.children:
        _add_node(branch, c)


@app.command()
def scan(
    path: str = typer.Argument(..., help="JSON/JSONL file, directory, or glob."),
    recursive: bool = typer.Option(True, "--recursive/--no-recursive"),
    schema: bool = typer.Option(True, "--schema/--no-schema", help="Also discover schema."),
    fmt: str = typer.Option("table", "--format", "-f", help="table | json"),
) -> None:
    """Scan + detect JSON/JSONL/CSV files and (dynamically) discover schema. Supports files, folders, globs, multi-file."""
    from ..sources.local import discover_json_files
    try:
        files = discover_json_files(path, recursive=recursive)
    except Exception as exc:
        error(str(exc))
        raise typer.Exit(1) from exc
    total = sum(f.stat().st_size for f in files if f.exists())
    file_rows = [[f.name, str(f), f.stat().st_size if f.exists() else 0] for f in files]
    schema_dict = None
    if schema and files:
        eng = _engine()
        try:
            sch = eng.describe_json(path, options=JsonRelationOptions(mode=JsonMode.PERMISSIVE), sample_limit=10)
            schema_dict = sch.to_dict()
        except RakeDBError as exc:
            error(f"Schema discovery failed: {exc}")
        finally:
            eng.close()
    if fmt == "json":
        console.print_json(json.dumps({"source": path, "file_count": len(files), "total_size_bytes": total,
                                        "files": [{"name": f.name, "path": str(f)} for f in files],
                                        "schema": schema_dict}, default=str))
        return
    info(f"{len(files)} source file(s), {total} bytes total")
    print_result(["name", "path", "size"], file_rows, title="Detected source files")
    if schema_dict:
        print_result(["column", "type"], [[c["name"], c["type"]] for c in schema_dict["columns"]], title="Top-level columns")
        print_result(["nested path"], [[p] for p in _flat_paths(schema_dict["nested_fields"])], title="Nested field paths")


def _flat_paths(nodes: list[dict]) -> list[str]:
    out: list[str] = []
    for n in nodes:
        out.append(n["path"])
        out.extend(_flat_paths(n.get("children", [])))
    return out


# --------------------------------------------------------------------------
# pull (SFTP)
# --------------------------------------------------------------------------

@app.command()
def pull(
    uri: str = typer.Argument(..., help="sftp://[user@]host[:port]/remote/path (or local directory)."),
    date: str | None = typer.Option(None, "--date", help="Select dumps matching date YYYY-MM-DD (folder or filename)."),
    pattern: str | None = typer.Option(None, "--pattern", help="Glob filter e.g. '*.jsonl'."),
    recursive: bool = typer.Option(True, "--recursive/--no-recursive", help="Recurse into subdirectories."),
    username: str | None = typer.Option(None, "--username", "-u", help="SFTP username."),
    password_env: str | None = typer.Option(None, "--password-env", help="Name of env var holding password (never plaintext)."),
    private_key: str | None = typer.Option(None, "--private-key", help="Path to SSH private key file."),
    key_passphrase_env: str | None = typer.Option(None, "--key-passphrase-env", help="Env var name for key passphrase."),
    known_hosts: str | None = typer.Option(None, "--known-hosts", help="known_hosts file."),
    no_strict_host_key: bool = typer.Option(False, "--no-strict-host-key", help="Disable host key verification (INSECURE)."),
    output: str | None = typer.Option(None, "--output", "-o", help="Local cache directory."),
    no_cache: bool = typer.Option(False, "--no-cache", help="Don't use local cache."),
    mode: str = typer.Option("direct", "--mode",
                             help="direct | auto | stage. `stage` converts each file to compact Parquet and "
                                  "deletes the raw file, so disk stays bounded for huge remote sets."),
) -> None:
    """Pull/cache remote dump directories from SFTP into a local cache (resumable, verified, skip-unchanged)."""
    cfg = _cfg()
    out_dir = Path(output) if output else cfg.cache_dir / cfg.cache.sftp_prefix
    out_dir.mkdir(parents=True, exist_ok=True)
    cache = CacheManager(cfg.cache_dir, cfg.cache)
    audit = _audit()
    started = time.perf_counter()

    # HTTP/URL sources
    if uri.startswith(("http://", "https://")):
        from ..sources.resolve import resolve_source_uri
        try:
            selection = resolve_source_uri(uri, cache=cache, http_config=cfg.http, date=date, pattern=pattern,
                                           recursive=recursive)
        except RakeDBError as exc:
            error(str(exc))
            raise typer.Exit(1) from exc
        for p in selection.local_paths:
            print_result(["cached file", "size"], [[str(p), p.stat().st_size if p.exists() else 0]], title=None)
        success(f"Pulled {selection.pulled} file(s); skipped {selection.skipped} unchanged. Cache: {selection.local_directory}")
        return

    # local directory passthrough
    if not uri.startswith("sftp://"):
        src = LocalSource()
        files = src.list_files(uri, recursive=recursive, pattern=pattern, date=date)
        info(f"{len(files)} local files match.")
        for f in files:
            print_result(["path", "size"], [[f.path, f.size]], title=None)
        return

    parsed = parse_sftp_uri(uri)
    user = username or parsed.username or os.environ.get("RAKEDB_SFTP_USERNAME") or ""
    cred = build_sftp_credentials(
        username=user, password_env=password_env or cfg.sftp.password_env or None,
        password_keyring_service=cfg.sftp.password_keyring_service or None,
        private_key_path=private_key or cfg.sftp.private_key_path or None,
        private_key_passphrase_env=key_passphrase_env or cfg.sftp.private_key_passphrase_env or None,
    )

    # Bounded streaming/staging: keep only a small raw window on disk and land
    # each file as compact Parquet, deleting the raw copy after it is committed.
    if mode in {"auto", "stage"}:
        from ..sources.resolve import resolve_source_uri
        try:
            with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"),
                          BarColumn(), TextColumn("{task.completed}/{task.total}"),
                          TimeElapsedColumn(), console=err_console) as progress:
                task = progress.add_task(f"Staging {mode}", total=None)
                selection = resolve_source_uri(
                    uri, cache=cache, sftp_config=cfg.sftp, credentials=cred,
                    date=date, pattern=pattern, recursive=recursive, mode=mode,
                    staging_dir=str(cfg.staging_dir), engine_config=cfg.engine,
                    progress=lambda _f, i, n: progress.update(task, total=n, completed=i),
                )
        except RakeDBError as exc:
            audit.record(event="pull", source=redact_uri(uri), duration_seconds=time.perf_counter() - started,
                         status="error", error=str(exc), user=_user(), extra={"mode": mode})
            error(str(exc))
            raise typer.Exit(1) from exc
        staged = getattr(selection, "staged", 0)
        rows = getattr(selection, "rows", 0)
        audit.record(event="pull", source=redact_uri(uri), duration_seconds=time.perf_counter() - started,
                     status="ok", extra={"mode": mode, "staged": staged, "rows": rows,
                                         "pulled": selection.pulled, "date": date}, user=_user())
        success(
            f"Staged {staged} file(s) to Parquet ({rows} rows); raw files released. "
            f"Query source: {selection.local_directory}"
        )
        return

    remote_path = parsed.path
    source = SftpSource(
        host=parsed.host, port=parsed.port or cfg.sftp.port, credentials=cred,
        timeout_seconds=cfg.sftp.timeout_seconds, known_hosts_path=known_hosts or cfg.sftp.known_hosts_path or None,
        strict_host_key_checking=not no_strict_host_key and cfg.sftp.strict_host_key_checking,
        max_retries=cfg.sftp.max_retries, retry_backoff_seconds=cfg.sftp.retry_backoff_seconds,
        verify_checksum=cfg.sftp.verify_checksum,
    )
    pulled = 0
    skipped = 0
    try:
        with source, Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"),
                              BarColumn(), TimeElapsedColumn(), console=err_console) as progress:
            files = source.list_files(remote_path, recursive=recursive, pattern=pattern, date=date)
            # Refuse to start a direct pull that would cross the reserve; the
            # message points at --mode stage for datasets larger than the disk.
            cache.ensure_free_space(sum(f.size for f in files), directory=out_dir)
            task = progress.add_task(f"Pulling {len(files)} files", total=len(files))
            try:
                for index, info_obj in enumerate(files, start=1):
                    rel = info_obj.path[len(remote_path.rstrip('/')):].lstrip('/') if info_obj.path.startswith(remote_path.rstrip('/')) else info_obj.name
                    dest = out_dir / rel
                    key = f"sftp://{parsed.host}{info_obj.path}"
                    remote_sum = remote_checksum_if_needed(
                        cache, key, size=info_obj.size, mtime=info_obj.mtime,
                        checksum=partial(source.remote_checksum, info_obj.path)
                        if cfg.sftp.verify_checksum else None)
                    if not no_cache and cache.is_unchanged(key, source_size=info_obj.size,
                                                          source_mtime=info_obj.mtime,
                                                          source_checksum=remote_sum) and dest.exists():
                        skipped += 1
                        cache.touch(key, save=False)
                        progress.advance(task)
                        continue
                    source.download(info_obj.path, dest, resume=True)
                    if not no_cache:
                        cache.store(key, dest, source_path=info_obj.path, source_size=info_obj.size,
                                    source_mtime=info_obj.mtime, source_checksum=remote_sum, save=False)
                    pulled += 1
                    if not no_cache and index % 100 == 0:
                        cache.flush()
                    progress.advance(task)
            finally:
                if not no_cache:
                    cache.flush()
        audit.record(event="pull", source=redact_uri(uri), duration_seconds=time.perf_counter() - started,
                     status="ok", extra={"pulled": pulled, "skipped": skipped, "date": date}, user=_user())
        success(f"Pulled {pulled} file(s); skipped {skipped} unchanged. Cache: {out_dir}")
    except RakeDBError as exc:
        audit.record(event="pull", source=redact_uri(uri), duration_seconds=time.perf_counter() - started,
                     status="error", error=str(exc), user=_user())
        error(str(exc))
        raise typer.Exit(1) from exc


def _redact_uri(uri: str) -> str:
    """Backward-compatible alias for :func:`rakedb.audit.redact_uri`."""
    return redact_uri(uri) or ""


# --------------------------------------------------------------------------
# convert
# --------------------------------------------------------------------------

@app.command()
def convert(
    path: str = typer.Argument(..., help="JSON/JSONL file or directory (recursive)."),
    output: str | None = typer.Option(None, "--output", "-o", help="Output Parquet directory."),
    pattern: str = typer.Option("*.jsonl", "--pattern", help="Filename glob when path is a directory."),
    compression: str = typer.Option("zstd", "--compression", help="Parquet compression."),
    no_partition: bool = typer.Option(False, "--no-partition", help="Disable Hive dt= partitioning."),
    partition_by_date: bool = typer.Option(True, "--partition-by-date/--no-partition-by-date"),
    date_source: str = typer.Option("filename", "--date-source", help="filename | record | mtime"),
    record_date_field: str = typer.Option("", "--record-date-field", help="Field for date when date_source=record."),
    strict: bool = typer.Option(False, "--strict", help="Strict JSON mode."),
    background: bool = typer.Option(False, "--background", help="Run in background; return immediately."),
    schedule: str | None = typer.Option(None, "--schedule", help="Run as scheduler: daily | hourly | off."),
    concurrency: int = typer.Option(4, "--concurrency", help="Parallel files."),
) -> None:
    """Convert JSON/JSONL dumps to partitioned Parquet (Hive-style dt=...) for faster repeated queries."""
    cfg = _cfg()
    out = Path(output) if output else cfg.parquet_dir
    out.mkdir(parents=True, exist_ok=True)
    conv_cfg = cfg.converter
    conv_cfg.compression = compression
    conv_cfg.partition_by_date = partition_by_date and not no_partition
    conv_cfg.date_source = date_source
    conv_cfg.record_date_field = record_date_field
    conv_cfg.max_concurrent_files = concurrency
    json_cfg = cfg.json
    json_cfg.mode = JsonMode.STRICT.value if strict else JsonMode.PERMISSIVE.value
    catalog = _catalog()

    src = Path(path).expanduser()
    if src.is_dir():
        sources = sorted([p for p in src.rglob("*") if p.is_file() and p.match(pattern) and not p.name.endswith(".part")])
    else:
        sources = [src]
    if not sources:
        error(f"No files matching {pattern!r} under {path}")
        raise typer.Exit(1)

    if schedule and schedule != "off":
        interval = 3600.0 if schedule == "hourly" else 86400.0
        sched = ConversionScheduler(converter_config=conv_cfg, json_config=json_cfg,
                                    input_directories=[str(src if src.is_dir() else src.parent)],
                                    output_directory=str(out), interval_seconds=interval)
        info(f"Starting conversion scheduler ({schedule}); Ctrl-C to stop. Output: {out}")
        # start() already runs an immediate first pass; do not call run_once() again
        # (doing so raced the scheduler thread and could convert the same files twice).
        sched.start()
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            sched.stop()
        return

    started = time.perf_counter()
    audit = _audit()

    def _print_progress(res):
        info(f"  {Path(res.source_path).name}: {res.rows_out} rows -> {res.output_path}")

    def _summarise(results: list) -> None:
        total_in = sum(r.rows_in for r in results)
        total_out = sum(r.rows_out for r in results)
        success(f"Converted {len(results)} file(s): {total_in} -> {total_out} rows "
                f"in {time.perf_counter()-started:.2f}s -> {out}")
        audit.record(event="convert", source=str(src),
                     duration_seconds=time.perf_counter() - started, status="ok", user=_user())
        info(f"Query with: SELECT * FROM read_parquet('{out}/**/*.parquet', hive_partitioning=true)")

    if background:
        handle = convert_paths(sources, out, converter_config=conv_cfg, json_config=json_cfg, catalog=catalog,
                               background=True, progress=_print_progress, max_concurrent_files=concurrency)
        success(f"Conversion started for {len(sources)} file(s) -> {out} "
                "(progress follows; use --schedule for a detached daemon)")

        def _finish() -> None:
            try:
                _summarise(handle.wait())  # type: ignore[union-attr]
            except Exception as exc:  # noqa: BLE001 - background failures must not crash silently
                error(f"Background conversion failed: {exc}")
            finally:
                catalog.close()

        # Non-daemon: the interpreter waits for the conversion to finish, but the
        # CLI call itself returns immediately instead of blocking on every file.
        threading.Thread(target=_finish, name="rakedb-convert-watch", daemon=False).start()
        return

    from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), BarColumn(),
                  TextColumn("{task.completed}/{task.total}"), TimeElapsedColumn(), console=err_console) as progress:
        task = progress.add_task(f"Converting {len(sources)} file(s)", total=len(sources))

        def _progress(res):
            _print_progress(res)
            progress.advance(task)

        results = convert_paths(sources, out, converter_config=conv_cfg, json_config=json_cfg, catalog=catalog,
                                background=False, progress=_progress, max_concurrent_files=concurrency)
    _summarise(results)  # type: ignore[arg-type]
    catalog.close()


# --------------------------------------------------------------------------
# export
# --------------------------------------------------------------------------

@app.command()
def export(
    sql: str = typer.Argument(..., help="Read-only SQL query."),
    output: str = typer.Argument(..., help="Output file."),
    fmt: str | None = typer.Option(None, "--format", "-f", help="csv | json | parquet | excel (inferred from extension)."),
    source: str | None = typer.Option(None, "--source", "-s", help="Create temp view 'src'."),
    mask_pii: bool = typer.Option(False, "--mask-pii", help="Mask PII. Note: CSV/Parquet/Excel exports are not masked at rest; use masked query."),
    csv_delimiter: str = typer.Option(",", "--csv-delimiter"),
    compression: str = typer.Option("zstd", "--compression"),
) -> None:
    """Export query results to CSV, JSON, Parquet, or Excel. Streams; read-only."""
    out = Path(output)
    chosen = normalize_format(fmt or out.suffix.lstrip(".") or "csv")
    cfg = _cfg()
    eng = _engine()
    started = time.perf_counter()
    try:
        if source:
            eng.create_view("src", source)
        final_sql = sql
        if mask_pii or cfg.pii.enabled:
            # wrap query; apply masking by exporting via streaming masked renderer for text formats
            masker = PiiMasker(cfg.pii, enabled=True)
            if chosen in ("csv", "json", "excel"):
                count = _export_masked(eng, final_sql, out, chosen, masker, csv_delimiter=csv_delimiter)
            else:
                # parquet cannot carry masking reliably; refuse to silently leak PII
                error("PII masking is not supported for Parquet export; export masked CSV/JSON/Excel or query with masked columns.")
                raise typer.Exit(1)
        else:
            count = eng.export(final_sql, out, fmt=chosen, csv_delimiter=csv_delimiter, compression=compression)
        success(f"Exported {count} rows to {out} ({chosen})")
        _audit().record(event="export", sql=sql, source=redact_uri(source), duration_seconds=time.perf_counter() - started,
                        row_count=count, status="ok", source_files=[redact_uri(source) or ""] if source else [], user=_user())
    except RakeDBError as exc:
        error(str(exc))
        raise typer.Exit(1) from exc
    finally:
        eng.close()


def _export_masked(eng: DuckDBEngine, sql: str, out: Path, chosen: str, masker: PiiMasker, *, csv_delimiter: str) -> int:
    from ..engine.masked import export_masked
    return export_masked(eng, sql, out, chosen, masker, csv_delimiter=csv_delimiter)


# --------------------------------------------------------------------------
# catalog
# --------------------------------------------------------------------------

catalog_app = typer.Typer(help="Inspect + manage the file/schema/partition catalog.")
app.add_typer(catalog_app, name="catalog")


@catalog_app.command("scan")
def catalog_scan(path: str, source: str = "local", pattern: str | None = None, recursive: bool = True) -> None:
    """Scan a directory and record files in the catalog."""
    cat = _catalog()
    src = LocalSource()
    files = src.list_files(path, recursive=recursive, pattern=pattern)
    from ..catalog import FileRecord
    for f in files:
        cat.upsert_file(FileRecord(source=source, path=f.path, name=f.name, size=f.size, mtime=f.mtime, origin=path))
    success(f"Cataloged {len(files)} files.")
    cat.close()


@catalog_app.command("list")
def catalog_list(source: str | None = None, limit: int = 1000, fmt: str = "table") -> None:
    cat = _catalog()
    rows = cat.list_files(source=source, limit=limit)
    if fmt == "json":
        console.print_json(json.dumps(rows, default=str))
    else:
        cols = ["source", "name", "path", "size", "format", "row_count", "last_seen"]
        print_result(cols, [[r.get(c) for c in cols] for r in rows], title="Catalog files")
    cat.close()


@catalog_app.command("partitions")
def catalog_partitions(source: str | None = None) -> None:
    cat = _catalog()
    rows = cat.list_partitions(source_path=source)
    print_result(["parquet_path", "source_path", "partition", "row_count"],
                 [[r["parquet_path"], r["source_path"], r["partition_json"], r["row_count"]] for r in rows], title="Partitions")
    cat.close()


@catalog_app.command("conversions")
def catalog_conversions(source: str | None = None, status: str | None = None) -> None:
    cat = _catalog()
    rows = cat.list_conversions(source_path=source, status=status)
    print_result(["source_path", "output_path", "status", "rows_in", "rows_out", "error"],
                 [[r["source_path"], r["output_path"], r["status"], r["rows_in"], r["rows_out"], r["error"]] for r in rows],
                 title="Conversions")
    cat.close()


# --------------------------------------------------------------------------
# audit
# --------------------------------------------------------------------------

@app.command()
def audit(n: int = typer.Option(50, "--n", help="Show last N audit records."), fmt: str = typer.Option("table", "--format", "-f")) -> None:
    """Show the append-only query audit log."""
    records = _audit().tail(n)
    if fmt == "json":
        console.print_json(json.dumps(records, default=str))
    else:
        cols = ["timestamp_iso", "event", "user", "status", "duration_seconds", "row_count", "source", "sql"]
        print_result(cols, [[r.get(c) for c in cols] for r in records], title="Audit log")


# --------------------------------------------------------------------------
# web
# --------------------------------------------------------------------------

@app.command()
def web(
    host: str | None = typer.Option(None, "--host"),
    port: int | None = typer.Option(None, "--port"),
    auth: bool = typer.Option(False, "--auth", help="Require authentication."),
) -> None:
    """Launch the FastAPI + HTMX web UI."""
    from ..web.app import run
    cfg = _cfg()
    if auth:
        cfg.web.auth_enabled = True
    run(host=host or cfg.web.host, port=port or cfg.web.port, config=cfg)


def main_entry() -> None:
    try:
        app()
    except RakeDBError as exc:
        error(str(exc))
        sys.exit(1)


if __name__ == "__main__":
    main_entry()








