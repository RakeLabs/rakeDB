"""FastAPI + HTMX web app.

Server-side pagination, read-only SQL, schema/file/date browsing, one-click
exports, query history, authentication, audit. No heavy SPA.
"""

import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Annotated
from urllib.parse import parse_qsl, unquote, urlencode, urlparse, urlsplit, urlunsplit
from urllib.request import url2pathname

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.background import BackgroundTask

from ..audit import AuditLog
from ..config import RakeDBConfig, load_config
from ..engine import DuckDBEngine
from ..engine.engine import JsonRelationOptions
from ..engine.export import normalize_format
from ..engine.jsonio import JsonMode
from ..engine.masked import export_masked
from ..engine.pagination import PageRequest, wrap_count, wrap_query_for_page
from ..exceptions import QueryCancelledError, RakeDBError, SourceError, SourceNotFoundError
from ..pii import PiiMasker
from ..settings import baseline_of
from ..sources.credentials import (
    DEFAULT_KEYRING_SERVICE,
    SftpCredentials,
    delete_keyring_password,
    keyring_account,
    save_keyring_password,
)
from ..sources.local import build_local_source, split_local_options
from ..sources.remote import build_sftp_uri, parse_sftp_location
from .auth import make_auth_dependency
from .docs import (
    ASSET_SUFFIXES,
    breadcrumbs,
    docs_root,
    nav_tree,
    neighbours,
    render_doc,
    resolve_path,
    search_docs,
)
from .remote_query import (
    STREAM_ROW_CAP,
    choose_mode,
    classify_query,
    is_remote_source,
    is_single_row_aggregate,
    split_outer_limit,
)

_HERE = Path(__file__).parent
templates = Jinja2Templates(directory=str(_HERE / "templates"))


def _local_time(value) -> str:
    """Render a unix timestamp in the user's local time (never a raw epoch)."""
    if value in (None, ""):
        return "never"
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return str(value)
    import datetime
    return datetime.datetime.fromtimestamp(ts).astimezone().strftime("%Y-%m-%d %H:%M")


templates.env.filters["localtime"] = _local_time


def _human_size(value) -> str:
    try:
        size = float(value or 0)
    except (TypeError, ValueError):
        return str(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


templates.env.filters["human_size"] = _human_size

_NUMERIC_TYPES = {
    "TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT",
    "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT", "UHUGEINT",
    "DECIMAL", "NUMERIC", "DOUBLE", "FLOAT", "REAL",
}


def _is_numeric_type(value) -> bool:
    """True for DuckDB numeric types (INTERVAL must not count as an INT)."""
    return str(value or "").upper().split("(")[0].strip() in _NUMERIC_TYPES

# All third-party assets are vendored under web/static/vendor, so no external
# origin is allowed. The server-rendered pages still use inline bootstrap
# scripts/styles and HTMX/CodeMirror need eval, hence 'unsafe-inline'/'unsafe-eval'.
# Keep this as the tightening target if the inline scripts are moved to files.
_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; "
    "font-src 'self' data:; "
    "img-src 'self' data:; connect-src 'self'; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)


def _origin_matches(url: str, host: str) -> bool:
    parsed = urlparse(url)
    if not parsed.netloc:
        return False
    return parsed.netloc.lower() == host.lower()


def _same_origin(request: Request) -> bool:
    """CSRF defence for browser form posts: reject cross-site Origin/Referer.

    Non-browser clients (curl/automation) send neither header and are allowed;
    the auth dependency still applies. Opaque origins (``null``) are rejected.
    """
    host = request.headers.get("host", "")
    origin = request.headers.get("origin")
    if origin:
        return _origin_matches(origin, host)
    referer = request.headers.get("referer")
    if referer:
        return _origin_matches(referer, host)
    return True


def _glob_base(path: str) -> Path:
    """Best-effort local base for a path/glob, used by access allowlists."""
    cut = len(path)
    for index, char in enumerate(path):
        if char in "*?[":
            cut = index
            break
    base = path[:cut].rstrip("/\\") or "."
    return Path(base).expanduser().resolve()


def _local_path_from_uri(uri: str) -> Path | None:
    try:
        parsed = urlparse(uri)
    except ValueError:
        return None
    if parsed.scheme != "file":
        return None
    return Path(url2pathname(unquote(parsed.path))).expanduser().resolve()


def create_app(config: RakeDBConfig | None = None) -> FastAPI:
    cfg = config or load_config(os.environ.get("RAKEDB_CONFIG"))
    # Baseline = YAML + environment + defaults, before persisted settings
    # overrides. Settings submitted from the UI are compared against it.
    baseline = baseline_of(cfg)
    if baseline is None:
        import copy as _copy
        baseline = _copy.deepcopy(cfg)
    app = FastAPI(
        title=cfg.web.title,
        version="1.0.0",
        description="rakeDB web API",
        # /api/docs and /api/openapi.json are served by our own routes below:
        # the default Swagger UI loads assets from a public CDN, which is
        # blocked by the app's same-origin Content-Security-Policy and does
        # not work on isolated networks.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.config = cfg
    app.state.auth = make_auth_dependency(cfg.web)
    audit = AuditLog(cfg.audit, cfg.audit_dir)
    masker = PiiMasker(cfg.pii)
    # Running queries, so the UI can stop one: run id -> engine + cancel event.
    runs: dict[str, dict] = {}
    runs_lock = threading.Lock()
    # Remote listings are cached briefly: the scan and schema panels both ask
    # for the same directory on page load and a remote walk is expensive.
    listing_cache: dict[str, tuple[float, list]] = {}
    listing_lock = threading.Lock()
    listing_fetch_lock = threading.Lock()
    listing_ttl = 60.0
    # Credentials entered in the UI for this server process only (never stored).
    ephemeral_credentials: dict[str, SftpCredentials] = {}
    credentials_lock = threading.Lock()

    @app.middleware("http")
    async def security_middleware(request: Request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"} and not _same_origin(request):
            return JSONResponse({"detail": "Cross-origin request rejected."}, status_code=403)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Content-Security-Policy", _CSP)
        return response

    def _ensure_source_allowed(src: str) -> None:
        """Enforce optional source/host allowlists (opt-in via WebConfig)."""
        if not src:
            return
        roots = [Path(r).expanduser().resolve() for r in cfg.web.allowed_source_roots]
        hosts = {h.strip().lower().rstrip(".") for h in cfg.web.allowed_remote_hosts if h.strip()}
        try:
            parsed = urlparse(src)
        except ValueError:
            parsed = None
        if parsed is not None and parsed.scheme and parsed.netloc and parsed.scheme != "file":
            hostname = parsed.hostname
            if parsed.scheme == "sftp":
                # Same host inference as the SFTP parser (email-style login with
                # the host omitted), so the allowlist checks the host we'd use.
                try:
                    hostname = parse_sftp_location(src).host
                except RakeDBError:
                    pass
            if hosts and (hostname or "").lower().rstrip(".") not in hosts:
                raise HTTPException(status_code=403, detail=f"Remote host is not allowed: {hostname or ''}")
            return
        local_src, _local_opts = split_local_options(src)
        local = _local_path_from_uri(src) if src.startswith("file://") else _glob_base(local_src)
        if local is not None and roots and not any(local == root or root in local.parents for root in roots):
            raise HTTPException(status_code=403, detail=f"Source path is outside the allowed roots: {local}")

    def _schema_dict(sch) -> dict:
        data = sch.to_dict()
        if cfg.pii.enabled:
            data["sample_rows"] = [masker.mask_obj(row) for row in data.get("sample_rows", [])]
        return data

    def _storage_context(*, message: str = "", error: str = "", kind: str = "") -> dict:
        """Template context for the cache/temp card (sizes measured on demand)."""
        from ..maintenance import format_bytes, storage_areas
        areas = storage_areas(cfg)
        return {
            "storage": areas,
            "storage_total": sum(a.bytes for a in areas),
            "storage_total_files": sum(a.files for a in areas),
            "storage_message": message,
            "storage_error": error,
            "storage_cleared": kind,
            "fmt_bytes": format_bytes,
        }

    def _settings_context(*, user: str = "", submitted: dict[str, str] | None = None,
                          message: str = "", error: str = "") -> dict:
        """Template context for the Settings page (fields + live storage sizes)."""
        from ..settings import describe_settings, settings_summary
        context = {
            "title": "Settings",
            "user": user,
            "home_dir": str(cfg.home_dir),
            "sections": describe_settings(cfg, baseline, submitted=submitted),
            "summary": settings_summary(cfg, baseline),
            "message": message,
            "error": error,
        }
        context.update(_storage_context())
        return context

    def _keyring_service() -> str:
        return cfg.sftp.password_keyring_service or DEFAULT_KEYRING_SERVICE

    def _sftp_keyring_account(config: dict) -> str | None:
        """Keyring account for a saved SFTP endpoint, or None if it is invalid."""
        try:
            loc = parse_sftp_location(build_sftp_uri(
                str(config.get("host") or ""), str(config.get("remote_path") or "/"),
                port=int(config.get("port") or 22), username=config.get("username") or None))
        except RakeDBError:
            return None
        return keyring_account(host=loc.host, port=loc.port, username=loc.username or "")

    static_dir = _HERE / "static"
    static_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    # Browsers cache static assets aggressively; a content hash in the URL
    # means a stylesheet change is always picked up on the next page load.
    import hashlib
    try:
        asset_version = hashlib.sha1((static_dir / "rakedb.css").read_bytes()).hexdigest()[:10]
    except OSError:
        asset_version = "1"
    templates.env.globals["asset_version"] = asset_version

    def _remote_resolver(uri: str) -> list[str]:
        from ..sources.cache import CacheManager
        from ..sources.resolve import resolve_source_uri
        try:
            _ensure_source_allowed(uri)
        except HTTPException as exc:
            raise SourceError(str(exc.detail)) from exc
        cache = CacheManager(cfg.cache_dir, cfg.cache)
        selection = resolve_source_uri(uri, cache=cache, sftp_config=cfg.sftp, http_config=cfg.http,
                                       allowed_hosts=cfg.web.allowed_remote_hosts)
        return [str(p) for p in selection.local_paths]

    def engine() -> DuckDBEngine:
        eng_cfg = cfg.engine
        if cfg.web.query_timeout_seconds and not eng_cfg.statement_timeout_seconds:
            # Bound web queries so one request cannot pin a worker forever.
            from dataclasses import replace
            eng_cfg = replace(eng_cfg, statement_timeout_seconds=cfg.web.query_timeout_seconds)
        return DuckDBEngine(eng_cfg, cfg.json, temp_directory=str(cfg.temp_dir), read_only=True,
                            remote_resolver=_remote_resolver)

    def _json_options() -> JsonRelationOptions:
        """JSON read options from the live configuration (Settings page).

        Built per request so a saved setting applies to the next query; the
        defaults match the previous hard-coded permissive behaviour.
        """
        return JsonRelationOptions(
            mode=JsonMode(str(cfg.json.mode).lower()),
            union_by_name=cfg.json.union_by_name,
            null_padding=cfg.json.null_padding,
            case_insensitive_keys=cfg.json.case_insensitive_keys,
        )

    def source_for(requested: str | None) -> str:
        src = requested or ""
        if not src:
            raise HTTPException(status_code=400, detail="No source selected. Pick a connection or enter a path.")
        _ensure_source_allowed(src)
        return src

    # --------------------------------------------------- running-query control
    def _register_run(run_id: str, eng: DuckDBEngine, cancel: threading.Event) -> None:
        if not run_id:
            return
        with runs_lock:
            runs[run_id] = {
                "engine": eng, "cancel": cancel, "started": time.perf_counter(),
                "progress": {"phase": "starting", "done": 0, "total": 0, "note": ""},
            }

    def _unregister_run(run_id: str) -> None:
        if not run_id:
            return
        with runs_lock:
            runs.pop(run_id, None)

    def _set_progress(run_id: str, **fields) -> None:
        """Publish live progress for the editor's status line (best effort)."""
        if not run_id:
            return
        with runs_lock:
            run = runs.get(run_id)
            if run is not None:
                run["progress"].update(fields)

    # Finished results are kept briefly by run id so leaving the editor (or
    # reloading it) does not lose a query that was running: the editor
    # re-attaches to the run and fetches the result when it comes back.
    recent_results: dict[str, dict] = {}
    RECENT_TTL_SECONDS = 1800
    RECENT_MAX_RESULTS = 8
    RECENT_MAX_BYTES = 2_000_000

    def _remember_result(run_id: str, response) -> None:
        if not run_id:
            return
        try:
            html = response.body.decode("utf-8")
        except (AttributeError, UnicodeDecodeError):
            return
        if len(html) > RECENT_MAX_BYTES:
            return
        now = time.time()
        with runs_lock:
            recent_results[run_id] = {"html": html, "at": now}
            for key, value in list(recent_results.items()):
                if now - value["at"] > RECENT_TTL_SECONDS:
                    recent_results.pop(key, None)
            while len(recent_results) > RECENT_MAX_RESULTS:
                oldest = min(recent_results, key=lambda k: recent_results[k]["at"])
                recent_results.pop(oldest)

    # ------------------------------------------------------- remote discovery
    def _remote_listing(src: str) -> list:
        """List a remote selection without downloading anything (cached briefly)."""
        # The scan and schema panels load together; serialise the walk so the
        # second request reuses the first one's listing instead of walking twice.
        with listing_fetch_lock:
            now = time.monotonic()
            with listing_lock:
                hit = listing_cache.get(src)
                if hit and now - hit[0] < listing_ttl:
                    return hit[1]
            if src.startswith("sftp://"):
                from ..sources.remote import list_remote_files
                _loc, files = list_remote_files(src, sftp_config=cfg.sftp,
                                                credentials=_credentials_for(src))
            elif src.startswith(("http://", "https://")):
                from ..sources.http import HttpSource, http_auth_headers
                source = HttpSource(timeout_seconds=cfg.http.timeout_seconds,
                                    max_retries=cfg.http.max_retries,
                                    retry_backoff_seconds=cfg.http.retry_backoff_seconds,
                                    verify_tls=cfg.http.verify_tls, headers=http_auth_headers(cfg.http),
                                    max_listing_files=cfg.http.max_listing_files,
                                    allowed_hosts=cfg.web.allowed_remote_hosts)
                try:
                    files = source.list_files(src, recursive=True)
                finally:
                    source.close()
            else:
                return []
            with listing_lock:
                listing_cache[src] = (time.monotonic(), files)
                # The cache is keyed by source string and otherwise unbounded:
                # drop expired entries and keep only the most recent ones so a
                # long-running server cannot grow without limit.
                for key, (at, _files) in list(listing_cache.items()):
                    if now - at >= listing_ttl:
                        listing_cache.pop(key, None)
                while len(listing_cache) > 64:
                    oldest = min(listing_cache, key=lambda k: listing_cache[k][0])
                    listing_cache.pop(oldest, None)
            return files

    def _credentials_for(src: str) -> SftpCredentials | None:
        with credentials_lock:
            return ephemeral_credentials.get(src)

    def _remote_summary(src: str) -> dict:
        try:
            files = _remote_listing(src)
        except RakeDBError as exc:
            return {"files": [], "count": 0, "total_size_bytes": 0, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - surface transport errors in the panel
            return {"files": [], "count": 0, "total_size_bytes": 0,
                    "error": f"{type(exc).__name__}: {exc}"}
        return {"files": files, "count": len(files),
                "total_size_bytes": sum(f.size for f in files), "error": None}

    def _describe_remote_head(src: str, files: list) -> dict:
        """Describe the schema by reading only the first remote file (bounded)."""
        from ..sources.cache import CacheManager
        from ..sources.remote import RemoteFileStream
        options = _json_options()
        eng = engine()
        try:
            if src.startswith("sftp://"):
                stream = RemoteFileStream(src, cache=CacheManager(cfg.cache_dir, cfg.cache),
                                          sftp_config=cfg.sftp, credentials=_credentials_for(src),
                                          files=files[:1], window_files=1)
                stream.open()
                try:
                    batch = next(iter(stream.batches()))
                    local = batch[0]
                    sch = eng.describe_json(str(local), options=options, sample_limit=10)
                    stream.release([local])
                finally:
                    stream.close()
            else:
                from ..sources.resolve import resolve_http_source
                selection = resolve_http_source(src, cache=CacheManager(cfg.cache_dir, cfg.cache),
                                                http_config=cfg.http,
                                                allowed_hosts=cfg.web.allowed_remote_hosts,
                                                files=files[:1])
                sch = eng.describe_json(str(selection.local_paths[0]), options=options, sample_limit=10)
        finally:
            eng.close()
        data = _schema_dict(sch)
        data["source"] = src
        return data

    def _remote_json_preview(src: str, file: str) -> dict:
        """List a remote source without downloading, then preview exactly one file.

        The single-file fetch happens only because the user pressed Load for a
        chosen file; listing alone never downloads.
        """
        from ..jsonpreview import preview_payload
        from ..sources.cache import CacheManager
        summary = _remote_summary(src)
        if summary["error"]:
            raise RakeDBError(summary["error"])
        files = summary["files"]
        if not files:
            raise SourceNotFoundError(f"No files found at {src}")
        names = [f.path for f in files]
        chosen_path = file or names[0]
        chosen = next((f for f in files if f.path == chosen_path), None)
        if chosen is None:
            raise SourceNotFoundError(f"{chosen_path!r} is not part of {src}.")
        cache = CacheManager(cfg.cache_dir, cfg.cache)
        if src.startswith("sftp://"):
            from ..sources.remote import RemoteFileStream
            stream = RemoteFileStream(src, cache=cache, sftp_config=cfg.sftp,
                                      credentials=_credentials_for(src),
                                      files=[chosen], window_files=1)
            stream.open()
            try:
                batch = next(iter(stream.batches()), [])
                if not batch:
                    raise SourceNotFoundError(f"Could not download {chosen.path}.")
                local = batch[0]
                payload = preview_payload(str(local))
                stream.release([local])
            finally:
                stream.close()
        else:
            from ..sources.resolve import resolve_http_source
            selection = resolve_http_source(src, cache=cache, http_config=cfg.http,
                                            allowed_hosts=cfg.web.allowed_remote_hosts, files=[chosen])
            if not selection.local_paths:
                raise SourceNotFoundError(f"Could not download {chosen.path}.")
            payload = preview_payload(str(selection.local_paths[0]))
        payload["file"] = chosen.path
        payload["files"] = names
        payload["remote"] = True
        return payload

    # --------------------------------------------------------------- pages
    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, user: Annotated[str, Depends(app.state.auth)]):
        # No implicit default source: the editor shows exactly what the user
        # selected (a saved connection, a path, or nothing).
        src = request.query_params.get("source", "")
        return templates.TemplateResponse(request, "editor.html", {
            "title": cfg.web.title, "source": src, "page_size": cfg.web.page_size,
            "user": user, "default_sql": _default_sql(src),
            "saved_sources": _saved_list(),
            "function_names": _function_names(),
        })

    @app.get("/health")
    def health():
        return {"status": "ok", "title": cfg.web.title}

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon_ico():
        # Browsers request /favicon.ico even when a <link rel="icon"> is present.
        return FileResponse(static_dir / "favicon.ico", media_type="image/x-icon")

    @app.get("/favicon.svg", include_in_schema=False)
    def favicon_svg():
        return FileResponse(static_dir / "favicon.svg", media_type="image/svg+xml")

    # --------------------------------------------------------- documentation
    def _docs_context(request: Request, rel: str) -> dict:
        root = docs_root()
        if root is None:
            return {"found": False, "nav": [], "current": "", "content": "",
                    "crumbs": [], "prev": None, "next": None}
        rendered = render_doc(root, rel)
        if rendered is None:
            raise HTTPException(status_code=404, detail=f"Documentation page not found: {rel}")
        _target, html = rendered
        tree = nav_tree(root)
        prev_page, next_page = neighbours(tree, rel)
        return {"found": True, "nav": tree, "current": rel, "content": html,
                "crumbs": breadcrumbs(tree, rel), "prev": prev_page, "next": next_page,
                "doc_title": _target.stem.replace("-", " ").title()}

    # ---------------------------------------------------------- API reference
    @app.get("/api/openapi.json", include_in_schema=False)
    def api_openapi(user: Annotated[str, Depends(app.state.auth)]):
        from .apidocs import enrich_openapi
        return JSONResponse(enrich_openapi(app.openapi(), title=cfg.web.title))

    @app.get("/api/docs", response_class=HTMLResponse, include_in_schema=False)
    def api_docs(request: Request, user: Annotated[str, Depends(app.state.auth)]):
        from .apidocs import count_operations, docs_view, enrich_openapi
        schema = enrich_openapi(app.openapi(), title=cfg.web.title)
        groups = docs_view(schema)
        return templates.TemplateResponse(request, "apidocs.html", {
            "title": "API reference",
            "user": user,
            "api_title": schema["info"].get("title", cfg.web.title),
            "api_description": schema["info"].get("description", ""),
            "api_version": schema["info"].get("version", "1.0.0"),
            "groups": groups,
            "operation_count": count_operations(groups),
            "auth_enabled": bool(cfg.web.auth_enabled),
            "schema_url": "/api/openapi.json",
        })

    @app.get("/docs", response_class=HTMLResponse)
    def docs_index(request: Request, user: Annotated[str, Depends(app.state.auth)]):
        return templates.TemplateResponse(request, "docs.html", _docs_context(request, "README.md"))

    @app.get("/docs/{doc_path:path}", response_class=HTMLResponse)
    def docs_page(request: Request, user: Annotated[str, Depends(app.state.auth)],
                  doc_path: str):
        return templates.TemplateResponse(request, "docs.html", _docs_context(request, doc_path))

    @app.get("/docs-search.json")
    def docs_search(user: Annotated[str, Depends(app.state.auth)], q: str = ""):
        root = docs_root()
        return search_docs(root, q) if root is not None else []

    @app.get("/docs-assets/{asset_path:path}", include_in_schema=False)
    def docs_asset(asset_path: str):
        root = docs_root()
        if root is None:
            raise HTTPException(status_code=404, detail="Documentation is not installed.")
        target = resolve_path(root, asset_path)
        if target is None or target.suffix.lower() not in ASSET_SUFFIXES:
            raise HTTPException(status_code=404, detail="Documentation asset not found.")
        return FileResponse(target)

    # --------------------------------------------------------------- functions / session
    @app.get("/functions", response_class=HTMLResponse)
    def functions_page(request: Request, user: Annotated[str, Depends(app.state.auth)]):
        eng = engine()
        try:
            funcs = eng.list_functions()
            settings = eng.session_settings()
            version = eng.session_info()["duckdb_version"]
        finally:
            eng.close()
        return templates.TemplateResponse(request, "functions.html", {
            "functions": funcs, "settings": settings, "duckdb_version": version,
        })

    @app.get("/functions.json")
    def functions_json(user: Annotated[str, Depends(app.state.auth)]):
        eng = engine()
        try:
            return eng.list_functions()
        finally:
            eng.close()

    @app.post("/functions/validate")
    def functions_validate(user: Annotated[str, Depends(app.state.auth)],
                           name: Annotated[str, Form()], args: Annotated[str, Form()] = "",
                           body: Annotated[str, Form()] = ""):
        """Compile a local function in a scratch session, without saving it.

        Catches mistakes such as a body that references a column which is not
        one of the declared parameters before the function is stored and then
        breaks every later query.
        """
        eng = engine()
        try:
            eng.create_macros([{"name": name, "args": args, "body": body}])
            return JSONResponse({"ok": True})
        except RakeDBError as exc:
            return JSONResponse({"ok": False, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - report any binder/parser error
            return JSONResponse({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        finally:
            eng.close()

    @app.get("/session.json")
    def session_json(user: Annotated[str, Depends(app.state.auth)]):
        eng = engine()
        try:
            return eng.session_info()
        finally:
            eng.close()

    # --------------------------------------------------------------- query
    def _error_response(request, message, *, run_id="", status_code=200):
        response = templates.TemplateResponse(request, "error.html", {"message": message},
                                              status_code=status_code)
        _remember_result(run_id, response)
        return response

    def _results_response(request, *, cols, column_types, rows, req, total, sql, source,
                          duration, per_file_errors=None, per_file_summary=None,
                          query_mode=None, truncated=False, query_notice=None, run_id=""):
        response = templates.TemplateResponse(request, "results.html", {
            "columns": cols, "column_types": column_types, "rows": rows,
            "numeric_columns": [_is_numeric_type(t) for t in (column_types or [])],
            "page": req.page, "page_size": req.page_size, "total": total,
            "total_pages": (total + req.page_size - 1) // req.page_size if req.page_size else 0,
            "sql": sql, "source": source, "duration": duration, "duration_ms": duration * 1000,
            "returned": len(rows), "per_file_errors": per_file_errors,
            "per_file_summary": per_file_summary, "query_mode": query_mode,
            "truncated": truncated, "query_notice": query_notice,
            "cell_json": lambda v: json.dumps(v, default=str, ensure_ascii=False),
        })
        _remember_result(run_id, response)
        return response

    @app.post("/query", response_class=HTMLResponse)
    def run_query(
        request: Request,
        user: Annotated[str, Depends(app.state.auth)],
        sql: Annotated[str, Form()],
        source: Annotated[str, Form()] = "",
        page: Annotated[str, Form()] = "1",
        page_size: Annotated[str, Form()] = "",
        variables: Annotated[str, Form()] = "",
        functions: Annotated[str, Form()] = "",
        per_file: Annotated[str, Form()] = "",
        mode: Annotated[str, Form()] = "auto",
        run_id: Annotated[str, Form()] = "",
    ):
        if source:
            _ensure_source_allowed(source)
        started = time.perf_counter()
        eng = engine()
        query_vars = _parse_vars(variables)
        cancel = threading.Event()
        mode_used: str | None = None
        _register_run(run_id, eng, cancel)

        def _check_cancelled() -> None:
            if cancel.is_set():
                raise QueryCancelledError("Query was cancelled.")

        try:
            eng.create_macros(_parse_functions(functions))
            _check_cancelled()
            src = source
            req = PageRequest(page=_int_or(page, 1, minimum=1),
                              page_size=min(_int_or(page_size, cfg.web.page_size, minimum=1), cfg.web.max_page_size))
            # The engine's in-memory result cap also bounds one web page, so lowering
            # it in Settings is honoured here instead of being overridden by page_size.
            row_cap = int(cfg.engine.max_rows_returned or 0)
            if row_cap > 0 and req.page_size > row_cap:
                req.page_size = row_cap
            if _truthy(per_file):
                mode_used = "per-file"
                if not src:
                    return _error_response(request, "Per-file mode needs a source.", run_id=run_id)
                _ensure_source_allowed(src)
                eng._reject_non_readonly(sql)
                _check_cancelled()
                stream = None
                files_iter = None
                total_files = None
                on_file_done = None
                file_progress = None
                _set_progress(run_id, phase="per-file")
                if src.startswith("sftp://"):
                    from ..sources.cache import CacheManager
                    from ..sources.remote import RemoteFileStream
                    stream = RemoteFileStream(src, cache=CacheManager(cfg.cache_dir, cfg.cache),
                                              sftp_config=cfg.sftp, credentials=_credentials_for(src),
                                              cancel_event=cancel)
                    stream.open()
                    total_files = stream.total
                    _set_progress(run_id, phase="per-file", done=0, total=total_files)

                    def _streamed_files():
                        from ..exceptions import QueryCancelledError
                        try:
                            for batch in stream.batches():
                                for local_path in batch:
                                    # Per-file queries are short; check between
                                    # files so Stop does not wait for a whole
                                    # downloaded window (hundreds of files).
                                    if cancel.is_set():
                                        raise QueryCancelledError("Query was cancelled.")
                                    yield str(local_path)
                        finally:
                            stream.close()

                    files_iter = _streamed_files()

                    def on_file_done(_f):
                        stream.release([_f])

                    def _file_progress(_f, done, total):
                        _set_progress(run_id, phase="per-file",
                                      done=int(done), total=int(total or total_files or 0))

                    file_progress = _file_progress
                try:
                    pf = eng.query_per_file(
                        src, sql, max_rows=STREAM_ROW_CAP, variables=query_vars,
                        files=files_iter, total_files=total_files, on_file_done=on_file_done,
                        progress=file_progress, cancel_event=cancel,
                    )
                finally:
                    if stream is not None:
                        stream.close()
                _check_cancelled()
                if not pf.columns and pf.errors:
                    return _error_response(request, pf.errors[0]["error"], run_id=run_id)
                cols = pf.columns
                all_rows = pf.rows
                if cfg.pii.enabled:
                    cols, all_rows = masker.mask_table(cols, all_rows)
                total = len(all_rows)
                page_rows = all_rows[req.offset:req.offset + req.page_size]
                duration = time.perf_counter() - started
                per_file_notice = None
                if is_single_row_aggregate(sql):
                    per_file_notice = (
                        "Per-file mode computed this aggregate once per file, not across "
                        "the whole selection. Use Auto/Stage for a global result."
                    )
                audit.record(event="query_per_file", sql=sql, source=src or None,
                             duration_seconds=duration, row_count=total, status="ok", user=user,
                             extra={"page": req.page, "files": pf.files_total, "files_failed": pf.files_failed})
                return _results_response(
                    request, cols=cols, column_types=None, rows=page_rows, req=req, total=total,
                    sql=sql, source=src, duration=duration,
                    per_file_errors=pf.errors[:15],
                    per_file_summary=f"{pf.files_ok}/{pf.files_total} files",
                    query_mode="per-file", truncated=pf.truncated,
                    query_notice=per_file_notice, run_id=run_id)

            query_src = src
            query_mode = "local" if not is_remote_source(src) else "direct"
            query_notice = None
            if src and is_remote_source(src):
                _ensure_source_allowed(src)
                chosen = choose_mode(mode, sql)
                if chosen == "stream" and classify_query(sql) != "stream":
                    # Never let a forced Stream silently return per-window values
                    # for a global aggregate/sort/join. Stage keeps SQL semantics.
                    chosen = "stage"
                    target = "Direct" if src.lower().startswith("http") else "Stage"
                    query_notice = (
                        f"Stream was switched to {target}: this SQL needs a global pass "
                        "(aggregate, GROUP BY, ORDER BY, join, CTE or window)."
                    )
                if src.startswith("sftp://") and chosen == "stream":
                    from ..sources.cache import CacheManager
                    from ..sources.remote import RemoteFileStream

                    body, limit, offset = split_outer_limit(sql)
                    stream = RemoteFileStream(src, cache=CacheManager(cfg.cache_dir, cfg.cache),
                                              sftp_config=cfg.sftp, credentials=_credentials_for(src),
                                              cancel_event=cancel)
                    stream.open()
                    _set_progress(run_id, phase="streaming", done=0, total=stream.total)
                    row_budget = STREAM_ROW_CAP if limit is None else min(
                        STREAM_ROW_CAP, limit + offset)
                    stream_cols: list[str] = []
                    stream_rows: list[list] = []
                    errors: list[dict[str, str]] = []
                    files_ok = 0
                    stopped_early = False

                    def merge(result) -> None:
                        nonlocal stream_cols
                        if not stream_cols:
                            stream_cols = list(result.columns)
                            stream_rows.extend(result.rows)
                            return
                        added = [name for name in result.columns if name not in stream_cols]
                        if added:
                            for row in stream_rows:
                                row.extend([None] * len(added))
                            stream_cols.extend(added)
                        index = {name: i for i, name in enumerate(result.columns)}
                        for row in result.rows:
                            stream_rows.append([row[index[name]] if name in index else None
                                                for name in stream_cols])

                    try:
                        for batch_paths in stream.batches():
                            if cancel.is_set():
                                raise QueryCancelledError("Query was cancelled.")
                            if len(stream_rows) >= row_budget:
                                stopped_early = True
                                break
                            remaining = row_budget - len(stream_rows)
                            try:
                                result = eng.query_files(
                                    batch_paths, body, max_rows=remaining,
                                    variables=query_vars)
                                merge(result)
                                files_ok += len(batch_paths)
                            except QueryCancelledError:
                                raise
                            except RakeDBError:
                                # One malformed file must not poison the window:
                                # fall back to per-file execution for this batch.
                                pf = eng.query_per_file(
                                    None, body, include_file=False, max_rows=remaining,
                                    variables=query_vars, files=[str(p) for p in batch_paths],
                                    total_files=len(batch_paths), cancel_event=cancel,
                                )
                                files_ok += pf.files_ok
                                errors.extend(pf.errors)
                                if not stream_cols:
                                    stream_cols = list(pf.columns)
                                    stream_rows.extend(pf.rows)
                                else:
                                    class _Result:
                                        columns = pf.columns
                                        rows = pf.rows
                                    merge(_Result())
                                if pf.truncated:
                                    stopped_early = True
                                    break
                            finally:
                                stream.release(batch_paths)
                                _set_progress(run_id, phase="streaming",
                                              done=min(files_ok, stream.total), total=stream.total)
                    finally:
                        stream.close()
                    if not stream_cols and errors:
                        return _error_response(request, errors[0]["error"], run_id=run_id)
                    if offset:
                        stream_rows = stream_rows[offset:]
                    if limit is not None:
                        stream_rows = stream_rows[:limit]
                    if cfg.pii.enabled:
                        stream_cols, stream_rows = masker.mask_table(stream_cols, stream_rows)
                    total = len(stream_rows)
                    page_rows = stream_rows[req.offset:req.offset + req.page_size]
                    duration = time.perf_counter() - started
                    audit.record(event="query_stream", sql=sql, source=src,
                                 duration_seconds=duration, row_count=total, status="ok", user=user,
                                 extra={"files": stream.total, "files_failed": len(errors)})
                    return _results_response(
                        request, cols=stream_cols, column_types=None, rows=page_rows, req=req,
                        total=total, sql=sql, source=src, duration=duration,
                        per_file_errors=errors[:15],
                        per_file_summary=f"{files_ok}/{stream.total} files streamed",
                        query_mode="stream",
                        truncated=stopped_early and limit is None, run_id=run_id)
                if src.startswith("sftp://") and chosen == "stage":
                    from ..sources.cache import CacheManager
                    from ..sources.staging import stage_remote_source
                    _set_progress(run_id, phase="staging", done=0, total=0)

                    def _stage_progress(_path, done, total):
                        _set_progress(run_id, phase="staging", done=int(done), total=int(total))

                    staged = stage_remote_source(
                        src, cache=CacheManager(cfg.cache_dir, cfg.cache),
                        staging_dir=str(cfg.staging_dir), sftp_config=cfg.sftp,
                        credentials=_credentials_for(src), engine_config=cfg.engine,
                        cancel_event=cancel, progress=_stage_progress)
                    query_src = str(staged.local_directory)
                    query_mode = "stage"
                elif chosen == "direct":
                    from ..sources.cache import CacheManager
                    from ..sources.resolve import resolve_source_uri
                    _set_progress(run_id, phase="direct pull", done=0, total=0)

                    def _pull_progress(_path, done, total):
                        _set_progress(run_id, phase="direct pull",
                                      done=int(done), total=int(total))

                    selection = resolve_source_uri(
                        src, cache=CacheManager(cfg.cache_dir, cfg.cache), mode="direct",
                        http_config=cfg.http, allowed_hosts=cfg.web.allowed_remote_hosts,
                        sftp_config=cfg.sftp, credentials=_credentials_for(src),
                        progress=_pull_progress, cancel_event=cancel,
                    )
                    query_src = str(selection.local_directory)
                    query_mode = "direct"
            if query_src:
                _check_cancelled()
                eng.create_view("src", query_src, options=_json_options())
                # Alias without re-binding the underlying files (thousands of
                # remote/staged files would otherwise be planned twice).
                eng.connection.execute("CREATE OR REPLACE TEMP VIEW source AS SELECT * FROM src")
            _check_cancelled()
            mode_used = query_mode
            eng._reject_non_readonly(sql)
            _set_progress(run_id, phase="running SQL")
            count_sql = wrap_count(sql)
            # An ungrouped aggregate always yields exactly one row; running the
            # wrapped COUNT would scan the whole direct/remote selection twice.
            counted = 1 if is_single_row_aggregate(sql) else _safe_count(eng, count_sql, query_vars)
            _check_cancelled()
            total = int(counted) if counted is not None else 0
            page_sql, params = wrap_query_for_page(sql, req)
            result = eng.query(page_sql, params=params, max_rows=req.page_size, variables=query_vars)
            cols = result.columns
            raw_rows = result.rows
            if cfg.pii.enabled:
                cols, raw_rows = masker.mask_table(cols, raw_rows)
            total = int(total)
            duration = time.perf_counter() - started
            audit.record(event="query", sql=sql, source=src or None, duration_seconds=duration,
                         row_count=total, status="ok", user=user,
                         extra={"page": req.page, "page_size": req.page_size, "web": True,
                                "mode": query_mode})
            return _results_response(
                request, cols=cols, column_types=result.column_types, rows=raw_rows, req=req,
                total=total, sql=sql, source=src, duration=duration, query_mode=query_mode,
                query_notice=query_notice, run_id=run_id)
        except RakeDBError as exc:
            elapsed = time.perf_counter() - started
            cancelled = isinstance(exc, QueryCancelledError) or cancel.is_set()
            audit.record(event="query", sql=sql, source=source or None, duration_seconds=elapsed,
                         status="cancelled" if cancelled else "error", error=str(exc), user=user,
                         extra={"web": True, "mode": mode_used})
            message = str(exc)
            if cancelled and "cancel" not in message.lower():
                message = "Query was cancelled."
            if "cancel" in message.lower():
                message = f"{message} (after {elapsed:.1f} s)"
            return _error_response(request, message, run_id=run_id)
        except Exception as exc:  # noqa: BLE001
            return _error_response(request, f"Unexpected error: {exc}", run_id=run_id)
        finally:
            _unregister_run(run_id)
            eng.close()

    @app.post("/query/cancel")
    def cancel_query(user: Annotated[str, Depends(app.state.auth)],
                     run_id: Annotated[str, Form()] = ""):
        """Interrupt a running query (DuckDB interrupt + stop remote downloads)."""
        with runs_lock:
            run = runs.get(run_id)
        if run is None:
            return JSONResponse({"cancelled": False, "detail": "Query already finished."})
        run["cancel"].set()
        _set_progress(run_id, phase="cancelling")
        run["engine"].interrupt()
        return JSONResponse({"cancelled": True})

    @app.get("/query/progress")
    def query_progress(user: Annotated[str, Depends(app.state.auth)], run_id: str = ""):
        """Live phase/percentage for the editor status line."""
        with runs_lock:
            run = runs.get(run_id)
            if run is None:
                return JSONResponse({"active": False})
            progress = dict(run["progress"])
            progress["active"] = True
            progress["elapsed"] = max(0.0, time.perf_counter() - run["started"])
        return JSONResponse(progress)

    @app.get("/query/result", response_class=HTMLResponse)
    def query_result(user: Annotated[str, Depends(app.state.auth)], run_id: str = ""):
        """The stored result of a finished run, so navigation does not lose it."""
        with runs_lock:
            kept = recent_results.get(run_id)
        if kept is None:
            return HTMLResponse(
                '<div class="empty-state" style="min-height:160px">'
                '<div class="empty-title">No stored result</div>'
                '<div class="empty-sub">It may have expired or the query failed. Run it again.</div>'
                '</div>')
        return HTMLResponse(kept["html"])

    @app.post("/explain", response_class=HTMLResponse)
    def explain_query(
        request: Request,
        user: Annotated[str, Depends(app.state.auth)],
        sql: Annotated[str, Form()],
        source: Annotated[str, Form()] = "",
        variables: Annotated[str, Form()] = "",
        functions: Annotated[str, Form()] = "",
    ):
        """Return DuckDB EXPLAIN plan for the current read-only SQL."""
        started = time.perf_counter()
        eng = engine()
        try:
            eng.create_macros(_parse_functions(functions))
            src = source
            if src:
                _ensure_source_allowed(src)
                eng.create_view("src", src, options=_json_options())
                eng.connection.execute("CREATE OR REPLACE TEMP VIEW source AS SELECT * FROM src")
            eng._reject_non_readonly(sql)
            plan = eng.explain(sql, variables=_parse_vars(variables))
            audit.record(event="explain", sql=sql, source=src or None,
                         duration_seconds=time.perf_counter() - started, status="ok", user=user,
                         extra={"web": True})
            return templates.TemplateResponse(request, "explain.html", {"plan": plan, "sql": sql,
                                                                        "duration_ms": (time.perf_counter() - started) * 1000})
        except RakeDBError as exc:
            return templates.TemplateResponse(request, "error.html", {"message": str(exc)})
        finally:
            eng.close()

    # ------------------------------------------------------- saved queries
    @app.get("/queries.json")
    def queries_json(user: Annotated[str, Depends(app.state.auth)], folder: str = "", q: str = ""):
        """Saved query library (folders + tags) for the editor and automation."""
        cat = _catalog()
        try:
            rows = cat.list_queries(folder=folder, search=q)
            folders = cat.query_folders()
        finally:
            cat.close()
        return {
            "queries": [
                {"id": r.id, "name": r.name, "sql": r.sql, "folder": r.folder,
                 "tags": r.tag_list, "updated_at": r.updated_at}
                for r in rows
            ],
            "folders": folders,
        }

    @app.post("/queries/save")
    def queries_save(
        request: Request,
        user: Annotated[str, Depends(app.state.auth)],
        name: Annotated[str, Form()],
        sql: Annotated[str, Form()],
        folder: Annotated[str, Form()] = "",
        tags: Annotated[str, Form()] = "",
        id: Annotated[int, Form()] = 0,
    ):
        from ..catalog import SavedQuery
        name = (name or "").strip()
        if not name:
            return JSONResponse({"ok": False, "error": "A name is required."}, status_code=400)
        cat = _catalog()
        try:
            query_id = cat.save_query(SavedQuery(name=name, sql=sql, folder=(folder or "").strip(),
                                                 tags=(tags or "").strip(), id=id or None))
        except RakeDBError as exc:
            return JSONResponse({"ok": False, "error": str(exc)})
        finally:
            cat.close()
        audit.record(event="saved_query_save", status="ok", user=user,
                     extra={"id": query_id, "name": name, "folder": folder})
        return {"ok": True, "id": query_id}

    @app.post("/queries/delete")
    def queries_delete(user: Annotated[str, Depends(app.state.auth)], id: Annotated[int, Form()]):
        cat = _catalog()
        try:
            removed = cat.delete_query(int(id))
        finally:
            cat.close()
        audit.record(event="saved_query_delete", status="ok" if removed else "missing",
                     user=user, extra={"id": int(id)})
        return {"ok": removed}

    @app.post("/profile", response_class=HTMLResponse)
    def profile_query(
        request: Request,
        user: Annotated[str, Depends(app.state.auth)],
        sql: Annotated[str, Form()],
        source: Annotated[str, Form()] = "",
        variables: Annotated[str, Form()] = "",
        functions: Annotated[str, Form()] = "",
    ):
        """Per-column statistics over the result of the current SQL (on demand)."""
        started = time.perf_counter()
        eng = engine()
        try:
            eng.create_macros(_parse_functions(functions))
            src = (source or "").strip()
            if src:
                _ensure_source_allowed(src)
                eng.create_view("src", src, options=_json_options())
                eng.connection.execute("CREATE OR REPLACE TEMP VIEW source AS SELECT * FROM src")
            data = eng.profile(sql, variables=_parse_vars(variables))
            if cfg.pii.enabled:
                for col in data["columns"]:
                    name = col["name"]
                    if col["min"] is not None:
                        col["min"] = str(masker.mask_scalar(name, col["min"]))
                    if col["max"] is not None:
                        col["max"] = str(masker.mask_scalar(name, col["max"]))
                    col["top"] = [[str(masker.mask_scalar(name, v)), n] for v, n in col["top"]]
            duration = time.perf_counter() - started
            audit.record(event="query", sql=sql, source=src or None, duration_seconds=duration,
                         row_count=data["rows"], status="ok", user=user,
                         extra={"web": True, "profile": True})
            return templates.TemplateResponse(request, "profile.html", {
                "profile": data, "sql": sql, "source": src,
                "duration_ms": (time.perf_counter() - started) * 1000,
            })
        except RakeDBError as exc:
            return templates.TemplateResponse(request, "error.html", {"message": str(exc)})
        finally:
            eng.close()

    # ------------------------------------------------------- JSON explorer
    @app.get("/json", response_class=HTMLResponse)
    def json_page(request: Request, user: Annotated[str, Depends(app.state.auth)],
                  source: str = "", file: str = ""):
        saved = [{"id": s.id, "name": s.name, "kind": s.kind, "value": _source_value_for_saved(s)}
                 for s in _saved_list()]
        return templates.TemplateResponse(request, "json_explorer.html",
                                          {"source": source, "saved_sources": saved,
                                           "initial_file": file})

    @app.post("/json/tree")
    def json_tree(user: Annotated[str, Depends(app.state.auth)],
                  source: Annotated[str, Form()], file: Annotated[str, Form()] = ""):
        """One file of a source parsed into a bounded tree (no writes)."""
        from ..jsonpreview import preview_payload
        try:
            _ensure_source_allowed(source)
            if is_remote_source(source):
                payload = _remote_json_preview(source, file)
            else:
                payload = preview_payload(source, file=file)
        except RakeDBError as exc:
            files: list[str] = []
            try:
                if is_remote_source(source):
                    summary = _remote_summary(source)
                    files = [f.path for f in summary["files"]]
                else:
                    from ..sources.local import discover_source_files
                    files = [str(p) for p in discover_source_files(source)]
            except Exception:  # noqa: BLE001 - the error list is a convenience only
                files = []
            return JSONResponse({"error": str(exc), "files": files})
        audit.record(event="json_explore", source=source, status="ok", user=user,
                     extra={"file": payload.get("file"), "nodes": payload.get("nodes")})
        return payload

    # --------------------------------------------------------------- schema
    @app.get("/schema", response_class=HTMLResponse)
    def schema(request: Request, user: Annotated[str, Depends(app.state.auth)], source: str = ""):
        src = source
        if not src:
            return templates.TemplateResponse(request, "schema.html", {
                "schema": _empty_schema(), "source": "", "saved_sources": _saved_list()})
        _ensure_source_allowed(src)
        if is_remote_source(src):
            summary = _remote_summary(src)
            if summary["error"]:
                return templates.TemplateResponse(request, "error.html", {"message": summary["error"]})
            if not summary["files"]:
                return templates.TemplateResponse(request, "schema.html", {
                    "schema": _empty_schema(), "source": src, "saved_sources": _saved_list()})
            try:
                data = _describe_remote_head(src, summary["files"])
            except RakeDBError as exc:
                return templates.TemplateResponse(request, "error.html", {"message": str(exc)})
            return templates.TemplateResponse(request, "schema.html", {
                "schema": data, "source": src, "saved_sources": _saved_list()})
        eng = engine()
        try:
            sch = eng.describe_json(src, options=_json_options(), sample_limit=10)
            return templates.TemplateResponse(request, "schema.html", {
                "schema": _schema_dict(sch), "source": src, "saved_sources": _saved_list(),
            })
        except RakeDBError as exc:
            return templates.TemplateResponse(request, "error.html", {"message": str(exc)})
        finally:
            eng.close()

    @app.get("/schema-partial", response_class=HTMLResponse)
    def schema_partial(request: Request, user: Annotated[str, Depends(app.state.auth)],
                             source: str = "", compact: bool = False, discover: bool = False):
        src = source
        if not src:
            return templates.TemplateResponse(request, "schema_fragment.html",
                                              {"schema": _empty_schema(), "source": "", "compact": compact})
        _ensure_source_allowed(src)
        if is_remote_source(src):
            summary = _remote_summary(src)
            if discover and summary["files"] and not summary["error"]:
                try:
                    data = _describe_remote_head(src, summary["files"])
                except RakeDBError as exc:
                    summary = {**summary, "error": str(exc)}
                else:
                    return templates.TemplateResponse(request, "schema_fragment.html", {
                        "schema": data, "source": src, "compact": compact,
                        "remote_note": f"schema from 1 of {summary['count']} files",
                    })
            return templates.TemplateResponse(request, "remote_schema.html", {
                "source": src, "summary": summary, "compact": compact,
            })
        eng = engine()
        try:
            sch = eng.describe_json(src, options=_json_options(), sample_limit=10)
            return templates.TemplateResponse(request, "schema_fragment.html",
                                              {"schema": _schema_dict(sch), "source": src, "compact": compact})
        except RakeDBError as exc:
            return templates.TemplateResponse(request, "error.html", {"message": str(exc)})
        finally:
            eng.close()

    @app.get("/schema.json")
    def schema_json(user: Annotated[str, Depends(app.state.auth)], source: str = ""):
        src = source_for(source)
        if is_remote_source(src):
            summary = _remote_summary(src)
            if summary["error"]:
                raise HTTPException(status_code=400, detail=summary["error"])
            if not summary["files"]:
                return _empty_schema()
            return _describe_remote_head(src, summary["files"])
        eng = engine()
        try:
            sch = eng.describe_json(src, options=_json_options(), sample_limit=10)
            return _schema_dict(sch)
        finally:
            eng.close()

    @app.get("/scan")
    def scan(user: Annotated[str, Depends(app.state.auth)], source: str = "", recursive: bool = True):
        """Scan a source (file / directory / glob), detect JSON/JSONL files, return dynamic schema."""
        from ..sources.local import discover_json_files
        src = source_for(source)

        if is_remote_source(src):
            summary = _remote_summary(src)
            file_list = [{"path": f.path, "name": f.name, "size": f.size} for f in summary["files"]]
            return {"source": src, "files": file_list, "file_count": summary["count"],
                    "total_size_bytes": summary["total_size_bytes"], "schema": None,
                    "error": summary["error"]}

        try:
            discovered = discover_json_files(src, recursive=recursive)
        except Exception:  # noqa: BLE001 - scanning is best-effort
            discovered = []
        file_list = []
        total = 0
        for f in discovered:
            try:
                sz = f.stat().st_size
            except OSError:
                sz = 0
            total += sz
            file_list.append({"path": str(f), "name": f.name, "size": sz})
        schema_dict = None
        eng = engine()
        try:
            sch = eng.describe_json(src, options=_json_options(), sample_limit=10)
            schema_dict = _schema_dict(sch)
        except RakeDBError as exc:
            return {"source": src, "files": file_list, "file_count": len(file_list), "total_size_bytes": total,
                    "schema": None, "error": str(exc)}
        finally:
            eng.close()
        return {"source": src, "files": file_list, "file_count": len(file_list), "total_size_bytes": total,
                "schema": schema_dict, "error": None}

    @app.get("/scan-partial", response_class=HTMLResponse)
    def scan_partial(request: Request, user: Annotated[str, Depends(app.state.auth)], source: str = ""):
        from ..sources.local import discover_json_files
        src = source
        if src:
            _ensure_source_allowed(src)
        if is_remote_source(src):
            summary = _remote_summary(src)
            return templates.TemplateResponse(request, "scan_fragment.html", {
                "source": src,
                "files": [{"name": f.name, "path": f.path, "size": f.size} for f in summary["files"][:12]],
                "file_count": summary["count"], "total_size_bytes": summary["total_size_bytes"],
                "remote": True, "error": summary["error"],
            })
        try:
            discovered = discover_json_files(src, recursive=True) if src else []
        except Exception:  # noqa: BLE001 - scanning is best-effort
            discovered = []
        total = 0
        for f in discovered:
            try:
                total += f.stat().st_size
            except OSError:
                pass
        return templates.TemplateResponse(request, "scan_fragment.html", {
            "source": src, "files": [{"name": f.name, "path": str(f), "size": _size(f)} for f in discovered],
            "file_count": len(discovered), "total_size_bytes": total,
        })

    # --------------------------------------------------------------- remote SFTP
    def _sftp_conn(host: str, port: int, username: str, remote_path: str, date: str,
                   pattern: str, recursive: bool, key_path: str) -> dict:
        return {"host": host, "port": port, "username": username, "remote_path": remote_path,
                "date": date, "pattern": pattern, "recursive": recursive, "key_path": key_path}

    @app.get("/sftp", response_class=HTMLResponse)
    def sftp_page(request: Request, user: Annotated[str, Depends(app.state.auth)]):
        return templates.TemplateResponse(request, "sftp.html", {
            "conn": _sftp_conn(os.environ.get("RAKEDB_SFTP_HOST", ""), cfg.sftp.port,
                               os.environ.get("RAKEDB_SFTP_USERNAME", ""), "/", "", "*.json*", True, ""),
        })

    @app.post("/sftp/browse", response_class=HTMLResponse)
    def sftp_browse(
        request: Request,
        user: Annotated[str, Depends(app.state.auth)],
        host: Annotated[str, Form()],
        port: Annotated[int, Form()] = 22,
        username: Annotated[str, Form()] = "",
        password: Annotated[str, Form()] = "",
        key_path: Annotated[str, Form()] = "",
        key_passphrase: Annotated[str, Form()] = "",
        remote_path: Annotated[str, Form()] = "/",
        date: Annotated[str, Form()] = "",
        pattern: Annotated[str, Form()] = "",
        recursive: Annotated[bool, Form()] = True,
    ):
        from ..sources.credentials import SftpCredentials
        from ..sources.sftp import SftpSource
        conn = _sftp_conn(host, port, username, remote_path, date, pattern, recursive, key_path)
        try:
            _ensure_source_allowed(build_sftp_uri(host, remote_path, port=port, username=username))
            cred = SftpCredentials(username=username, password=password or None,
                                   private_key_path=key_path or None,
                                   private_key_passphrase=key_passphrase or None)
            with SftpSource(host=host, port=port, credentials=cred,
                            timeout_seconds=cfg.sftp.timeout_seconds,
                            known_hosts_path=cfg.sftp.known_hosts_path or None,
                            strict_host_key_checking=cfg.sftp.strict_host_key_checking) as src:
                files = src.list_files(remote_path, recursive=recursive, pattern=pattern or None, date=date or None)
        except RakeDBError as exc:
            return templates.TemplateResponse(request, "error.html", {"message": str(exc)})
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            return templates.TemplateResponse(request, "error.html",
                                              {"message": f"{type(exc).__name__}: {exc}"})
        audit.record(event="sftp_browse", source=f"sftp://{host}{remote_path}", status="ok", user=user,
                     extra={"files": len(files), "date": date or None})
        rows = [{"name": f.name, "path": f.path, "size": f.size,
                 "modified": _fmt_mtime(f.mtime)} for f in files]
        return templates.TemplateResponse(request, "sftp_list.html",
                                          {"files": rows, "remote_path": remote_path, "conn": conn})

    @app.post("/sftp/use", response_class=HTMLResponse)
    def sftp_use(
        request: Request,
        user: Annotated[str, Depends(app.state.auth)],
        host: Annotated[str, Form()],
        port: Annotated[int, Form()] = 22,
        username: Annotated[str, Form()] = "",
        password: Annotated[str, Form()] = "",
        key_path: Annotated[str, Form()] = "",
        key_passphrase: Annotated[str, Form()] = "",
        remote_path: Annotated[str, Form()] = "/",
        date: Annotated[str, Form()] = "",
        pattern: Annotated[str, Form()] = "",
    ):
        """Select an SFTP source in the editor without downloading anything."""
        try:
            uri = build_sftp_uri(host, remote_path, port=port, username=username)
            _ensure_source_allowed(uri)
            effective = uri
            query = {k: v for k, v in (("date", date), ("pattern", pattern)) if v}
            if query:
                effective += f"?{urlencode(query)}"
            if password or key_path or key_passphrase:
                cred = SftpCredentials(username=username, password=password or None,
                                       private_key_path=key_path or None,
                                       private_key_passphrase=key_passphrase or None)
                with credentials_lock:
                    ephemeral_credentials[uri] = cred
                    ephemeral_credentials[effective] = cred
        except RakeDBError as exc:
            return templates.TemplateResponse(request, "error.html", {"message": str(exc)})
        except HTTPException as exc:
            return templates.TemplateResponse(request, "error.html", {"message": str(exc.detail)})
        return templates.TemplateResponse(request, "source_used.html", {"source": effective})

    @app.post("/sftp/pull", response_class=HTMLResponse)
    def sftp_pull(
        request: Request,
        user: Annotated[str, Depends(app.state.auth)],
        host: Annotated[str, Form()],
        port: Annotated[int, Form()] = 22,
        username: Annotated[str, Form()] = "",
        password: Annotated[str, Form()] = "",
        key_path: Annotated[str, Form()] = "",
        key_passphrase: Annotated[str, Form()] = "",
        remote_path: Annotated[str, Form()] = "/",
        date: Annotated[str, Form()] = "",
        pattern: Annotated[str, Form()] = "",
        recursive: Annotated[bool, Form()] = True,
        mode: Annotated[str, Form()] = "direct",
    ):
        from ..sources.cache import CacheManager
        from ..sources.credentials import SftpCredentials
        from ..sources.remote import resolve_remote_source
        from ..sources.resolve import resolve_source_uri
        try:
            target_uri = build_sftp_uri(host, remote_path, port=port, username=username)
            _ensure_source_allowed(target_uri)
            cred = SftpCredentials(username=username, password=password or None,
                                   private_key_path=key_path or None,
                                   private_key_passphrase=key_passphrase or None)
            cache = CacheManager(cfg.cache_dir, cfg.cache)
            chosen = (mode or "direct").lower()
            if chosen in {"auto", "stage"}:
                selection = resolve_source_uri(
                    target_uri, cache=cache, sftp_config=cfg.sftp, credentials=cred,
                    date=date or None, pattern=pattern or None, recursive=recursive, mode=chosen,
                    staging_dir=str(cfg.staging_dir), engine_config=cfg.engine,
                )
            else:
                selection = resolve_remote_source(
                    f"sftp://{host}:{port}{remote_path}",
                    cache=cache,
                    sftp_config=cfg.sftp,
                    credentials=cred,
                    date=date or None,
                    pattern=pattern or None,
                    recursive=recursive,
                )
        except RakeDBError as exc:
            return templates.TemplateResponse(request, "error.html", {"message": str(exc)})
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            return templates.TemplateResponse(request, "error.html",
                                              {"message": f"{type(exc).__name__}: {exc}"})
        audit.record(event="sftp_pull", source=f"sftp://{host}{remote_path}", status="ok", user=user,
                     extra={"files": len(selection.local_paths), "pulled": selection.pulled,
                            "skipped": selection.skipped, "date": date or None, "mode": mode})
        return templates.TemplateResponse(request, "pulled.html", {
            "selection": selection, "local_dir": str(selection.local_directory),
            "remote_path": remote_path,
        })

    # --------------------------------------------------------------- HTTP / URL
    @app.post("/http/browse", response_class=HTMLResponse)
    def http_browse(
        request: Request,
        user: Annotated[str, Depends(app.state.auth)],
        url: Annotated[str, Form()],
        date: Annotated[str, Form()] = "",
        pattern: Annotated[str, Form()] = "",
        recursive: Annotated[bool, Form()] = True,
    ):
        from ..sources.http import HttpSource, http_auth_headers
        _ensure_source_allowed(url)
        source = HttpSource(timeout_seconds=cfg.http.timeout_seconds, max_retries=cfg.http.max_retries,
                            retry_backoff_seconds=cfg.http.retry_backoff_seconds, verify_tls=cfg.http.verify_tls,
                            headers=http_auth_headers(cfg.http), max_listing_files=cfg.http.max_listing_files,
                            allowed_hosts=cfg.web.allowed_remote_hosts)
        try:
            files = source.list_files(url, recursive=recursive, pattern=pattern or None, date=date or None)
        except RakeDBError as exc:
            return templates.TemplateResponse(request, "error.html", {"message": str(exc)})
        except Exception as exc:  # noqa: BLE001
            return templates.TemplateResponse(request, "error.html", {"message": f"{type(exc).__name__}: {exc}"})
        finally:
            source.close()
        audit.record(event="http_browse", source=_strip_query(url), status="ok", user=user,
                     extra={"files": len(files), "date": date or None})
        rows = [{"name": f.name, "path": f.path, "size": f.size, "modified": _fmt_mtime(f.mtime)} for f in files]
        return templates.TemplateResponse(request, "http_list.html",
                                          {"files": rows, "url": url})

    @app.post("/http/use", response_class=HTMLResponse)
    def http_use(
        request: Request,
        user: Annotated[str, Depends(app.state.auth)],
        url: Annotated[str, Form()],
        date: Annotated[str, Form()] = "",
        pattern: Annotated[str, Form()] = "",
    ):
        """Select an HTTP source in the editor without downloading anything."""
        try:
            _ensure_source_allowed(url)
        except HTTPException as exc:
            return templates.TemplateResponse(request, "error.html", {"message": str(exc.detail)})
        effective = url
        query = {k: v for k, v in (("date", date), ("pattern", pattern)) if v}
        if query:
            effective += ("&" if "?" in effective else "?") + urlencode(query)
        return templates.TemplateResponse(request, "source_used.html", {"source": effective})

    @app.post("/http/pull", response_class=HTMLResponse)
    def http_pull(
        request: Request,
        user: Annotated[str, Depends(app.state.auth)],
        url: Annotated[str, Form()],
        date: Annotated[str, Form()] = "",
        pattern: Annotated[str, Form()] = "",
        recursive: Annotated[bool, Form()] = True,
    ):
        from ..sources.cache import CacheManager
        from ..sources.resolve import resolve_source_uri
        _ensure_source_allowed(url)
        try:
            selection = resolve_source_uri(url, cache=CacheManager(cfg.cache_dir, cfg.cache),
                                           http_config=cfg.http,
                                           allowed_hosts=cfg.web.allowed_remote_hosts,
                                           date=date or None,
                                           pattern=pattern or None, recursive=recursive)
        except RakeDBError as exc:
            return templates.TemplateResponse(request, "error.html", {"message": str(exc)})
        except Exception as exc:  # noqa: BLE001
            return templates.TemplateResponse(request, "error.html", {"message": f"{type(exc).__name__}: {exc}"})
        audit.record(event="http_pull", source=_strip_query(url), status="ok", user=user,
                     extra={"files": len(selection.local_paths), "pulled": selection.pulled,
                            "skipped": selection.skipped, "date": date or None})
        return templates.TemplateResponse(request, "pulled.html", {
            "selection": selection, "local_dir": str(selection.local_directory), "remote_path": url,
        })

    # --------------------------------------------------------------- saved sources
    def _catalog():
        from ..catalog import Catalog
        return Catalog(cfg.catalog_file)

    def _saved_list():
        cat = _catalog()
        try:
            return cat.list_sources()
        finally:
            cat.close()

    def _function_names() -> list[str]:
        """Cached function/macro names for editor autocomplete."""
        cached = getattr(app.state, "function_names", None)
        if cached is not None:
            return cached
        eng = engine()
        try:
            names = sorted({f["name"] for f in eng.list_functions()})
        finally:
            eng.close()
        app.state.function_names = names
        return names

    @app.get("/sources", response_class=HTMLResponse)
    def sources_page(request: Request, user: Annotated[str, Depends(app.state.auth)], edit: int | None = None):
        edit_source = None
        if edit is not None:
            cat = _catalog()
            try:
                edit_source = cat.get_source(edit)
            finally:
                cat.close()
        return templates.TemplateResponse(request, "sources.html",
                                          {"sources": _saved_list(), "edit": edit_source,
                                           **_storage_context()})

    @app.get("/explore", response_class=HTMLResponse)
    def explore(request: Request, user: Annotated[str, Depends(app.state.auth)],
                source: str = "", folder: str = "", q: str = "", file: str = ""):
        """Browse the files behind a source and hand one off to schema/JSON/SQL.

        The listing is read-only and uses the same discovery rules as a query.
        A file is never downloaded here; remote sources are listed, and the
        preview is requested only when the user opens it.
        """
        from ..sources.local import discover_json_files

        if not source:
            return templates.TemplateResponse(request, "explore.html", {
                "source": "", "files": [], "folders": [], "selected": "",
                "folder": "", "query": "", "total_size": 0, "error": "",
                "saved_sources": _saved_list(),
            })
        _ensure_source_allowed(source)
        rows: list[dict] = []
        error = ""
        remote = is_remote_source(source)
        if remote:
            summary = _remote_summary(source)
            error = summary.get("error") or ""
            for item in summary.get("files", []):
                p = str(item.path)
                rows.append({
                    "path": p, "name": item.name, "folder": str(Path(p).parent),
                    "size": item.size, "modified": _fmt_mtime(getattr(item, "mtime", 0) or 0),
                })
        else:
            try:
                discovered = discover_json_files(source, recursive=True)
            except Exception as exc:  # noqa: BLE001 - a listing error belongs in the page
                discovered = []
                error = f"{type(exc).__name__}: {exc}"
            for path in discovered:
                rows.append({
                    "path": str(path), "name": path.name, "folder": str(path.parent),
                    "size": _size(path), "modified": _fmt_mtime(path.stat().st_mtime if path.exists() else 0),
                })
        folder = (folder or "").strip()
        query = (q or "").strip()
        all_rows = list(rows)
        folder_counts: dict[str, int] = {}
        for r in all_rows:
            folder_counts[r["folder"]] = folder_counts.get(r["folder"], 0) + 1
        folders = [{"path": p, "count": n} for p, n in sorted(folder_counts.items())]
        if folder:
            rows = [r for r in rows if r["folder"] == folder]
        if query:
            needle = query.casefold()
            rows = [r for r in rows if needle in r["name"].casefold() or needle in r["path"].casefold()]
        selected = file if any(r["path"] == file for r in rows) else (rows[0]["path"] if rows else "")
        selected_name = Path(selected).name if selected else ""
        return templates.TemplateResponse(request, "explore.html", {
            "source": source, "files": rows, "folders": folders, "selected": selected,
            "selected_name": selected_name, "total_files": len(all_rows),
            "folder": folder, "query": query, "total_size": sum(r["size"] for r in rows),
            "error": error, "remote": remote, "saved_sources": _saved_list(),
        })

    @app.get("/storage.json")
    def storage_json(user: Annotated[str, Depends(app.state.auth)]):
        from ..maintenance import storage_areas
        areas = storage_areas(cfg)
        return {
            "areas": [
                {"key": a.key, "label": a.label, "bytes": a.bytes, "files": a.files,
                 "exists": a.exists, "paths": [str(p) for p in a.paths]}
                for a in areas
            ],
            "total_bytes": sum(a.bytes for a in areas),
            "total_files": sum(a.files for a in areas),
        }

    @app.post("/storage/clear", response_class=HTMLResponse)
    def storage_clear(request: Request, user: Annotated[str, Depends(app.state.auth)],
                      kind: Annotated[str, Form()] = "all"):
        """Remove cache/staging/temp files (never catalog, audit or exports)."""
        from ..maintenance import clear_areas, format_bytes, normalize_keys
        with runs_lock:
            busy = bool(runs)
        if busy:
            return templates.TemplateResponse(request, "storage_card.html",
                                              _storage_context(error="A query is running. Stop it before clearing temp files."))
        try:
            keys = normalize_keys([kind])
            outcomes = clear_areas(cfg, sorted(keys))
        except RakeDBError as exc:
            return templates.TemplateResponse(request, "storage_card.html", _storage_context(error=str(exc)))
        freed = sum(o.freed_bytes for o in outcomes)
        kept = [item for o in outcomes for item in o.skipped]
        audit.record(event="storage_clear", status="ok", user=user,
                     extra={"areas": sorted(keys), "freed_bytes": freed, "kept": len(kept)})
        message = f"Removed {format_bytes(freed)}." if freed else "Nothing to remove."
        if kept:
            message += f" {len(kept)} item(s) were in use and kept."
        return templates.TemplateResponse(request, "storage_card.html",
                                          _storage_context(message=message, kind=kind))

    # --------------------------------------------------------------- settings
    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, user: Annotated[str, Depends(app.state.auth)],
                      saved: int | None = None, reset: int | None = None):
        message = ""
        if saved is not None:
            if saved:
                plural = "" if saved == 1 else "s"
                message = (f"Saved {saved} setting change{plural}. "
                           "New queries use the updated values immediately.")
            else:
                message = "No changes to save."
        elif reset:
            message = "Settings reset to the YAML/environment baseline."
        return templates.TemplateResponse(request, "settings.html",
                                          _settings_context(user=user, message=message))

    @app.post("/settings", response_class=HTMLResponse)
    async def settings_save(request: Request, user: Annotated[str, Depends(app.state.auth)]):
        nonlocal masker
        from ..exceptions import ConfigError
        from ..settings import apply_settings, read_form_settings
        form = await request.form()
        submitted = read_form_settings(form)
        try:
            changed, _overrides = apply_settings(cfg, baseline, submitted, updated_by=user)
        except ConfigError as exc:
            return templates.TemplateResponse(
                request, "settings.html",
                _settings_context(user=user, submitted=submitted, error=str(exc)),
                status_code=400,
            )
        if changed:
            masker = PiiMasker(cfg.pii)
            audit.record(event="settings_update", status="ok", user=user,
                         extra={"changed": changed})
        return RedirectResponse(url=f"/settings?saved={len(changed)}", status_code=303)

    @app.post("/settings/reset", response_class=HTMLResponse)
    async def settings_reset(request: Request, user: Annotated[str, Depends(app.state.auth)]):
        nonlocal masker
        from ..exceptions import ConfigError
        from ..settings import reset_settings
        try:
            changed = reset_settings(cfg, baseline)
        except ConfigError as exc:
            return templates.TemplateResponse(
                request, "settings.html",
                _settings_context(user=user, error=str(exc)),
                status_code=400,
            )
        masker = PiiMasker(cfg.pii)
        audit.record(event="settings_reset", status="ok", user=user,
                     extra={"changed": changed})
        return RedirectResponse(url="/settings?reset=1", status_code=303)

    @app.get("/settings.json")
    def settings_json(user: Annotated[str, Depends(app.state.auth)]):
        from ..settings import settings_state
        return settings_state(cfg, baseline)

    @app.post("/sources/save", response_class=HTMLResponse)
    def sources_save(
        request: Request,
        user: Annotated[str, Depends(app.state.auth)],
        kind: Annotated[str, Form()],
        name: Annotated[str, Form()] = "",
        id: Annotated[int, Form()] = 0,
        description: Annotated[str, Form()] = "",
        path: Annotated[str, Form()] = "",
        host: Annotated[str, Form()] = "",
        port: Annotated[int, Form()] = 22,
        username: Annotated[str, Form()] = "",
        remote_path: Annotated[str, Form()] = "/",
        key_path: Annotated[str, Form()] = "",
        url: Annotated[str, Form()] = "",
        date: Annotated[str, Form()] = "",
        pattern: Annotated[str, Form()] = "",
        # accepted but intentionally NEVER stored:
        password: Annotated[str, Form()] = "",
        key_passphrase: Annotated[str, Form()] = "",
    ):
        from ..catalog import SavedSource
        kind = kind.lower().strip()
        if kind not in {"local", "sftp", "http"}:
            return templates.TemplateResponse(request, "error.html", {"message": f"Unknown source kind {kind!r}"})
        name = (name or "").strip()
        if not name:
            return templates.TemplateResponse(request, "error.html", {"message": "A connection name is required."})
        config: dict[str, object]
        if kind == "local":
            if not path:
                return templates.TemplateResponse(request, "error.html", {"message": "Local source needs a path."})
            local_path, inline_options = split_local_options(path)
            if not local_path:
                return templates.TemplateResponse(request, "error.html", {"message": "Local source needs a path."})
            config = {
                "path": local_path,
                "date": (date or inline_options.get("date") or "").strip(),
                "pattern": (pattern or inline_options.get("pattern") or "").strip(),
            }
        elif kind == "sftp":
            if not host:
                return templates.TemplateResponse(request, "error.html", {"message": "SFTP source needs a host."})
            config = {"host": host, "port": port, "username": username, "remote_path": remote_path,
                      "key_path": key_path, "date": date, "pattern": pattern}
        else:
            if not url:
                return templates.TemplateResponse(request, "error.html", {"message": "HTTP source needs a URL."})
            config = {"url": url, "date": date, "pattern": pattern}
        if kind == "local":
            _ensure_source_allowed(path)
        elif kind == "sftp":
            _ensure_source_allowed(build_sftp_uri(host, remote_path, port=port, username=username))
        else:
            _ensure_source_allowed(url)
        # A password is a secret: it goes to the OS keyring, never to the catalog.
        keyring_error = None
        if kind == "sftp" and password:
            if not username:
                return templates.TemplateResponse(request, "error.html", {
                    "message": "An SFTP username is required to save a password."})
            account = _sftp_keyring_account({"host": host, "port": port, "username": username,
                                              "remote_path": remote_path})
            if account is None:
                return templates.TemplateResponse(request, "error.html", {
                    "message": "SFTP host is invalid; fix it before saving the connection."})
            try:
                save_keyring_password(service=_keyring_service(), account=account, password=password)
            except RakeDBError as exc:
                keyring_error = str(exc)
        cat = _catalog()
        try:
            cat.save_source(SavedSource(name=name, kind=kind, config=config,
                                        description=description or None, id=id or None))
            saved = cat.list_sources()
        except RakeDBError as exc:
            return templates.TemplateResponse(request, "error.html", {"message": str(exc)})
        finally:
            cat.close()
        audit.record(event="source_save", source=f"{kind}:{name}", status="ok", user=user)
        if keyring_error:
            return templates.TemplateResponse(request, "error.html", {
                "message": f"Connection {name!r} saved without its password: {keyring_error}"})
        return templates.TemplateResponse(request, "saved_list.html", {"sources": saved, "oob": True})

    @app.post("/sources/connect")
    def sources_connect(
        request: Request,
        user: Annotated[str, Depends(app.state.auth)],
        kind: Annotated[str, Form()] = "sftp",
        path: Annotated[str, Form()] = "",
        host: Annotated[str, Form()] = "",
        port: Annotated[int, Form()] = 22,
        username: Annotated[str, Form()] = "",
        password: Annotated[str, Form()] = "",
        key_path: Annotated[str, Form()] = "",
        key_passphrase: Annotated[str, Form()] = "",
        remote_path: Annotated[str, Form()] = "/",
        url: Annotated[str, Form()] = "",
        date: Annotated[str, Form()] = "",
        pattern: Annotated[str, Form()] = "",
    ):
        """Open the editor for a source. Nothing is downloaded until a query runs."""
        from urllib.parse import quote

        from fastapi.responses import RedirectResponse

        if kind == "local" and not path.strip():
            return templates.TemplateResponse(request, "error.html", {"message": "Local source needs a path."})
        if kind == "http" and not url.strip():
            return templates.TemplateResponse(request, "error.html", {"message": "HTTP source needs a URL."})
        if kind == "sftp" and not host.strip():
            return templates.TemplateResponse(request, "error.html", {"message": (
                "SFTP host is required. Enter the server host separately "
                "(for example sftp.example.com); the username may contain '@'."
            )})
        try:
            if kind == "local":
                local_path, inline_options = split_local_options(path)
                _ensure_source_allowed(local_path)
                effective = build_local_source(
                    local_path,
                    pattern=pattern or inline_options.get("pattern") or None,
                    date=date or inline_options.get("date") or None,
                )
            elif kind == "http":
                _ensure_source_allowed(url)
                effective = url
            else:
                uri = build_sftp_uri(host, remote_path, port=port, username=username)
                _ensure_source_allowed(uri)
                effective = uri
                query = {k: v for k, v in (("date", date), ("pattern", pattern)) if v}
                if query:
                    effective += f"?{urlencode(query)}"
                if password or key_path or key_passphrase:
                    # Kept in memory for this server process only, keyed by the
                    # source string the editor will send back. Never persisted.
                    cred = SftpCredentials(username=username, password=password or None,
                                           private_key_path=key_path or None,
                                           private_key_passphrase=key_passphrase or None)
                    with credentials_lock:
                        ephemeral_credentials[uri] = cred
                        ephemeral_credentials[effective] = cred
        except RakeDBError as exc:
            return templates.TemplateResponse(request, "error.html", {"message": str(exc)})
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 - surface transport errors in the UI
            return templates.TemplateResponse(request, "error.html",
                                              {"message": f"{type(exc).__name__}: {exc}"})
        audit.record(event="source_connect", source=f"{kind}:{host or url or path}", status="ok", user=user)
        return RedirectResponse(f"/?source={quote(effective)}", status_code=303)

    @app.post("/sources/delete", response_class=HTMLResponse)
    def sources_delete(request: Request, user: Annotated[str, Depends(app.state.auth)],
                             id: Annotated[int, Form()]):
        cat = _catalog()
        try:
            deleted = cat.get_source(id)
            cat.delete_source(id)
            saved = cat.list_sources()
        finally:
            cat.close()
        if deleted is not None and deleted.kind == "sftp":
            account = _sftp_keyring_account(deleted.config)
            # Only remove the stored password when no other saved source uses
            # the same server+login; deleting one entry must not break another.
            still_used = any(s.kind == "sftp" and _sftp_keyring_account(s.config) == account for s in saved)
            if account and not still_used:
                delete_keyring_password(service=_keyring_service(), account=account)
        audit.record(event="source_delete", source=str(id), status="ok", user=user)
        return templates.TemplateResponse(request, "saved_list.html", {"sources": saved, "oob": True})

    @app.post("/sources/test", response_class=HTMLResponse)
    def sources_test(
        request: Request,
        user: Annotated[str, Depends(app.state.auth)],
        id: Annotated[int, Form()] = 0,
        saved: Annotated[int, Form()] = 0,
        kind: Annotated[str, Form()] = "sftp",
        path: Annotated[str, Form()] = "",
        host: Annotated[str, Form()] = "",
        port: Annotated[int, Form()] = 22,
        username: Annotated[str, Form()] = "",
        password: Annotated[str, Form()] = "",
        key_path: Annotated[str, Form()] = "",
        key_passphrase: Annotated[str, Form()] = "",
        remote_path: Annotated[str, Form()] = "/",
        url: Annotated[str, Form()] = "",
        date: Annotated[str, Form()] = "",
        pattern: Annotated[str, Form()] = "",
    ):
        """Check connectivity only: list/stat the source, never download its data."""
        from ..sources.http import HttpSource, http_auth_headers

        name = ""
        if saved and id:
            cat = _catalog()
            try:
                rec = cat.get_source(id)
            finally:
                cat.close()
            if rec is None:
                return templates.TemplateResponse(request, "test_result.html",
                                                  {"ok": False, "detail": f"Saved connection {id} not found."})
            kind = rec.kind
            name = rec.name
            config = dict(rec.config)
            password = key_passphrase = ""
            key_path = str(config.get("key_path") or key_path)
        else:
            kind = (kind or "sftp").lower().strip()
            config = {"path": path, "host": host, "port": port, "username": username,
                      "remote_path": remote_path, "url": url, "date": date, "pattern": pattern}
        try:
            if kind == "local":
                _ensure_source_allowed(str(config.get("path") or ""))
                target = Path(str(config.get("path") or "")).expanduser()
                if not target.exists():
                    raise RakeDBError(f"Path not found: {target}")
                detail = f"path exists · {'directory' if target.is_dir() else 'file'}"
            elif kind == "http":
                target_url = str(config.get("url") or "")
                _ensure_source_allowed(target_url)
                source = HttpSource(timeout_seconds=cfg.http.timeout_seconds,
                                    max_retries=cfg.http.max_retries,
                                    retry_backoff_seconds=cfg.http.retry_backoff_seconds,
                                    verify_tls=cfg.http.verify_tls, headers=http_auth_headers(cfg.http),
                                    max_listing_files=cfg.http.max_listing_files,
                                    allowed_hosts=cfg.web.allowed_remote_hosts)
                try:
                    files = source.list_files(target_url, recursive=True,
                                              pattern=config.get("pattern") or None,
                                              date=config.get("date") or None)
                finally:
                    source.close()
                detail = f"{len(files)} file(s) reachable · {_human_size(sum(f.size for f in files))}"
            elif kind == "sftp":
                uri = build_sftp_uri(str(config.get("host") or ""),
                                     str(config.get("remote_path") or "/"),
                                     port=int(config.get("port") or 22),
                                     username=config.get("username") or None)
                _ensure_source_allowed(uri)
                query = {k: v for k, v in (("date", config.get("date")),
                                          ("pattern", config.get("pattern"))) if v}
                if query:
                    uri += f"?{urlencode(query)}"
                creds = None
                if password or key_path or key_passphrase:
                    creds = SftpCredentials(username=str(config.get("username") or ""),
                                            password=password or None,
                                            private_key_path=key_path or None,
                                            private_key_passphrase=key_passphrase or None)
                from ..sources.remote import list_remote_files
                _loc, files = list_remote_files(uri, sftp_config=cfg.sftp,
                                                credentials=creds or _credentials_for(uri))
                detail = f"{len(files)} file(s) reachable · {_human_size(sum(f.size for f in files))}"
            else:
                raise RakeDBError(f"Unknown source kind {kind!r}")
        except RakeDBError as exc:
            ok, detail = False, str(exc)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 - surface transport errors in the UI
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        else:
            ok = True
        audit.record(event="source_test", source=f"{kind}:{name or host or url or path}",
                     status="ok" if ok else "error", error=None if ok else detail, user=user)
        return templates.TemplateResponse(request, "test_result.html", {"ok": ok, "detail": detail})

    @app.post("/sources/use", response_class=HTMLResponse)
    def sources_use(request: Request, user: Annotated[str, Depends(app.state.auth)],
                          id: Annotated[int, Form()], redirect: Annotated[str, Form()] = "",
                          redirect_to: Annotated[str, Form()] = "/"):
        from urllib.parse import quote
        cat = _catalog()
        try:
            saved = cat.get_source(id)
            if saved is None:
                return templates.TemplateResponse(request, "error.html", {"message": f"Saved source {id} not found."})
            # Selecting a connection never downloads data. The editor receives
            # the remote URI (or local path) and decides how to execute when the
            # user actually runs a query.
            effective = _source_value_for_saved(saved)
            _ensure_source_allowed(effective)
            if saved.kind == "sftp" and saved.config.get("key_path"):
                # The SSH key path is not part of the URI; keep it in memory for
                # this process so the query can authenticate without a download.
                with credentials_lock:
                    ephemeral_credentials[effective] = SftpCredentials(
                        username=str(saved.config.get("username") or ""),
                        private_key_path=str(saved.config["key_path"]),
                    )
            cat.touch_source(id)
        finally:
            cat.close()
        audit.record(event="source_use", source=f"{saved.kind}:{saved.name}", status="ok", user=user)
        if redirect:
            from fastapi.responses import RedirectResponse
            # Only allow same-origin absolute paths: reject //host, /\host,
            # control characters and anything with a scheme or netloc.
            target = "/"
            parsed_target = urlsplit(redirect_to or "")
            if (redirect_to and redirect_to.startswith("/")
                    and not redirect_to.startswith(("//", "/\\"))
                    and "\\" not in redirect_to
                    and not parsed_target.scheme and not parsed_target.netloc
                    and not any(ord(ch) < 32 or ord(ch) == 127 for ch in redirect_to)):
                target = redirect_to
            return RedirectResponse(f"{target}?source={quote(effective)}", status_code=303)
        return templates.TemplateResponse(request, "source_used.html", {"source": effective})

    def _source_value_for_saved(saved) -> str:
        """The lazy source string for a saved connection (no network, no download)."""
        c = saved.config
        if saved.kind == "local":
            return build_local_source(
                str(c.get("path") or ""),
                pattern=str(c.get("pattern") or "") or None,
                date=str(c.get("date") or "") or None,
            )
        if saved.kind == "sftp":
            uri = build_sftp_uri(c.get("host") or "", c.get("remote_path") or "/",
                                 port=int(c.get("port") or 22),
                                 username=c.get("username") or None)
            query = {k: c[k] for k in ("date", "pattern") if c.get(k)}
            if query:
                uri += f"?{urlencode(query)}"
            return uri
        if saved.kind == "http":
            url = str(c.get("url") or "")
            extras = {k: str(c[k]) for k in ("date", "pattern") if c.get(k)}
            if not extras:
                return url
            parts = urlsplit(url)
            pairs = parse_qsl(parts.query, keep_blank_values=True)
            present = {k for k, _ in pairs}
            for key, value in extras.items():
                if key not in present:
                    pairs.append((key, value))
            return urlunsplit(parts._replace(query=urlencode(pairs)))
        return str(c.get("path", ""))

    # --------------------------------------------------------------- export
    @app.post("/export")
    def export(
        user: Annotated[str, Depends(app.state.auth)],
        sql: Annotated[str, Form()],
        fmt: Annotated[str, Form()] = "csv",
        source: Annotated[str, Form()] = "",
        variables: Annotated[str, Form()] = "",
        functions: Annotated[str, Form()] = "",
    ):
        chosen = normalize_format(fmt)
        eng = engine()
        tmp_dir: Path | None = None
        try:
            eng.create_macros(_parse_functions(functions))
            src = source
            if src:
                _ensure_source_allowed(src)
                eng.create_view("src", src, options=_json_options())
            eng._reject_non_readonly(sql)
            suffix = {"csv": ".csv", "json": ".json", "parquet": ".parquet", "excel": ".xlsx"}[chosen]
            tmp_dir = Path(tempfile.mkdtemp(prefix="rakedb_export_"))
            tmp = tmp_dir / f"export{suffix}"
            if cfg.pii.enabled:
                # Masking is applied at render time; Parquet cannot be streamed
                # through the masker without rewriting types, so it is refused.
                count = export_masked(eng, sql, tmp, chosen, masker,
                                      variables=_parse_vars(variables))
            else:
                count = eng.export(sql, tmp, fmt=chosen, variables=_parse_vars(variables))
            media = {"csv": "text/csv", "json": "application/json", "parquet": "application/octet-stream",
                     "excel": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}[chosen]
            audit.record(event="export", sql=sql, source=src or None, row_count=count, status="ok", user=user, extra={"format": chosen})
            def stream():
                with tmp.open("rb") as fh:
                    while chunk := fh.read(1 << 16):
                        yield chunk
            return StreamingResponse(
                stream(), media_type=media,
                headers={"Content-Disposition": f'attachment; filename="rakedb{suffix}"'},
                background=BackgroundTask(shutil.rmtree, str(tmp_dir), ignore_errors=True),
            )
        except RakeDBError as exc:
            if tmp_dir is not None:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            eng.close()

    # --------------------------------------------------------------- history
    def _history_records(n: int) -> list[dict]:
        from ..audit import HISTORY_EVENTS, history_event_key
        n = max(1, min(int(n), 1000))
        out = []
        for r in audit.tail(n * 4):
            if r.get("event") in HISTORY_EVENTS:
                rec = dict(r)
                rec["event_id"] = history_event_key(r)
                out.append(rec)
        return out[-n:]

    def _history_notice(request: Request) -> str:
        q = request.query_params
        if "cleared" in q:
            removed = _int_or(q.get("cleared"), 0)
            scope = ("all query history" if q.get("all")
                     else f"query history before {q.get('before') or 'the selected date'}")
            if removed:
                return f"Removed {removed} {'entry' if removed == 1 else 'entries'} from {scope}."
            return f"No {scope} entries matched, so nothing was removed."
        if "deleted" in q:
            removed = _int_or(q.get("deleted"), 0)
            return ("Deleted 1 query history entry." if removed
                    else "That history entry was already removed.")
        return ""

    @app.get("/history", response_class=HTMLResponse)
    def history(request: Request, user: Annotated[str, Depends(app.state.auth)], n: int = 100):
        return templates.TemplateResponse(request, "history.html", {
            "records": _history_records(n), "notice": _history_notice(request),
        })

    @app.get("/history.json")
    def history_json(user: Annotated[str, Depends(app.state.auth)], n: int = 100):
        return _history_records(n)

    @app.post("/history/clear")
    def history_clear(request: Request, user: Annotated[str, Depends(app.state.auth)],
                      before: Annotated[str, Form()]):
        """Prune query history older than a local calendar date (exclusive, audited)."""
        import datetime
        from urllib.parse import quote

        from fastapi.responses import RedirectResponse
        try:
            day = datetime.datetime.strptime((before or "").strip(), "%Y-%m-%d")
        except ValueError:
            return templates.TemplateResponse(request, "error.html",
                                              {"message": "Pick a valid date (YYYY-MM-DD) to clear history before."})
        removed = audit.prune_history(before=day.astimezone().timestamp())
        audit.record(event="history_clear", status="ok", user=user,
                     extra={"before": before, "removed": removed})
        return RedirectResponse(f"/history?cleared={removed}&before={quote(before)}", status_code=303)

    @app.post("/history/clear-all")
    def history_clear_all(request: Request, user: Annotated[str, Depends(app.state.auth)]):
        """Remove every query-history entry; connection/audit events are kept."""
        from fastapi.responses import RedirectResponse
        removed = audit.clear_history()
        audit.record(event="history_clear", status="ok", user=user,
                     extra={"all": True, "removed": removed})
        if "application/json" in (request.headers.get("accept") or ""):
            return JSONResponse({"ok": True, "removed": removed})
        return RedirectResponse(f"/history?cleared={removed}&all=1", status_code=303)

    @app.post("/history/delete")
    def history_delete(request: Request, user: Annotated[str, Depends(app.state.auth)],
                       event_id: Annotated[str, Form()] = ""):
        """Delete one query-history entry by id (audited; other events kept)."""
        from fastapi.responses import RedirectResponse
        removed = audit.delete_history({event_id} if event_id else set())
        if removed:
            audit.record(event="history_delete", status="ok", user=user,
                         extra={"event_id": event_id, "removed": removed})
        if "application/json" in (request.headers.get("accept") or ""):
            return JSONResponse({"ok": bool(removed), "removed": removed})
        return RedirectResponse(f"/history?deleted={removed}", status_code=303)

    return app


def _safe_count(eng: DuckDBEngine, sql: str, variables: dict[str, str] | None = None):
    try:
        return eng.query(sql, max_rows=1, variables=variables).rows[0][0]
    except QueryCancelledError:
        raise
    except Exception:  # noqa: BLE001 - count is advisory; pagination still works
        return None


def _truthy(raw: str | None) -> bool:
    return str(raw or "").strip().lower() in {"1", "true", "yes", "on"}


def _int_or(raw: str | int | None, default: int, *, minimum: int | None = None) -> int:
    """Lenient int parsing for HTML form fields (empty/invalid -> default)."""
    try:
        value = int(str(raw).strip()) if raw is not None and str(raw).strip() else default
    except (TypeError, ValueError):
        value = default
    if minimum is not None and value < minimum:
        value = minimum
    return value


def _parse_vars(raw: str) -> dict[str, str]:
    """Parse the UI's variables JSON. Invalid input is ignored (never executed)."""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): "" if v is None else str(v) for k, v in data.items()}


def _parse_functions(raw: str) -> list[dict[str, str]]:
    """Parse the editor's local function definitions (validated by the engine)."""
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []
    out: list[dict[str, str]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        out.append({"name": name, "args": str(item.get("args") or ""),
                    "body": str(item.get("body") or "")})
    return out


def _default_sql(src: str) -> str:
    if src:
        return "SELECT *\nFROM src\nLIMIT 100"
    return ""


def _strip_query(url: str) -> str:
    """Remove query string / userinfo (may contain tokens) before logging."""
    from urllib.parse import urlparse
    p = urlparse(url)
    if p.scheme and p.netloc:
        host = p.hostname or ""
        return f"{p.scheme}://{host}{':' + str(p.port) if p.port else ''}{p.path}"
    return url


def _fmt_mtime(mtime: float) -> str:
    if not mtime:
        return ""
    import datetime
    return datetime.datetime.fromtimestamp(mtime, tz=datetime.UTC).strftime("%Y-%m-%d %H:%M UTC")


def _empty_schema() -> dict:
    return {"source": "", "row_count_estimate": None, "columns": [], "nested_fields": [], "sample_rows": []}


def _size(p) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0





app = create_app()


def run(host: str | None = None, port: int | None = None, config: RakeDBConfig | None = None) -> None:
    import uvicorn
    cfg = config or app.state.config
    host = host or cfg.web.host
    port = port or cfg.web.port
    # Safety: never expose beyond localhost without auth.
    if host not in {"127.0.0.1", "localhost", "::1"} and not cfg.web.auth_enabled:
        raise SystemExit(
            "Refusing to bind beyond localhost without authentication. "
            "Set web.auth_enabled=true and provide RAKEDB_WEB_TOKEN or RAKEDB_WEB_PASSWORD. See docs/WEB.md."
        )
    application = create_app(cfg)
    uvicorn.run(application, host=host, port=port, log_level=cfg.log_level.lower())






