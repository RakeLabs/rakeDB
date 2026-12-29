"""Benchmark: many complex, real-world-shaped JSON API files.

The raw payloads are real public API responses (GitHub, DummyJSON, NYC Open
Data 311, Open Library), downloaded once into ``--raw``. The script splits
them into JSONL corpora at several file counts, then measures scan, filter,
group-by, nested-field and schema-discovery performance, per-file mode,
JSON-array vs JSONL, and the Parquet round trip.

Usage:
    python benchmarks/real_json_perf.py --raw ./_bench/real_json/raw --work ./_bench/real_json/work
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DEFAULT_RAW = Path("_bench/real_json/raw")
DEFAULT_WORK = Path("_bench/real_json/work")

NYC_QUERIES = [
    ("count", "SELECT count(*) FROM {source}"),
    ("group-by", "SELECT complaint_type, count(*) AS n FROM {source} GROUP BY 1 ORDER BY 2 DESC"),
    ("filter-date", "SELECT count(*) FROM {source} WHERE created_date >= '2026-12-01'"),
    ("nested-location", "SELECT location.type AS t, count(*) AS n FROM {source} GROUP BY 1 ORDER BY 2 DESC"),
    ("distinct", "SELECT count(DISTINCT complaint_type) FROM {source}"),
    ("project-100", "SELECT * FROM {source} LIMIT 100"),
]

MIXED_QUERIES = [
    ("count", "SELECT count(*) FROM {source}"),
    ("github-owner", "SELECT count(*) FROM {source} WHERE owner.login IS NOT NULL"),
    ("product-category", "SELECT count(*) FROM {source} WHERE category IS NOT NULL"),
    ("book-key", "SELECT count(*) FROM {source} WHERE key IS NOT NULL"),
    ("nyc-complaint", "SELECT count(*) FROM {source} WHERE complaint_type IS NOT NULL"),
]

CASES = ["nyc-1", "nyc-10", "nyc-100", "nyc-1000", "nyc-array-100",
         "mixed-10", "mixed-100", "mixed-1000", "parquet-nyc-100"]


def _rss_mb() -> float | None:
    """Peak resident memory of this process (Windows / Unix)."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class _Counters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = _Counters()
        counters.cb = ctypes.sizeof(counters)
        get_info = ctypes.windll.psapi.GetProcessMemoryInfo  # type: ignore[attr-defined]
        get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Counters), wintypes.DWORD]
        get_info.restype = wintypes.BOOL
        current = ctypes.windll.kernel32.GetCurrentProcess  # type: ignore[attr-defined]
        current.restype = wintypes.HANDLE
        if get_info(current(), ctypes.byref(counters), counters.cb):
            return counters.PeakWorkingSetSize / (1024.0 * 1024.0)
        return None
    try:
        import resource
    except ImportError:  # pragma: no cover
        return None
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return value / (1024.0 * 1024.0) if sys.platform == "darwin" else value / 1024.0


def load_records(raw: Path) -> dict[str, list[dict]]:
    nyc = json.loads((raw / "nyc_311.json").read_text(encoding="utf-8"))
    github = json.loads((raw / "github_repos.json").read_text(encoding="utf-8"))["items"]
    products = json.loads((raw / "dummyjson_products.json").read_text(encoding="utf-8"))["products"]
    books = json.loads((raw / "openlibrary.json").read_text(encoding="utf-8"))["docs"]
    mixed: list[dict] = []
    # Interleave the four real shapes so every file is heterogeneous.
    from itertools import zip_longest
    for group in zip_longest(github, products, books, nyc[:2000]):
        mixed.extend(item for item in group if item is not None)
    return {"nyc": nyc, "mixed": mixed}


def write_jsonl_corpus(root: Path, records: list[dict], files: int) -> int:
    root.mkdir(parents=True, exist_ok=True)
    if any(root.glob("part-*.jsonl")):
        return len(list(root.glob("part-*.jsonl")))
    per = max(1, math.ceil(len(records) / files))
    written = 0
    for index in range(files):
        chunk = records[index * per:(index + 1) * per]
        if not chunk:
            break
        with (root / f"part-{index:05d}.jsonl").open("w", encoding="utf-8") as fh:
            for record in chunk:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        written += 1
    return written


def write_json_array_corpus(root: Path, records: list[dict], files: int) -> int:
    root.mkdir(parents=True, exist_ok=True)
    existing = sorted(root.glob("part-*.json"))
    if existing:
        return len(existing)
    per = max(1, math.ceil(len(records) / files))
    written = 0
    for index in range(files):
        chunk = records[index * per:(index + 1) * per]
        if not chunk:
            break
        (root / f"part-{index:05d}.json").write_text(
            json.dumps(chunk, ensure_ascii=False), encoding="utf-8")
        written += 1
    return written


def corpus_size(root: Path) -> float:
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file()) / 1e6


def timed(engine, source: str, sql: str, repeats: int = 3) -> tuple[int, float]:
    best = float("inf")
    rows = 0
    for _ in range(repeats):
        started = time.perf_counter()
        result = engine.query_json(source, sql, max_rows=1000)
        best = min(best, time.perf_counter() - started)
        rows = len(result.rows)
    return rows, best


def report(case: str, files: int, size_mb: float, name: str, rows: int, seconds: float) -> None:
    print(f"RESULT|{case}|{files}|{size_mb:.1f}|{name}|{rows}|{seconds:.3f}", flush=True)


def run_case(case: str, raw: Path, work: Path) -> None:
    from rakedb.engine import DuckDBEngine, JsonMode
    from rakedb.engine.engine import JsonRelationOptions

    sources = load_records(raw)
    replicas = {"nyc-1": ("nyc", 1), "nyc-10": ("nyc", 10), "nyc-100": ("nyc", 100),
                "nyc-1000": ("nyc", 1000), "mixed-10": ("mixed", 10),
                "mixed-100": ("mixed", 100), "mixed-1000": ("mixed", 1000)}
    with DuckDBEngine() as engine:
        if case in replicas:
            kind, files = replicas[case]
            root = work / case
            written = write_jsonl_corpus(root, sources[kind], files)
            size = corpus_size(root)
            queries = NYC_QUERIES if kind == "nyc" else MIXED_QUERIES
            started = time.perf_counter()
            schema = engine.describe_json(str(root), options=JsonRelationOptions(mode=JsonMode.PERMISSIVE),
                                          sample_limit=10)
            print(f"DESCRIBE|{case}|{written}|{size:.1f}|{schema.source}|{len(schema.columns)}|"
                  f"{time.perf_counter() - started:.3f}", flush=True)
            for name, sql in queries:
                rows, seconds = timed(engine, str(root), sql)
                report(case, written, size, name, rows, seconds)
            started = time.perf_counter()
            per_file = engine.query_per_file(str(root), "SELECT count(*) AS n FROM src", max_rows=100_000)
            print(f"PERFILE|{case}|{per_file.files_ok}|{time.perf_counter() - started:.3f}", flush=True)
        elif case == "nyc-array-100":
            root = work / case
            written = write_json_array_corpus(root, sources["nyc"], 100)
            size = corpus_size(root)
            for name, sql in NYC_QUERIES[:3]:
                rows, seconds = timed(engine, str(root), sql)
                report(case, written, size, name, rows, seconds)
        elif case == "parquet-nyc-100":
            source = work / "nyc-100"
            write_jsonl_corpus(source, sources["nyc"], 100)
            target = work / case
            if not any(target.rglob("*.parquet")):
                from rakedb.converter import convert_paths
                convert_paths(sorted(source.glob("part-*.jsonl")), target, max_concurrent_files=1)
            files = len(list(target.rglob("*.parquet")))
            size = corpus_size(target)
            for name, sql in NYC_QUERIES[:3]:
                rows, seconds = timed(engine, str(target), sql)
                report(case, files, size, name, rows, seconds)
        else:
            raise SystemExit(f"unknown case {case}")
    rss = _rss_mb()
    print(f"RSS|{case}|{rss:.0f}" if rss is not None else f"RSS|{case}|unavailable", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=DEFAULT_RAW)
    parser.add_argument("--work", type=Path, default=DEFAULT_WORK)
    parser.add_argument("--case", default="")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    if args.case:
        run_case(args.case, args.raw, args.work)
        return

    args.work.mkdir(parents=True, exist_ok=True)
    lines: list[str] = ["| case | files | size MB | query | rows | seconds |", "|---|---|---|---|---|---|"]
    extras: list[str] = []
    for case in CASES:
        print(f"== {case} ==", flush=True)
        proc = subprocess.run([sys.executable, __file__, "--raw", str(args.raw), "--work", str(args.work),
                               "--case", case], check=False, capture_output=True, text=True)
        if proc.returncode != 0:
            lines.append(f"| {case} | - | - | FAILED | - | - |")
            extras.append(f"FAILED {case}: {proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else ''}")
            continue
        for line in proc.stdout.splitlines():
            if line.startswith("RESULT|"):
                _, name, files, size, query, rows, seconds = line.split("|")
                lines.append(f"| {name} | {files} | {size} | {query} | {rows} | {seconds} |")
            elif line.startswith(("DESCRIBE|", "PERFILE|", "RSS|")):
                extras.append(line)
    report_text = "\n".join(lines) + "\n\n" + "\n".join(extras) + "\n"
    if args.output:
        args.output.write_text(report_text, encoding="utf-8")
    print(report_text)


if __name__ == "__main__":
    main()
