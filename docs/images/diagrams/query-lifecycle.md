# Query Lifecycle Diagram

```mermaid
sequenceDiagram
    participant U as User (CLI/Web)
    participant A as Web route / CLI command
    participant E as DuckDBEngine
    participant S as Sources
    participant D as DuckDB

    U->>A: SQL + source
    A->>A: validate source (allowlist)
    A->>E: query_json(source, sql)
    E->>S: expand/discover or resolve remote
    S-->>E: local file paths
    E->>D: CREATE TEMP VIEW over read_json*/read_parquet
    E->>E: _reject_non_readonly(sql)
    E->>D: execute SQL
    D-->>E: result batches (fetchmany)
    E-->>A: QueryResult
    A->>A: mask PII (optional), render/export
    A->>A: audit record
    A-->>U: table / JSON / CSV / HTML
```

Cancellation can arrive between any two steps: the run registry holds a cancel
event and the engine; `interrupt()` sets the flag and calls DuckDB's
`conn.interrupt()`. Remote loops check the event between windows/files.
