"""Offline, theme-aware API reference for the web application.

FastAPI's default ``/api/docs`` loads Swagger UI from a public CDN. rakeDB is
designed to run on isolated networks and its Content-Security-Policy only
allows same-origin assets, so that page rendered as an empty shell. This module
turns the OpenAPI schema that FastAPI already generates into a self-contained
reference page (HTML rendered server-side) and enriches it with curated tags,
summaries and descriptions. No third-party assets, no network access.
"""

from __future__ import annotations

import copy
import re
from typing import Any

API_DESCRIPTION = (
    "HTTP interface of the rakeDB web application. Query, browse, export and "
    "administer a rakeDB instance. Every endpoint except /health requires the "
    "configured authentication dependency: none when auth is disabled on "
    "loopback, HTTP Basic or a bearer token when authentication is enabled. "
    "Browser form posts must be same-origin (CSRF check); non-browser clients "
    "without Origin/Referer headers are allowed. Interactive-looking HTML "
    "endpoints return server-rendered fragments used by the web UI."
)

TAG_ORDER: list[tuple[str, str]] = [
    ("system", "System"),
    ("queries", "Queries"),
    ("saved-queries", "Saved queries"),
    ("history", "History"),
    ("sources", "Sources"),
    ("remote", "Remote browsing"),
    ("schema", "Schema, scan and JSON"),
    ("functions", "Functions"),
    ("exports", "Exports"),
    ("storage", "Storage"),
    ("settings", "Settings"),
    ("documentation", "Documentation"),
]

TAG_DESCRIPTIONS: dict[str, str] = {
    "system": "Health check, editor shell and session metadata.",
    "queries": "Run read-only SQL, cancel or inspect a run, explain/profile and export results.",
    "saved-queries": "Reusable named queries stored in the catalog.",
    "history": "Query history backed by the audit log.",
    "sources": "Saved connections, the source explorer and connection tests.",
    "remote": "Browse, select and pull SFTP and HTTP(S) sources.",
    "schema": "Inspect files, inferred schema and bounded JSON trees.",
    "functions": "List DuckDB functions/macros and validate user-defined macros.",
    "exports": "Stream query results as CSV, JSON or Parquet.",
    "storage": "Measure and clear disposable cache, staging and temp data.",
    "settings": "View and change persisted runtime settings.",
    "documentation": "In-app Markdown documentation and search.",
}

# Path prefixes used to group any operation that is not listed below (new
# routes still appear in the docs without editing this table).
_PREFIX_TAGS: list[tuple[str, str]] = [
    ("/api/", "system"),
    ("/settings", "settings"),
    ("/sources", "sources"),
    ("/sftp", "remote"),
    ("/http", "remote"),
    ("/explore", "sources"),
    ("/query", "queries"),
    ("/queries", "saved-queries"),
    ("/explain", "queries"),
    ("/profile", "queries"),
    ("/export", "exports"),
    ("/history", "history"),
    ("/schema", "schema"),
    ("/scan", "schema"),
    ("/json", "schema"),
    ("/functions", "functions"),
    ("/storage", "storage"),
    ("/docs", "documentation"),
]

# (method, path) -> tag, summary, description. Descriptions explain semantics
# and side effects; field names and types are taken from the OpenAPI schema.
OPERATIONS: dict[tuple[str, str], dict[str, str]] = {
    # ------------------------------------------------------------------ system
    ("GET", "/"): {
        "tag": "system",
        "summary": "SQL editor page",
        "description": "Renders the SQL editor. Optional query parameter `source` pre-fills the source bar.",
    },
    ("GET", "/health"): {
        "tag": "system",
        "summary": "Health check",
        "description": "Unauthenticated liveness probe returning the application title.",
    },
    ("GET", "/session.json"): {
        "tag": "system",
        "summary": "Engine session info",
        "description": "DuckDB version, effective engine settings and the number of available functions.",
    },
    # ----------------------------------------------------------------- queries
    ("POST", "/query"): {
        "tag": "queries",
        "summary": "Run a read-only SQL query",
        "description": "Binds `src` to `source`, executes one read-only statement and returns a server-rendered results fragment (HTML). SQL is validated as SELECT/EXPLAIN/PRAGMA-style only. Optional `variables` are JSON-encoded bind values; `functions` are user macro definitions; `per_file` runs the statement once per file; `mode` selects auto/direct/stage for remote sources.",
    },
    ("POST", "/query/cancel"): {
        "tag": "queries",
        "summary": "Cancel a running query",
        "description": "Requests cancellation of the query identified by `run_id`. Returns `{cancelled: bool}`.",
    },
    ("GET", "/query/progress"): {
        "tag": "queries",
        "summary": "Query progress",
        "description": "Poll phase, downloaded bytes/files and elapsed time for a running or recent `run_id`.",
    },
    ("GET", "/query/result"): {
        "tag": "queries",
        "summary": "Stored result fragment",
        "description": "Returns the cached HTML result for `run_id` (used when paging without re-running the query).",
    },
    ("POST", "/explain"): {
        "tag": "queries",
        "summary": "Explain a query plan",
        "description": "Runs EXPLAIN for `sql` against `source` and returns the plan as HTML. Does not execute the query.",
    },
    ("POST", "/profile"): {
        "tag": "queries",
        "summary": "Profile a query",
        "description": "Executes the query with profiling enabled and returns operator timings and column statistics as HTML.",
    },
    # ---------------------------------------------------------- saved queries
    ("GET", "/queries.json"): {
        "tag": "saved-queries",
        "summary": "List saved queries",
        "description": "Returns saved queries and folder names, optionally filtered by `folder` and free-text `q`.",
    },
    ("POST", "/queries/save"): {
        "tag": "saved-queries",
        "summary": "Create or update a saved query",
        "description": "Saves `sql` under `name` (optionally `folder` and comma-separated `tags`). Pass `id` to update an existing entry. Returns `{ok, id}`.",
    },
    ("POST", "/queries/delete"): {
        "tag": "saved-queries",
        "summary": "Delete a saved query",
        "description": "Deletes the saved query with `id`. Returns `{ok}`.",
    },
    # ---------------------------------------------------------------- history
    ("GET", "/history"): {
        "tag": "history",
        "summary": "History page",
        "description": "Server-rendered query history page (last `n` entries).",
    },
    ("GET", "/history.json"): {
        "tag": "history",
        "summary": "Query history records",
        "description": "Returns up to `n` history records from the audit log, each with an `event_id`.",
    },
    ("POST", "/history/clear"): {
        "tag": "history",
        "summary": "Clear history before a date",
        "description": "Removes query-history entries older than `before` (`YYYY-MM-DD`, local time). Other audit events are kept. Redirects to `/history` for browser posts or returns JSON when requested.",
    },
    ("POST", "/history/clear-all"): {
        "tag": "history",
        "summary": "Clear all query history",
        "description": "Removes every query-history entry while keeping operational audit events. Returns `{ok, removed}` for JSON clients or redirects for forms.",
    },
    ("POST", "/history/delete"): {
        "tag": "history",
        "summary": "Delete history entries",
        "description": "Deletes the query-history entry identified by `event_id` (or comma-separated ids).",
    },
    # ---------------------------------------------------------------- sources
    ("GET", "/sources"): {
        "tag": "sources",
        "summary": "Data sources page",
        "description": "Lists saved connections, the add/edit connection form and cache/temp storage usage. Pass `edit=<id>` to load an existing connection.",
    },
    ("GET", "/explore"): {
        "tag": "sources",
        "summary": "Source explorer",
        "description": "Read-only file listing for `source` with folder rail, name/path filter (`q`), folder filter and an optional preview selection (`file`). Remote sources are listed without downloading files.",
    },
    ("POST", "/sources/save"): {
        "tag": "sources",
        "summary": "Save a connection",
        "description": "Creates or updates a saved connection (`kind`: local, sftp or http). Secrets are never stored in the catalog: an SFTP password goes to the operating-system keyring when available, and a key passphrase is accepted for the test only. Returns the refreshed saved-list HTML.",
    },
    ("POST", "/sources/connect"): {
        "tag": "sources",
        "summary": "Save and open a connection",
        "description": "Saves the connection and redirects (303) to the SQL editor with `source` selected. Passwords/passphrases are used for this process only if the keyring is unavailable.",
    },
    ("POST", "/sources/delete"): {
        "tag": "sources",
        "summary": "Delete a connection",
        "description": "Deletes the saved connection `id` and returns the refreshed saved-list HTML.",
    },
    ("POST", "/sources/test"): {
        "tag": "sources",
        "summary": "Test a connection",
        "description": "With `saved=1` and `id`, tests a stored connection; otherwise tests the submitted non-secret fields (plus ephemeral `password`/`key_passphrase`). Returns a status fragment.",
    },
    ("POST", "/sources/use"): {
        "tag": "sources",
        "summary": "Select a connection",
        "description": "Returns the source bar fragment for connection `id`. With `redirect=1` it redirects (303) to the editor or to `redirect_to` (for example `/explore`).",
    },
    # ----------------------------------------------------------------- remote
    ("GET", "/sftp"): {
        "tag": "remote",
        "summary": "SFTP browser page",
        "description": "Server-rendered SFTP browser shell.",
    },
    ("POST", "/sftp/browse"): {
        "tag": "remote",
        "summary": "List SFTP files",
        "description": "Lists remote files matching `date`/`pattern` and optional `recursive` flag. Credentials are ephemeral and never persisted by this call.",
    },
    ("POST", "/sftp/use"): {
        "tag": "remote",
        "summary": "Select an SFTP source",
        "description": "Returns a source-bar fragment for the described SFTP endpoint (no download).",
    },
    ("POST", "/sftp/pull"): {
        "tag": "remote",
        "summary": "Pull SFTP files",
        "description": "Downloads the matching SFTP selection into the cache/staging area (`mode`: direct, auto or stage) and returns a progress/result fragment.",
    },
    ("POST", "/http/browse"): {
        "tag": "remote",
        "summary": "List HTTP(S) files",
        "description": "Discovers files under an HTTP(S) directory or URL pattern (`url`, `date`, `pattern`, `recursive`).",
    },
    ("POST", "/http/use"): {
        "tag": "remote",
        "summary": "Select an HTTP(S) source",
        "description": "Returns a source-bar fragment for the described HTTP(S) endpoint.",
    },
    ("POST", "/http/pull"): {
        "tag": "remote",
        "summary": "Pull HTTP(S) files",
        "description": "Downloads the matching HTTP(S) selection into the cache and returns a progress/result fragment.",
    },
    # -------------------------------------------------------- schema / JSON
    ("GET", "/schema"): {
        "tag": "schema",
        "summary": "Schema page",
        "description": "Server-rendered schema explorer for `source` (nested fields, types, sample rows).",
    },
    ("GET", "/schema-partial"): {
        "tag": "schema",
        "summary": "Schema fragment",
        "description": "Returns the schema navigator fragment used by the editor; `compact=1` omits heavier details and `discover=1` requests file discovery.",
    },
    ("GET", "/schema.json"): {
        "tag": "schema",
        "summary": "Inferred schema JSON",
        "description": "Returns `{source, row_count_estimate, columns, nested_fields, sample_rows}` for `source`.",
    },
    ("GET", "/scan"): {
        "tag": "schema",
        "summary": "Scan a source",
        "description": "Returns file count, total size, discovered files and schema summary: `{source, files, file_count, total_size_bytes, schema, error}`.",
    },
    ("GET", "/scan-partial"): {
        "tag": "schema",
        "summary": "Scan status fragment",
        "description": "Returns the HTML scan hint/fragment used by the source bar.",
    },
    ("GET", "/json"): {
        "tag": "schema",
        "summary": "JSON explorer page",
        "description": "Server-rendered bounded JSON tree browser for `source`. Pass `file` to preload a specific file from the listing.",
    },
    ("POST", "/json/tree"): {
        "tag": "schema",
        "summary": "JSON tree payload",
        "description": "Returns a bounded JSON tree payload for `source`/`file`, or `{error, files}` when the file cannot be parsed.",
    },
    # -------------------------------------------------------------- functions
    ("GET", "/functions"): {
        "tag": "functions",
        "summary": "Functions page",
        "description": "Server-rendered list of DuckDB functions and user-defined macros.",
    },
    ("GET", "/functions.json"): {
        "tag": "functions",
        "summary": "List functions",
        "description": "Returns function metadata: name, type, signatures and description.",
    },
    ("POST", "/functions/validate"): {
        "tag": "functions",
        "summary": "Validate a macro",
        "description": "Compiles `name(args) -> body` in a scratch session without saving it. Returns `{ok: true}` or `{ok: false, error}`.",
    },
    # ---------------------------------------------------------------- exports
    ("POST", "/export"): {
        "tag": "exports",
        "summary": "Export query results",
        "description": "Streams the result of `sql` against `source` in `fmt` (`csv`, `json`, `jsonl` or `parquet`), optionally masked by the PII settings.",
    },
    # ---------------------------------------------------------------- storage
    ("GET", "/storage.json"): {
        "tag": "storage",
        "summary": "Storage usage",
        "description": "Measures disposable areas: `{areas:[{key,label,bytes,files,exists,paths}], total_bytes, total_files}`.",
    },
    ("POST", "/storage/clear"): {
        "tag": "storage",
        "summary": "Clear disposable storage",
        "description": "Removes files in `kind` (`cache`, `staging`, `temp` or `all`). Catalog, audit log, settings and exported Parquet are never removed; files held open by a query are kept and the request is refused while a query is running. Returns the refreshed storage card HTML.",
    },
    # --------------------------------------------------------------- settings
    ("GET", "/settings"): {
        "tag": "settings",
        "summary": "Settings page",
        "description": "Server-rendered settings editor grouped by storage, engine, workspace, JSON, cache, remote, privacy and converter. Shows the persisted settings file, environment-managed fields (read-only) and disposable storage usage.",
    },
    ("POST", "/settings"): {
        "tag": "settings",
        "summary": "Save settings",
        "description": "Accepts any submitted editable setting keys (for example `engine.temp_directory`, `web.page_size`, `pii.enabled`). Values are validated and directory paths are checked for writability before anything changes; storage areas must not overlap. Only values that differ from the YAML/environment baseline are persisted to `<home>/settings.json`. Redirects (303) to `/settings?saved=N`; validation failures return the page with status 400 and the submitted values preserved. Environment-managed fields are ignored.",
    },
    ("POST", "/settings/reset"): {
        "tag": "settings",
        "summary": "Reset settings",
        "description": "Deletes the settings file and restores all non-environment values to the YAML/default baseline. Redirects (303) to `/settings?reset=1`.",
    },
    ("GET", "/settings.json"): {
        "tag": "settings",
        "summary": "Settings JSON",
        "description": "Returns `{summary:{file,exists,modified,env_managed,updated_at,updated_by}, values, defaults}` for editable settings.",
    },
    # ----------------------------------------------------------- documentation
    ("GET", "/docs"): {
        "tag": "documentation",
        "summary": "Documentation index",
        "description": "In-app documentation home rendered from `docs/README.md`.",
    },
    ("GET", "/docs/{doc_path}"): {
        "tag": "documentation",
        "summary": "Documentation page",
        "description": "Renders a Markdown file under `docs/` with navigation, previous/next links and syntax highlighting.",
    },
    ("GET", "/docs-search.json"): {
        "tag": "documentation",
        "summary": "Search documentation",
        "description": "Returns matching pages and snippets for query `q`.",
    },
}


def _tag_for(method: str, path: str) -> str:
    meta = OPERATIONS.get((method, path))
    if meta:
        return meta["tag"]
    for prefix, tag in _PREFIX_TAGS:
        if path == prefix or path.startswith(prefix):
            return tag
    return "system"


def enrich_openapi(schema: dict[str, Any], *, title: str = "rakeDB") -> dict[str, Any]:
    """Return a copy of ``schema`` with tags, summaries and descriptions."""
    out = copy.deepcopy(schema)
    info = out.setdefault("info", {})
    info["title"] = title
    info.setdefault("version", "1.0.0")
    info["description"] = API_DESCRIPTION
    out["info"] = info
    out["externalDocs"] = {
        "description": "Full endpoint reference in the in-app documentation",
        "url": "/docs/reference/api-reference",
    }
    present_tags: set[str] = set()
    paths = out.get("paths", {})
    for path, item in paths.items():
        for method, operation in item.items():
            verb = method.upper()
            if verb not in {"GET", "POST", "PUT", "PATCH", "DELETE"} or not isinstance(operation, dict):
                continue
            meta = OPERATIONS.get((verb, path))
            tag = meta["tag"] if meta else _tag_for(verb, path)
            present_tags.add(tag)
            operation["tags"] = [tag]
            if meta:
                operation["summary"] = meta["summary"]
                operation["description"] = meta["description"]
            else:
                operation.setdefault("summary", verb.title() + " " + path)
    ordered = [t for t in TAG_ORDER if t[0] in present_tags]
    out["tags"] = [
        {"name": key, "description": TAG_DESCRIPTIONS.get(key, "")}
        for key, _title in ordered
    ]
    return out


# --------------------------------------------------------------------------
# View model for the HTML reference
# --------------------------------------------------------------------------

def _anchor(method: str, path: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", f"{method}-{path}".lower()).strip("-")
    return f"op-{slug}"


def _resolve_ref(schema: dict[str, Any], components: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
        name = ref.rsplit("/", 1)[-1]
        target = components.get("schemas", {}).get(name)
        if isinstance(target, dict):
            return target
    return schema


def _type_label(schema: Any, components: dict[str, Any]) -> str:
    if not isinstance(schema, dict):
        return "any"
    if "$ref" in schema:
        return str(schema["$ref"]).rsplit("/", 1)[-1]
    if "anyOf" in schema and isinstance(schema["anyOf"], list):
        parts = [_type_label(part, components) for part in schema["anyOf"]]
        unique: list[str] = []
        for part in parts:
            if part not in unique:
                unique.append(part)
        return " | ".join(unique)
    if "enum" in schema and isinstance(schema["enum"], list):
        return " | ".join(str(v) for v in schema["enum"])
    kind = schema.get("type")
    if isinstance(kind, list):
        return " | ".join(str(v) for v in kind)
    fmt = schema.get("format")
    if kind and fmt:
        return f"{kind} ({fmt})"
    return str(kind or "any")


def _default_label(value: Any) -> str:
    if value is None:
        return ""
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value == "":
        return '(empty)'
    return str(value)


def _body_view(operation: dict[str, Any], components: dict[str, Any]) -> dict[str, Any] | None:
    content = (operation.get("requestBody") or {}).get("content") or {}
    for content_type, media in content.items():
        schema = _resolve_ref(media.get("schema") or {}, components)
        properties = schema.get("properties") or {}
        required = set(schema.get("required") or [])
        fields: list[dict[str, Any]] = []
        for name, prop in properties.items():
            if not isinstance(prop, dict):
                continue
            fields.append({
                "name": name,
                "type": _type_label(prop, components),
                "required": name in required,
                "default": _default_label(prop.get("default")),
                "description": str(prop.get("description") or ""),
            })
        return {"content_type": content_type, "title": str(schema.get("title") or ""), "fields": fields}
    return None


def docs_view(schema: dict[str, Any]) -> list[dict[str, Any]]:
    """Group operations by tag into a list ready for ``apidocs.html``."""
    components = schema.get("components") or {}
    grouped: dict[str, list[dict[str, Any]]] = {}
    for path, item in (schema.get("paths") or {}).items():
        for method, operation in item.items():
            verb = method.upper()
            if verb not in {"GET", "POST", "PUT", "PATCH", "DELETE"} or not isinstance(operation, dict):
                continue
            tags = operation.get("tags") or [_tag_for(verb, path)]
            tag = str(tags[0])
            params: list[dict[str, Any]] = []
            for param in operation.get("parameters") or []:
                if not isinstance(param, dict):
                    continue
                params.append({
                    "name": str(param.get("name") or ""),
                    "in": str(param.get("in") or ""),
                    "required": bool(param.get("required")),
                    "type": _type_label(param.get("schema") or {}, components),
                    "description": str(param.get("description") or ""),
                })
            responses: list[dict[str, Any]] = []
            for code, response in (operation.get("responses") or {}).items():
                if not isinstance(response, dict):
                    continue
                content_types = sorted((response.get("content") or {}).keys())
                responses.append({
                    "code": str(code),
                    "description": str(response.get("description") or ""),
                    "content_types": ", ".join(content_types),
                })
            summary = str(operation.get("summary") or f"{verb} {path}")
            description = str(operation.get("description") or "")
            anchor = _anchor(verb, path)
            grouped.setdefault(tag, []).append({
                "method": verb,
                "method_lower": verb.lower(),
                "path": path,
                "anchor": anchor,
                "summary": summary,
                "description": description,
                "needs_auth": bool(operation.get("security")),
                "parameters": params,
                "body": _body_view(operation, components),
                "responses": responses,
                "search": f"{verb} {path} {summary} {description}".lower(),
            })
    groups: list[dict[str, Any]] = []
    ordered_tags = [key for key, _title in TAG_ORDER if key in grouped]
    ordered_tags += [key for key in grouped if key not in ordered_tags]
    titles = dict(TAG_ORDER)
    for tag in ordered_tags:
        ops = sorted(grouped[tag], key=lambda op: op["path"])
        groups.append({
            "key": tag,
            "title": titles.get(tag, tag.title()),
            "description": TAG_DESCRIPTIONS.get(tag, ""),
            "ops": ops,
        })
    return groups


def count_operations(groups: list[dict[str, Any]]) -> int:
    return sum(len(group["ops"]) for group in groups)
