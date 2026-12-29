# Security Policy

## Supported versions

rakeDB **1.0.x** is the current release line and receives security fixes.
Pre-release snapshots and older versions are not supported.

## Reporting a vulnerability

Please do **not** open a public issue, discussion or pull request for a
vulnerability.

Report vulnerabilities privately through the repository host's security
advisory / private vulnerability reporting feature (for example, the
"Report a vulnerability" button on the repository's Security tab). If the
repository host does not offer private reporting, contact the project
maintainers privately rather than opening a public issue. Include:

- affected version or commit and your environment (OS, Python, DuckDB);
- a minimal reproduction or proof of concept;
- the impact and any preconditions (for example auth enabled, non-localhost
  binding, a specific source adapter or export format);
- any suggested fix or mitigation, if you have one.

Please avoid including real credentials or personal data in reports; use
synthetic values. Do not test against systems or data you do not own or have
permission to test.

## What to expect

Maintainers will acknowledge the report as soon as practical, investigate it,
and coordinate disclosure with you. This project does not promise a fixed
response or fix deadline. Please allow time for a fix before public disclosure.

## Scope

In scope (examples):

- authentication or CSRF bypasses in the web UI/API, or bypass of the
  beyond-localhost auth requirement;
- read-only SQL guard bypasses that allow mutation or file writes via the
  engine;
- path traversal, source-root or remote-host allowlist bypass (including via
  HTTP redirects, listing links, or DuckDB extension loading), or unexpected
  file access through `/docs` or static asset routes;
- credential leakage in logs, audit records, config handling, error messages or
  exported data;
- cross-site scripting or HTML injection in server-rendered pages or the API
  documentation.

Out of scope:

- vulnerabilities in third-party dependencies (report them upstream; this
  project runs `pip-audit` in CI);
- running the server without authentication on loopback, or serving plain HTTP
  without TLS in front of a reachable deployment, when configured as documented;
- social engineering, physical access, or a compromised local machine/browser;
- the bundled synthetic fixtures, example data and screenshots.

## Security model notes

- Web auth is disabled by default for localhost use; binding beyond localhost
  requires enabling auth and providing a bearer token or Basic password.
  Put TLS in front of any reachable deployment and use a reverse proxy for rate
  limiting.
- SQL is validated as read-only but that is a safety guard, not a sandbox
  against untrusted SQL users; use `web.allowed_source_roots` and
  `web.allowed_remote_hosts` when exposing the UI. The HTTP host allowlist is
  enforced on redirects and listing links, and DuckDB extension
  auto-install/autoload is disabled so SQL cannot fetch URLs directly around
  the source adapters.
- Secrets are referenced by environment variable name, SSH agent/key file or
  optional OS keyring; plaintext secrets in YAML are rejected. Never commit
  real values to `.env` or config files.
- PII masking is output-side and is not a substitute for access control.

See [`docs/LIMITATIONS.md`](docs/LIMITATIONS.md),
[`docs/OPERATIONAL_SAFETY.md`](docs/OPERATIONAL_SAFETY.md) and
[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) for the documented security model and
residual risks.
