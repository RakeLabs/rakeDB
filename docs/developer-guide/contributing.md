# Contributing

## Setup

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Unix: source .venv/bin/activate
pip install -e ".[dev]"
rakedb doctor
pytest -m "not slow"
```

## Before you open a change

Run all of these and make them pass:

```bash
ruff check rakedb tests benchmarks
mypy rakedb
pytest
coverage run -m pytest -m "not slow" && coverage report
pip-audit --skip-editable        # if you changed dependencies
python -m pip wheel . --no-deps -w dist
```

## Code style

- Python 3.12+, full type hints on new public functions.
- `ruff` with line length 110; no unused imports or variables.
- Prefer the existing patterns: dataclasses for config/records, explicit
  exception types, no global mutable state without a lock.
- Keep user-facing messages actionable: what failed, why, and what to do.
- Never log credentials, tokens, passwords or key material.
- Keep SQL read-only; do not add write paths to the engine.

## Tests

- Every behavior change needs a regression test.
- Bug fixes should include a test that fails before the fix.
- Do not weaken or delete existing assertions to make a change pass.
- Mark large/slow tests with `@pytest.mark.slow`.
- Use `tmp_path` and fakes, never the real home directory, keyring or network.

## Documentation

- Update the relevant page under `docs/` (and `config.example.yaml` for new
  options, `CHANGELOG.md` for user-visible changes).
- SQL examples must be executed before publishing.
- The in-app Documentation browser serves `docs/`; keep links relative and valid.

## Commit and PR checklist

- [ ] Focused change with a clear rationale
- [ ] Tests added/updated and passing
- [ ] `ruff` and `mypy` clean
- [ ] Docs updated
- [ ] No secrets, personal paths or generated artifacts committed
- [ ] Backward compatibility considered (config keys, CLI flags, APIs)

## Reporting security issues

Do not open a public issue for a vulnerability. Report it privately using the
process described in [`SECURITY.md`](../../SECURITY.md).

## License

Contributions are accepted under Apache-2.0 (see `LICENSE`).
