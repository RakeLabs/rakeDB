"""Benchmark: synthetic large-volume test against millions of records.

Usage: python benchmarks/bench_large.py [N] [out_dir]
Measures: ingest scan, COUNT, filtered aggregation, streaming, Parquet conversion, Parquet query.
Reports wall time + peak Python RSS (via tracemalloc/resource). DuckDB does the heavy lifting.
"""

from __future__ import annotations

import json
import sys

try:  # Unix-only; benchmarks also run on Windows.
    import resource
except ImportError:  # pragma: no cover - Windows
    resource = None  # type: ignore[assignment]
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rakedb.converter import convert_path
from rakedb.engine import DuckDBEngine


def gen_jsonl(path: Path, n: int) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for i in range(n):
            rec = {
                "e164": f"251{i:09d}", "imsi": f"636{i:012d}",
                "subscriptions": [{
                    "subscriptionId": f"sub-{i}", "bdlRef": "DATA_10GB" if i % 2 == 0 else "VOICE_500",
                    "state": "ACTIVE" if i % 3 else "SUSPENDED", "states": ["ACTIVE"],
                    "bcktInsts": [{"bcktRef": f"b{i}", "name": "DATA_10GB", "bcktType": "DATA",
                                   "balances": [{"unit": "BYTES", "type": "DATA", "initialValue": 10737418240, "currentValue": i, "consumedValue": 1}]}],
                    "balances": [], "lifecycle": {"state": "ACTIVE", "renewalCount": i % 5, "timers": []},
                }],
            }
            fh.write(json.dumps(rec) + "\n")


def _rss_mb() -> float | None:
    """Peak resident memory in MB, or None when the platform cannot report it."""
    if resource is not None:
        try:
            # macOS reports bytes, Linux kilobytes.
            value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            return value / (1024.0 * 1024.0) if sys.platform == "darwin" else value / 1024.0
        except (AttributeError, ValueError):
            return None
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class _ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = _ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        get_info = ctypes.windll.psapi.GetProcessMemoryInfo  # type: ignore[attr-defined]
        get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessMemoryCounters), wintypes.DWORD]
        get_info.restype = wintypes.BOOL
        current = ctypes.windll.kernel32.GetCurrentProcess  # type: ignore[attr-defined]
        current.restype = wintypes.HANDLE
        if get_info(current(), ctypes.byref(counters), counters.cb):
            return counters.PeakWorkingSetSize / (1024.0 * 1024.0)
    return None


def main() -> None:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 1_000_000
    out_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(tempfile.mkdtemp(prefix="rakedb_bench_"))
    out_dir.mkdir(parents=True, exist_ok=True)
    src = out_dir / "bench.jsonl"

    print(f"Generating {n:,} records -> {src}")
    t0 = time.perf_counter(); gen_jsonl(src, n)
    print(f"  generated in {time.perf_counter()-t0:.2f}s, size={src.stat().st_size/1e6:.1f}MB")

    s = str(src).replace("'", "''")
    with DuckDBEngine() as eng:
        t = time.perf_counter(); total = eng.query_json(str(src), "SELECT count(*) FROM {source}").rows[0][0]
        print(f"COUNT(*) JSONL: {total:,} in {time.perf_counter()-t:.3f}s")
        t = time.perf_counter()
        agg = eng.query_json(str(src), "SELECT s.subscription.bdlRef AS b, count(*) FROM {source}, UNNEST(subscriptions) s(subscription) WHERE s.subscription.state = 'ACTIVE' GROUP BY 1 ORDER BY 2 DESC").rows
        print(f"nested filtered GROUP BY: {agg} in {time.perf_counter()-t:.3f}s")
        t = time.perf_counter(); seen = 0
        for batch in eng.stream(f"SELECT e164 FROM read_json_auto('{s}',format='newline_delimited')", batch_size=10_000):
            seen += len(batch.rows)
        print(f"streaming scan: {seen:,} in {time.perf_counter()-t:.3f}s")

    pq = out_dir / "pq"
    t = time.perf_counter(); res = convert_path(src, pq)
    print(f"convert->Parquet: {res.rows_out:,} rows in {time.perf_counter()-t:.3f}s")
    with DuckDBEngine() as eng:
        t = time.perf_counter(); total = eng.query(f"SELECT count(*) FROM read_parquet('{pq}/**/*.parquet', hive_partitioning=true)").rows[0][0]
        print(f"COUNT(*) Parquet: {total:,} in {time.perf_counter()-t:.3f}s")

    rss = _rss_mb()
    print(f"peak RSS: {rss:.0f} MB" if rss is not None else "peak RSS: unavailable on this platform")


if __name__ == "__main__":
    main()
