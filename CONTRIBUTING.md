# Contributing to rakeDB

Thanks for your interest in improving rakeDB. This file is the short entry
point; the detailed guide lives in
[`docs/developer-guide/contributing.md`](docs/developer-guide/contributing.md).

## Quick start

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Unix/macOS: source .venv/bin/activate
pip install -e ".[dev]"
rakedb doctor
pytest -m "not slow"
```

## Before opening a change

Run the same checks as CI and make them pass:

```bash
ruff check rakedb tests benchmarks
mypy rakedb
pytest
coverage run -m pytest -m "not slow" && coverage report
pip-audit --skip-editable        # if you changed dependencies
python -m pip wheel . --no-deps -w dist
```

## Guidelines

- Python 3.12+; keep full type hints on new public functions.
- Every behavior change needs a regression test; never weaken or delete
  existing assertions to make a change pass.
- Keep SQL read-only, sources read-only and credentials out of logs/config.
- Use synthetic test data and `tmp_path`; never depend on a personal machine,
  local paths, the network or the real home directory.
- Update docs under `docs/`, `config.example.yaml` for new options, and
  `CHANGELOG.md` for user-visible changes.
- Do not commit secrets, personal paths, generated artifacts or `.venv`.
- Contributions are accepted under Apache-2.0 (see [`LICENSE`](LICENSE)).

## Security and community

- Report vulnerabilities privately as described in [`SECURITY.md`](SECURITY.md),
  not in a public issue.
- Participation is governed by [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md).
