# Testing

## Running the suite

```bash
pytest                       # everything (includes 2 slow tests)
pytest -m "not slow"         # fast feedback
pytest -m slow              # large-volume only
pytest tests/test_web.py -q
pytest -k "history"
coverage run -m pytest -m "not slow" && coverage report
```

On a machine with little free space on the system temp drive, point the test temp
directory elsewhere:

```powershell
# Example: point TEMP at a roomy drive
$env:TEMP='E:\rakedb-test-temp'; $env:TMP=$env:TEMP; pytest
```

The remote-staging tests reserve 1 GB of free disk, so they fail on a nearly full
drive even though the code is fine.

## Markers and configuration

`pyproject.toml`:

```toml
[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-ra --strict-markers"
markers = ["slow: large-volume tests"]
```

`--strict-markers` means a typo in a marker fails the run.

## Layout and fixtures

`tests/conftest.py` provides:

- `sample_path`, `day1_path`, `day2_path` - synthetic nested JSONL fixtures.
- `engine` - a fresh `DuckDBEngine` per test.
- `http_root` - a real local HTTP server serving JSON files, for HTTP source tests.

`tests/fixtures/` contains only synthetic data (see its README).

## What is covered

29 modules, 502 tests (500 fast + 2 slow-marked large-volume tests): engine
behavior, web UI/routes, CLI, config, sources (local/HTTP/fake SFTP plus a
real-protocol in-process SFTP server in `test_sftp_e2e.py`),
cache/staging, converter, catalog, audit, PII, logging, packaging, edge cases
and large-volume runs.

## Writing a test

```python
from pathlib import Path
from rakedb.engine import DuckDBEngine

def test_directory_source(engine: DuckDBEngine, tmp_path: Path) -> None:
    (tmp_path / "a.jsonl").write_text('{"n": 1}\n', encoding="utf-8")
    (tmp_path / "b.jsonl").write_text('{"n": 2}\n', encoding="utf-8")
    result = engine.query_json(str(tmp_path), "SELECT sum(n) FROM {source}")
    assert result.rows == [[3]]
```

Guidelines:

- Use `tmp_path`; never write to the real home/catalog/audit.
- Assert behavior (rows, status, message), not implementation details where possible.
- Cover the failure path too (`pytest.raises`, error text).
- Keep tests deterministic: no sleeps for correctness, no network to the internet.
- For web, use `TestClient(app, client=("127.0.0.1", 50000))` and the `client`
  fixture; set `cfg.web.auth_enabled = False` and
  `allow_localhost_no_auth = True` explicitly.
- For remote sources use the local HTTP server fixture, the real-protocol
  in-process SFTP server in `test_sftp_e2e.py`, or the fake SFTP monkeypatch
  pattern in `test_remote.py` for unit-level error injection.
- Mark genuinely slow/large tests with `@pytest.mark.slow`.

## Fakes and isolation

- `_FakeSftp` in `test_remote.py` replaces the Paramiko transport.
- `_FakeKeyring` in `test_web.py` replaces the OS keyring (`sys.modules["keyring"]`).
- `http_root` starts a real threaded HTTP server on an ephemeral port.

## Coverage

Current fast-suite coverage is 74% overall (8364 statements, 1902 missed;
2724 branches, 552 partial). CI enforces `coverage report --fail-under=70`.
Weak areas: `cli/app.py` (38%), `sources/credentials.py` (53%),
`engine/jsonio.py` (64%), `sources/resolve.py` (64%),
`sources/local.py` and `sources/staging.py` (67%),
`cli/output.py` (69%), `web/app.py` (71%), `sources/sftp.py` (72%), and
`engine/export.py` and `converter/scheduler.py` (70%). Add tests there before
raising the floor.

## CI

`.github/workflows/ci.yml` runs on Ubuntu and Windows with Python 3.12 and 3.13:

1. `ruff check rakedb tests benchmarks`
2. `mypy rakedb`
3. `coverage run -m pytest -m "not slow"` and `pytest -m slow`
4. `coverage report --fail-under=70`
5. `pip-audit --skip-editable`
6. wheel build + fresh-venv smoke test

Run the same commands locally before pushing.

## Debugging a failing test

```bash
pytest tests/test_web.py::test_name -q -vv
pytest -x --pdb
```

For flaky-looking failures, check disk space, leftover temp files and whether the
test touches shared state (home directory, keyring, ports).
