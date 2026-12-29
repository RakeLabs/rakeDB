# Project Structure

```
DBRAKE/
  pyproject.toml            packaging, dependencies, entry points, tool config
  README.md                 project overview
  CHANGELOG.md              release notes
  LICENSE                   Apache-2.0
  CONTRIBUTING.md           how to contribute
  CODE_OF_CONDUCT.md        community guidelines
  SECURITY.md               vulnerability reporting
  CITATION.cff              citation metadata
  .env.example              environment variable names with safe example values
  .editorconfig             editor defaults
  config.example.yaml       every configuration section, commented
  .github/workflows/ci.yml  lint, types, fast+slow tests, coverage, audit, wheel
  rakedb/
    __init__.py             version and public exports
    __main__.py             python -m rakedb
    cli/
      app.py                Typer commands
      output.py             Rich rendering helpers
    web/
      app.py                FastAPI app factory, routes, run()
      auth.py               bearer/basic/localhost auth
      docs.py               in-app documentation browser
      apidocs.py            offline API reference
      remote_query.py       stream/stage classification, LIMIT splitting
      templates/*.html      Jinja pages and HTMX fragments
      static/rakedb.css     UI styles
      static/img/           theme-aware logo wordmark/icon assets
      static/vendor/        HTMX, CodeMirror, sql-formatter (vendored)
    engine/
      engine.py             DuckDBEngine, source relations, read-only rules
      schema.py             schema inference and nested field tree
      nested.py             path_to_sql + UNNEST table macros
      macros.py             registers engine macros
      jsonio.py             JSON/JSONL detection, parsing, pre-clean
      jsonmap.py            id-keyed map flattening with budgets/cache
      export.py             streaming export to CSV/JSON/Parquet/Excel
      masked.py             masked exports
      pagination.py         server-side pagination helpers
    sources/
      base.py               SourceAdapter protocol + RemoteFileInfo
      local.py              local filesystem discovery/listing
      sftp.py               Paramiko SFTP adapter
      http.py               HTTP/HTTPS adapter
      remote.py             URI parsing, remote selection, streaming windows
      resolve.py            scheme dispatch (sftp/http/file)
      cache.py              cache index, LRU/age eviction, leases
      staging.py            bounded staging to Parquet
      credentials.py        SFTP credential resolution, keyring
    catalog/
      catalog.py            SQLite catalog
    converter/
      converter.py          JSON -> partitioned Parquet
      scheduler.py          periodic conversion
    audit.py                append-only JSONL audit
    pii.py                  output-side masking
    config.py               dataclass config + YAML/env loading
    settings.py             persisted web Settings (settings.json)
    logging.py              structlog setup + secret scrubbing
    maintenance.py          storage areas and cleanup
    jsonpreview.py          bounded JSON tree preview
    exceptions.py           error hierarchy
    py.typed                PEP 561 marker
  tests/
    conftest.py             fixtures (sample data, engine, HTTP server)
    test_*.py               28 test modules
    fixtures/               synthetic nested JSON/JSONL corpora
  benchmarks/               performance and end-to-end scripts
  examples/                 worked case study with synthetic data
  docs/                     this documentation
  logo/                     original brand masters (not packaged)
```

## Where to look for what

| I want to... | Look at |
|---|---|
| add a CLI command | `rakedb/cli/app.py` |
| add a web page/route | `rakedb/web/app.py` + `rakedb/web/templates/` |
| change SQL validation | `DuckDBEngine._reject_non_readonly` |
| change source discovery | `rakedb/sources/local.py`, `engine.expand_sources` |
| add a source scheme | `rakedb/sources/resolve.py` + an adapter |
| change schema inference | `rakedb/engine/schema.py` |
| change JSON parsing | `rakedb/engine/jsonio.py`, `jsonmap.py` |
| change caching | `rakedb/sources/cache.py` |
| change config | `rakedb/config.py` |
| change persisted settings | `rakedb/settings.py` |
| change audit/pii | `rakedb/audit.py`, `rakedb/pii.py` |
| add tests | `tests/test_<area>.py` |
