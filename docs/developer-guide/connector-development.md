# Connector Development

This guide shows how to add a new data source type, extend SQL functions, and add
a web integration.

## 1. The source adapter contract

All adapters implement `rakedb.sources.base.SourceAdapter`:

```python
class SourceAdapter(Protocol):
    def list_files(self, path: str, *, recursive: bool = True,
                   pattern: str | None = None, date: str | None = None) -> list[RemoteFileInfo]: ...
    def read_bytes(self, path: str, *, offset: int = 0, length: int | None = None) -> bytes: ...
    def download(self, remote: str, local: Path, *, resume: bool = True) -> Path: ...
```

`RemoteFileInfo` is `(path, name, size, mtime, is_dir)`.

Look at `LocalSource` (`rakedb/sources/local.py`) for the simplest implementation,
`HttpSource` (`http.py`) for a client-based one, and `SftpSource` (`sftp.py`) for a
credentialed one.

## 2. A minimal connector

```python
# rakedb/sources/example.py
from pathlib import Path
from ..exceptions import SourceNotFoundError
from .base import RemoteFileInfo, SourceAdapter

class ExampleSource(SourceAdapter):
    def __init__(self, root: str):
        self.root = Path(root)

    def list_files(self, path: str, *, recursive=True, pattern=None, date=None):
        base = self.root / path.lstrip("/")
        if not base.exists():
            raise SourceNotFoundError(f"Example source not found: {base}")
        it = base.rglob("*") if recursive else base.glob("*")
        out = []
        for p in it:
            if not p.is_file():
                continue
            if pattern and not p.match(pattern):
                continue
            if date and date not in str(p):
                continue
            st = p.stat()
            out.append(RemoteFileInfo(path=str(p), name=p.name, size=st.st_size,
                                      mtime=st.st_mtime, is_dir=False))
        return sorted(out, key=lambda f: f.path)

    def read_bytes(self, path, *, offset=0, length=None):
        with open(path, "rb") as fh:
            fh.seek(offset)
            return fh.read(length) if length is not None else fh.read()

    def download(self, remote, local, *, resume=True):
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(Path(remote).read_bytes())
        return local
```

## 3. Wire it into URI resolution

`rakedb/sources/resolve.py` dispatches by scheme. Add a branch:

```python
if uri.startswith("example://"):
    return resolve_example_source(uri, cache=cache, ...)
```

If it should support the web editor, also teach `rakedb/web/app.py`:

- `_ensure_source_allowed` (host/path allowlist),
- `_remote_listing` / `_remote_summary` (schema/scan panels),
- `_source_value_for_saved` (saved connections),
- the editor template tab (`rakedb/web/templates/editor.html`).

Keep credentials out of the catalog: store only non-secret fields, resolve
secrets at use time (see `sources/credentials.py`).

## 4. Tests for a connector

```python
# tests/test_example_source.py
def test_example_lists_and_reads(tmp_path):
    (tmp_path / "a.jsonl").write_text('{"n":1}\n', encoding="utf-8")
    src = ExampleSource(str(tmp_path))
    files = src.list_files("/", pattern="*.jsonl")
    assert [f.name for f in files] == ["a.jsonl"]
    assert b"n" in src.read_bytes(files[0].path)
```

Test against a real local server or a fake transport, as the existing
`test_http_source.py` and `test_remote.py` do.

## 5. Extending SQL functions

### Engine macros (every connection)

`rakedb/engine/macros.py` registers SQL from `UNNEST_MACROS_SQL`
(`engine/nested.py`). Add a `CREATE OR REPLACE MACRO ...` statement there and a
test in `tests/test_engine.py`.

```sql
CREATE OR REPLACE MACRO rakedb_my_helper(x) AS (x * 2);
```

### Session-local functions (one query)

The web editor sends `functions=[{name, args, body}]`; `create_macros` validates
the name and re-parses the definition, then runs
`CREATE OR REPLACE TEMP MACRO name(args) AS (body)`.

### Web function validator

`POST /functions/validate` compiles a definition in a scratch engine without
saving it. Add UI support in `rakedb/web/templates/functions.html` if needed.

## 6. Extending the web app

1. Add the route in `rakedb/web/app.py` (`@app.get` / `@app.post`).
2. Add a template in `rakedb/web/templates/` and link it from `base.html` nav or a
   page.
3. Add styles to `rakedb/web/static/rakedb.css` (the asset version hash updates
   automatically from the file contents).
4. Guard new state with a lock if it is shared between requests.
5. Add a `TestClient` test in `tests/test_web.py`, including auth/CSRF behavior.

## 7. Extending configuration

Add a field to the right dataclass in `rakedb/config.py` (it is automatically
readable from YAML and `RAKEDB_SECTION__KEY` env vars), document it in
`docs/reference/configuration-reference.md` and `config.example.yaml`, and add a
round-trip test.

## 8. Checklist

- [ ] Adapter implements all three methods and raises rakeDB exceptions.
- [ ] URI scheme wired through resolve and (optionally) the web.
- [ ] Secrets never stored or logged.
- [ ] Cancellation respected in long loops (`cancel_event`).
- [ ] Tests cover success, empty, missing, malformed and permission errors.
- [ ] Docs updated (this guide or the relevant reference page).
- [ ] `ruff`, `mypy`, `pytest` pass.
