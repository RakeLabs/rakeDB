"""Scale test: many files x many records (default 5000 files x 2000 records = 10M).

Generates compact nested JSONL directly into day-partitioned files with DuckDB,
then measures schema scan, aggregations, UNNEST, filtering, streaming and
pagination over the whole set in ONE connector, reporting wall time and peak RSS.

Usage:
    python benchmarks/scale_5000x2000.py --workdir ./_scale [--files 5000] [--per-file 2000] [--reuse]
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import duckdb
import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

RECORD_SQL = """
SELECT
  '2517' || lpad((i + {offset})::VARCHAR, 8, '0') AS e164,
  [ {{
    'bdlRef': 'D' || ((i + {offset}) % 20),
    'state': CASE WHEN (i + {offset}) % 3 = 0 THEN 'ACTIVE' ELSE 'SUSPENDED' END,
    'balances': [ {{'unit':'BYTES','currentValue': (i + {offset}) % 1000000}} ]
  }} ] AS subscriptions
FROM range({per_file}) r(i)
"""


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def generate(root: Path, files: int, per_file: int) -> tuple[int, int]:
    """Write files directly (no big intermediate) into day-* folders."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'")
    written = total_bytes = 0
    started = time.perf_counter()
    try:
        for idx in range(files):
            day = root / f"day-{idx % 7:02d}"
            day.mkdir(parents=True, exist_ok=True)
            path = day / f"part-{idx:05d}.jsonl"
            if path.exists() and path.stat().st_size > 0:
                written += 1
                total_bytes += path.stat().st_size
                continue
            sql = RECORD_SQL.format(offset=idx * per_file, per_file=per_file)
            target = path.as_posix().replace("'", "''")
            con.execute(f"COPY ({sql}) TO '{target}' (FORMAT JSON, ARRAY false)")
            written += 1
            total_bytes += path.stat().st_size
            if written % 500 == 0:
                print(f"  generated {written}/{files} files · {human(total_bytes)} · "
                      f"{time.perf_counter()-started:.1f}s", flush=True)
    finally:
        con.close()
    return written, total_bytes


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--files", type=int, default=5000)
    ap.add_argument("--per-file", type=int, default=2000)
    ap.add_argument("--workdir", default=str(Path(os.environ.get("TEMP", "/tmp")) / "rakedb_scale"))
    ap.add_argument("--reuse", action="store_true")
    args = ap.parse_args()

    work = Path(args.workdir)
    dumps = work / "dumps"
    home = work / "home"
    home.mkdir(parents=True, exist_ok=True)
    os.environ["RAKEDB_HOME"] = str(home)

    from rakedb.config import load_config
    from rakedb.engine import DuckDBEngine

    proc = psutil.Process(os.getpid())

    def peak_mb() -> float:
        info = proc.memory_info()
        return getattr(info, "peak_wset", info.rss) / 1024**2

    total_records = args.files * args.per_file
    print(f"Scale test: {args.files:,} files x {args.per_file:,} records = {total_records:,} records", flush=True)

    t0 = time.perf_counter()
    n_files, n_bytes = generate(dumps, args.files, args.per_file)
    print(f"Generated {n_files:,} files, {human(n_bytes)} in {time.perf_counter()-t0:.1f}s", flush=True)

    cfg = load_config()
    cfg.engine.memory_limit = "1GB"
    cfg.engine.temp_directory = str(work / "tmp")
    cfg.engine.json_sample_size = 20480
    # Low-memory tuning: fewer threads and no insertion-order buffer.
    cfg.engine.threads = 2
    cfg.engine.preserve_insertion_order = False

    results: list[tuple[str, float, str]] = []

    def timed(label: str, fn) -> None:
        started = time.perf_counter()
        try:
            detail = fn()
            results.append((label, time.perf_counter() - started, str(detail)))
            print(f"[PASS] {label:48s} {time.perf_counter()-started:7.2f}s  peak {peak_mb():6.0f} MB  {detail}", flush=True)
        except Exception as exc:  # noqa: BLE001
            results.append((label, time.perf_counter() - started, f"FAIL {type(exc).__name__}: {exc}"))
            print(f"[FAIL] {label:48s} {time.perf_counter()-started:7.2f}s  {type(exc).__name__}: {exc}", flush=True)

    eng = DuckDBEngine(cfg.engine, cfg.json, temp_directory=str(cfg.temp_dir))
    try:
        timed("open one connector + scan 5000 files (view)", lambda: (
            eng.create_view("src", str(dumps)),
            "view created",
        )[1])
        timed("COUNT(*) over all records", lambda: _eq(eng.query("SELECT count(*) FROM src").rows[0][0], total_records))
        timed("UNNEST subscriptions", lambda: _eq(eng.query(
            "SELECT count(*) FROM src, UNNEST(subscriptions) s(subscription)").rows[0][0], total_records))
        timed("GROUP BY bundle (20 groups)", lambda: _groups(eng))
        timed("filter active subscriptions", lambda: _active(eng, total_records))
        timed("balance aggregate", lambda: _balance(eng))
        timed("streaming 10M rows (batch 100k)", lambda: _stream(eng, total_records))
        timed("server-side pagination (page 50k)", lambda: _page(eng))
        timed("predicate filter on e164", lambda: _eq(
            eng.query("SELECT count(*) FROM src WHERE e164 = '251700123456'").rows[0][0], 1))
    finally:
        eng.close()
    # temp cleaned file removed on close
    leftover = list((work / "tmp").rglob("*.jsonl")) if (work / "tmp").exists() else []
    print(f"temp files left after close: {len(leftover)}")
    print(f"\nPeak process memory: {peak_mb():.0f} MB")
    report = work / "scale_report.md"
    report.write_text(
        "# rakeDB scale test\n\n"
        f"{args.files:,} files x {args.per_file:,} records = **{total_records:,} records**, {human(n_bytes)}\n\n"
        + "\n".join(f"| {label} | {secs:.2f}s | {detail} |" for label, secs, detail in results)
        + f"\n\nPeak process memory: **{peak_mb():.0f} MB** (DuckDB memory_limit 1GB)\n",
        encoding="utf-8",
    )
    print(f"report: {report}")
    return 0


def _eq(got, expected) -> str:
    assert got == expected, f"{got} != {expected}"
    return f"{got:,}"


def _groups(eng) -> str:
    rows = eng.query("SELECT s.subscription.bdlRef AS b, count(*) c FROM src, UNNEST(subscriptions) s(subscription) GROUP BY 1 ORDER BY 1").rows
    assert len(rows) == 20, len(rows)
    return f"{len(rows)} groups, max {max(r[1] for r in rows):,}"


def _active(eng, total) -> str:
    got = eng.query("SELECT count(*) FROM src, UNNEST(subscriptions) s(subscription) WHERE s.subscription.state = 'ACTIVE'").rows[0][0]
    expected = sum(1 for i in range(total) if i % 3 == 0)
    assert got == expected, f"{got} != {expected}"
    return f"{got:,} active"


def _balance(eng) -> str:
    rows = eng.query("""
        SELECT count(*), sum(bal.balance.currentValue)
        FROM src, UNNEST(subscriptions) s(subscription),
             UNNEST(s.subscription.balances) bal(balance)
    """).rows[0]
    return f"{rows[0]:,} balances, sum={rows[1]:,}"


def _stream(eng, total) -> str:
    seen = 0
    max_batch = 0
    for batch in eng.stream("SELECT e164 FROM src", batch_size=100_000):
        seen += len(batch.rows)
        max_batch = max(max_batch, len(batch.rows))
    assert seen == total, f"{seen} != {total}"
    return f"{seen:,} streamed, max batch {max_batch:,}"


def _page(eng) -> str:
    rows = eng.query("SELECT e164 FROM src ORDER BY e164 LIMIT 10 OFFSET 50000").rows
    assert len(rows) == 10, len(rows)
    return f"first {rows[0][0]}"


if __name__ == "__main__":
    raise SystemExit(main())
