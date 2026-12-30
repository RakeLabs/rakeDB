# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Sponsorship support (`.github/FUNDING.yml`, `SPONSORS.md`, README sponsor section)
  and a 1280x640 social preview image (`docs/images/social-preview.png`).

### Security
- Enforced source and remote-host allowlists consistently in local `/query`
  mode, `/scan-partial`, `/sources/test`, and remote source resolution.
- HTTP host allowlists now cover redirects and HTML listing links, and HTTP
  direct mode honors the configured HTTP settings.
- Disabled DuckDB extension auto-install/autoload so read-only SQL cannot fetch
  URLs through `httpfs` and bypass source/host allowlists or HTTP auth.
- `DuckDBEngine.explain()` now enforces read-only validation, and DuckDB
  resource-limit settings are escaped as SQL string literals.
- Rejected protocol-relative and backslash redirect targets in `/sources/use`;
  staging manifest paths are confined to the staging directory.
- On POSIX, the default home directory is created/kept `0700` and new audit and
  catalog files are set to `0600` (best effort).

### Fixed
- Invalid numeric `RAKEDB_*` environment variables raise `ConfigError` naming
  the variable instead of an uncaught `ValueError`.
- Corrected `config.example.yaml` (`date_regex` escape) so the shipped example
  loads without a YAML error.
- Masked Excel export now renders timezone-aware timestamps, dates, times,
  decimals and binary values safely instead of failing in openpyxl.

### Changed
- Release metadata now marks the project as Production/Stable.
- Tightened the DuckDB requirement to `>=2.0.0,<3.0.0` (the tested 2.x line).
- Development test dependency `httpx2` removes the Starlette `TestClient`
  deprecation warning.
- Rewrote `README.md` as a developer-focused landing page with quick-start
  examples, UI screenshots, CLI cheat sheet, security model and architecture
  overview.
- Added PyPI project URLs, `pip install rakedb` installation instructions and
  a trusted-publishing workflow triggered by GitHub releases.

### Tests
- Added real-protocol SFTP end-to-end tests using an in-process Paramiko SSH
  server (strict host-key verification, password auth, filters, resumable pull,
  cache reuse, engine query via `sftp://`, and web browse/pull), plus POSIX
  permission checks for the home directory, audit log and catalog.

## [1.0.0] - 2026-12-16

### Added
- Brand logo (icon-only, transparent) in light and dark variants, used in the
  sidebar and as the browser favicon; README shows the theme-aware logo.
- Results workbench: typed grid, column profiling, nested JSON inspector,
  filters, column pin/hide/reorder/resize, row selection, export.
- Workspace features: command palette, saved queries, snippets, keyboard
  shortcuts, SQL formatting, saved connections.
- JSON Explorer with bounded tree preview, path panel and map-document view.
- Storage maintenance (`rakedb clean`, web cache card).
- Configurable DuckDB resource limits and read-only query validation.
- CI for lint, types, coverage, dependency audit and wheel smoke tests.
- Open-source project files: `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`,
  `SECURITY.md`, `.env.example`, `.editorconfig` and `CITATION.cff`.
- `rakedb scan` entry in the README CLI table; brand asset mapping in `logo/README.md`.

### Changed
- Renamed the project and distribution from `subquery` to **rakeDB**
  (`rakedb` package/CLI, `RAKEDB_*` environment variables, `~/.rakedb`).
- Removed the telecom-specific helper package, CLI commands and macro toggle;
  generic PII masking and nested-array helpers remain.
- All web assets are vendored (no CDN); CSP remains `'self'` plus the inline
  allowances required by the server-rendered UI.
- Test fixtures are synthetic; documentation and metadata are dataset-agnostic.
- Refreshed documentation screenshots from a synthetic demo workspace.
- Generalized internal dataset wording in performance docs and source comments;
  removed stale internal report links and old benchmark tables from public docs.
- Normalized UTF-8 encoding (removed BOMs and repaired mojibake in docs and
  templates) and refreshed testing counts/coverage guidance.

### Fixed
- Removed dead template/artifacts; fixed import hygiene and credential-map locking.
- Genericized example hostnames and removed personal environment references.
- Saved local connections keep their filename pattern and date filter, and the
  options are applied consistently to queries, schema/scan and the JSON explorer.
- Stop now cancels a running query immediately (including before the SQL phase)
  and the editor shows a stopping state instead of accepting duplicate stops.
- Query history can be deleted per entry, cleared by date (with an explicit
  result notice) or cleared entirely; other audit events are preserved.
- Centered and strengthened the sidebar brand lockup.
- Documentation pages show a single theme-correct logo from the sidebar (removed
  the redundant logo inside the documentation article).

### Removed
- Internal audit reports and assets, generated caches/build outputs, and
  unreferenced legacy logo images no longer shipped in the repository.
- Unused dev dependencies (`respx`, `pytest-asyncio`) and their pytest config,
  since the suite has no async tests or recorded HTTP mocks.
