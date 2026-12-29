# Architecture Diagram

```mermaid
flowchart TD
    subgraph Front ends
        CLI[CLI - Typer/Rich]
        WEB[Web UI - FastAPI/HTMX/CodeMirror]
        LIB[Python library]
    end
    subgraph Core
        ENG[DuckDBEngine]
        SQL[DuckDB - embedded]
    end
    subgraph Sources
        LOC[Local files/dirs/globs]
        SFTP[SFTP adapter]
        HTTP[HTTP(S) adapter]
        CACHE[Cache + staging]
    end
    subgraph Persistence
        CAT[(SQLite catalog)]
        AUD[(Audit JSONL)]
    end
    CLI --> ENG
    WEB --> ENG
    LIB --> ENG
    ENG --> SQL
    ENG --> LOC
    ENG --> SFTP
    ENG --> HTTP
    SFTP --> CACHE
    HTTP --> CACHE
    CACHE --> ENG
    WEB --> CAT
    CLI --> CAT
    ENG --> AUD
    WEB --> AUD
```

Reading the diagram:

- All three front ends share one engine.
- Remote adapters fill the local cache; the engine only reads local files.
- The SQLite catalog stores metadata (not data); the audit log records queries.
- Data sources are read-only.
