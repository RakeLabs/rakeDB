"""Large-scale regression: deeply nested data, multi-file dumps, conversion, export, web.

Generates synthetic nested dumps (DuckDB COPY, fast), splits them into a
400-file day-partitioned directory, then exercises the engine / converter /
web layers, measuring wall time and peak process memory.

Usage:
    python benchmarks/regression_large.py --records 500000 --workdir ./_regression
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import duckdb
import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


# --------------------------------------------------------------------------
# reporting
# --------------------------------------------------------------------------

@dataclass
class Check:
    name: str
    status: str
    detail: str
    seconds: float
    peak_mb: float


class Runner:
    def __init__(self) -> None:
        self.checks: list[Check] = []
        self.proc = psutil.Process(os.getpid())

    def peak_mb(self) -> float:
        info = self.proc.memory_info()
        return getattr(info, "peak_wset", info.rss) / 1024**2

    def run(self, name: str, fn) -> Check:
        started = time.perf_counter()
        try:
            detail = fn()
            status = "PASS"
        except Exception as exc:  # noqa: BLE001
            detail = f"{type(exc).__name__}: {exc}"
            status = "FAIL"
        elapsed = time.perf_counter() - started
        chk = Check(name, status, str(detail)[:400], elapsed, self.peak_mb())
        self.checks.append(chk)
        print(f"[{status}] {name:52s} {elapsed:7.2f}s  peak {chk.peak_mb:7.0f} MB  {chk.detail}")
        return chk

    def expect_fail(self, name: str, fn) -> Check:
        started = time.perf_counter()
        try:
            fn()
            status, detail = "FAIL", "expected an error but succeeded"
        except Exception as exc:  # noqa: BLE001
            status, detail = "PASS", f"expected {type(exc).__name__}: {str(exc)[:180]}"
        chk = Check(name, status, detail, time.perf_counter() - started, self.peak_mb())
        self.checks.append(chk)
        print(f"[{status}] {name:52s} {chk.seconds:7.2f}s  peak {chk.peak_mb:7.0f} MB  {chk.detail}")
        return chk

    def report(self, path: Path) -> None:
        passed = sum(1 for c in self.checks if c.status == "PASS")
        failed = sum(1 for c in self.checks if c.status == "FAIL")
        total = sum(c.seconds for c in self.checks)
        lines = [
            "# rakeDB large-scale regression report", "",
            f"- Checks: **{len(self.checks)}** | PASS **{passed}** | FAIL **{failed}**",
            f"- Total measured: **{total:.2f}s** | peak process memory **{self.peak_mb():.0f} MB**", "",
            "| check | status | seconds | peak MB | detail |", "|---|---|---:|---:|---|",
        ]
        for c in self.checks:
            detail = c.detail.replace("|", "\\|")
            lines.append(f"| {c.name} | {c.status} | {c.seconds:.2f} | {c.peak_mb:.0f} | {detail} |")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"\n{passed} passed, {failed} failed | peak {self.peak_mb():.0f} MB | report: {path}")


# --------------------------------------------------------------------------
# data generation
# --------------------------------------------------------------------------

_SUBSCRIBER_SQL = """
SELECT
  '2517' || lpad(i::VARCHAR, 8, '0') AS e164,
  '63601' || lpad(i::VARCHAR, 10, '0') AS imsi,
  [ {{
    'subscriptionId': 'sub-' || i,
    'bdlRef': 'DATA_' || (i % 20) || 'GB',
    'state': CASE WHEN i % 3 = 0 THEN 'ACTIVE' WHEN i % 3 = 1 THEN 'SUSPENDED' ELSE 'TERMINATED' END,
    'states': [CASE WHEN i % 3 = 0 THEN 'ACTIVE' ELSE 'INACTIVE' END],
    'csiList': [ {{'csiRef':'csi-'||i, 'csiType':'DATA', 'state':'ACTIVE'}} ],
    'bcktInsts': [ {{'bcktRef':'b-'||i, 'name':'DATA_BUCKET', 'bcktType':'DATA',
                    'balances': [ {{'unit':'BYTES','type':'DATA','initialValue':10737418240,
                                    'currentValue': (i*7919) % 10737418240}} ]}} ],
    'balances': [ {{'unit':'MINUTES','type':'VOICE','initialValue':500,'currentValue': (i % 500)}} ],
    'lifecycle': {{'state':'ACTIVE','startTime': 1764547200000, 'expiryTime': 1796083200000,
                   'renewalCount': i % 10,
                   'timers': [ {{'timerRef':'t1','timerType':'EXPIRY','fireTime':1796083200000,'state':'RUNNING'}} ]}}
  }} ] AS subscriptions
FROM range({n}) r(i)
"""


def generate_jsonl(path: Path, n: int) -> None:
    con = duckdb.connect()
    try:
        con.execute("SET TimeZone='UTC'")
        sql = _SUBSCRIBER_SQL.format(n=n)
        target = str(path).replace("'", "''")
        con.execute(f"COPY ({sql}) TO '{target}' (FORMAT JSON, ARRAY false)")
    finally:
        con.close()


def split_into_day_files(src: Path, out_dir: Path, *, n_files: int, days: tuple[str, ...]) -> dict[str, int]:
    """Split a JSONL file round-robin into n_files under day folders. Returns per-day line counts."""
    out_dir.mkdir(parents=True, exist_ok=True)
    counts = {d: 0 for d in days}
    total_lines = sum(1 for _ in src.open("rb"))
    per_file = math.ceil(total_lines / n_files) if total_lines else 0
    with src.open("r", encoding="utf-8") as fh:
        for idx in range(n_files):
            day = days[idx % len(days)]
            dest_dir = out_dir / day
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / f"part-{idx:04d}.jsonl"
            written = 0
            with dest.open("w", encoding="utf-8") as out:
                for _ in range(per_file):
                    line = fh.readline()
                    if not line:
                        break
                    out.write(line)
                    written += 1
            counts[day] += written
    return counts


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--records", type=int, default=500_000)
    ap.add_argument("--workdir", default=str(Path(os.environ.get("TEMP", "/tmp")) / "rakedb_regression"))
    ap.add_argument("--files", type=int, default=400)
    ap.add_argument("--reuse", action="store_true", help="Reuse already generated data")
    args = ap.parse_args()

    work = Path(args.workdir)
    data = work / "data"
    dumps = data / "dumps"
    parquet = data / "parquet"
    exports = data / "exports"
    home = work / "home"
    for d in (data, exports, home):
        d.mkdir(parents=True, exist_ok=True)
    os.environ["RAKEDB_HOME"] = str(home)

    # imports after RAKEDB_HOME is set
    from rakedb.config import ConverterConfig, load_config
    from rakedb.converter import convert_path
    from rakedb.engine import DuckDBEngine
    from rakedb.engine.engine import JsonRelationOptions
    from rakedb.engine.jsonio import JsonMode

    runner = Runner()
    n = args.records
    large = data / "large.jsonl"
    days = ("2026-12-05", "2026-12-06")

    if not args.reuse or not large.exists():
        runner.run("generate nested JSONL", lambda: _gen(large, n, generate_jsonl))
    else:
        print(f"reusing {large}")

    if not args.reuse or not dumps.exists():
        counts = split_into_day_files(large, dumps, n_files=args.files, days=days)
        (data / "counts.json").write_text(json.dumps(counts), encoding="utf-8")
        print(f"split into {args.files} files: {counts}")
    else:
        counts = json.loads((data / "counts.json").read_text(encoding="utf-8"))

    cfg = load_config()
    cfg.home = str(home)
    cfg.engine.memory_limit = "2GB"
    cfg.engine.temp_directory = str(work / "tmp")
    cfg.converter.output_directory = str(parquet)

    def engine() -> DuckDBEngine:
        return DuckDBEngine(cfg.engine, cfg.json, temp_directory=str(cfg.temp_dir))

    # ---------------- schema / basic querying -----------------------------
    with engine() as eng:
        runner.run("explore schema (large JSONL)", lambda: _schema(eng, large, n))
        runner.run("count(*) large JSONL", lambda: _count(eng, large, n))
        runner.run("UNNEST subscriptions == N", lambda: _unnest_count(eng, large, n))
        runner.run("active subscriptions filter", lambda: _active(eng, large, n))
        runner.run("bucket balances aggregate", lambda: _balances(eng, large, n))
        runner.run("streaming batches bounded", lambda: _stream(eng, large, n, 10_000))
        runner.run("multi-file directory == N", lambda: _count(eng, dumps, n))
        runner.run("day glob 2026-12-05", lambda: _count(eng, dumps / days[0] / "*.jsonl", counts[days[0]]))
        runner.run("day glob 2026-12-06", lambda: _count(eng, dumps / days[1] / "*.jsonl", counts[days[1]]))
        runner.run("recursive glob **/*.jsonl", lambda: _count(eng, dumps / "**" / "*.jsonl", n))
        runner.run("predicate pushdown filter", lambda: _predicate(eng, large))
        runner.run("server-side pagination", lambda: _paginate(eng, large))

    # ---------------- malformed handling ---------------------------------
    bad = data / "bad_mixed.jsonl"
    if not bad.exists():
        bad.write_text('{"e164":"1"}\nnot json\n{"e164":"2"}\ntrailing,,\n{"e164":"3"}\n', encoding="utf-8")
    with engine() as eng:
        runner.run("permissive malformed skips", lambda: _count(eng, bad, 3))
        runner.expect_fail("strict malformed raises", lambda: eng.query_json(
            str(bad), "SELECT count(*) FROM {source}", options=JsonRelationOptions(mode=JsonMode.STRICT)))

    # ---------------- conversion -----------------------------------------
    def _convert() -> str:
        res = convert_path(large, parquet, converter_config=ConverterConfig(
            partition_by_date=True, date_source="filename", compression="zstd", max_concurrent_files=4))
        return f"{res.rows_out} rows -> {res.output_path}"

    runner.run("convert JSONL -> partitioned Parquet", _convert)
    with engine() as eng:
        runner.run("query Parquet == N", lambda: _pq_count(eng, parquet, n))
        runner.run("Parquet aggregate parity", lambda: _parity(eng, large, parquet))

    # ---------------- exports --------------------------------------------
    with engine() as eng:
        eng.create_view("src", str(large))
        runner.run("export CSV", lambda: eng.export("SELECT e164, imsi FROM src", exports / "out.csv", fmt="csv"))
        runner.run("export JSON", lambda: eng.export("SELECT e164, imsi FROM src", exports / "out.json", fmt="json"))
        runner.run("export Parquet", lambda: eng.export("SELECT * FROM src", exports / "out.parquet", fmt="parquet"))
        runner.run("export Excel (5k)", lambda: eng.export("SELECT e164, imsi FROM src LIMIT 5000", exports / "out.xlsx", fmt="excel"))
        runner.run("export re-read CSV", lambda: _reread_csv(exports / "out.csv", n))
        runner.run("export re-read Parquet", lambda: _reread_parquet(exports / "out.parquet", n))

    # ---------------- web -------------------------------------------------
    runner.run("web: schema.json", lambda: _web_schema(cfg, large))
    runner.run("web: scan", lambda: _web_scan(cfg, dumps))
    runner.run("web: paginated query", lambda: _web_query(cfg, large))
    runner.run("web: export CSV", lambda: _web_export(cfg, large))

    # ---------------- CLI -------------------------------------------------
    runner.run("CLI: scan", lambda: _cli(["scan", str(dumps)]))
    runner.run("CLI: query multi-file", lambda: _cli(["query", "SELECT count(*) FROM src", "-s", str(dumps), "-f", "json"]))
    runner.run("CLI: convert", lambda: _cli(["convert", str(large), "-o", str(data / "parquet_cli")]))

    runner.report(work / "report.md")


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _gen(path: Path, n: int, fn) -> str:
    if path.exists() and path.stat().st_size > 0:
        return f"exists ({path.stat().st_size/1e6:.0f} MB)"
    fn(path, n)
    return f"{n} records, {path.stat().st_size/1e6:.0f} MB"


def _schema(eng, path, n) -> str:
    sch = eng.describe_json(str(path), sample_limit=20)
    assert sch.row_count_estimate == n, f"row estimate {sch.row_count_estimate} != {n}"
    names = {c.name for c in sch.columns}
    assert {"e164", "imsi", "subscriptions"} <= names, names
    paths = set(sch.flat_field_paths())
    assert "subscriptions[].bcktInsts[].balances[].unit" in paths, "nested path missing"
    return f"{len(sch.columns)} columns, {len(paths)} nested paths"


def _count(eng, path, expected) -> str:
    got = eng.query_json(str(path), "SELECT count(*) FROM {source}").rows[0][0]
    assert got == expected, f"{got} != {expected}"
    return f"{got} rows"


def _unnest_count(eng, path, n) -> str:
    got = eng.query_json(str(path), "SELECT count(*) FROM {source}, UNNEST(subscriptions) s(subscription)").rows[0][0]
    assert got == n, f"{got} != {n}"
    return f"{got} subscriptions"


def _active(eng, path, n) -> str:
    got = eng.query_json(str(path), "SELECT count(*) FROM {source}, UNNEST(subscriptions) s(subscription) WHERE s.subscription.state = 'ACTIVE'").rows[0][0]
    expected = sum(1 for i in range(n) if i % 3 == 0)
    assert got == expected, f"{got} != {expected}"
    return f"{got} active"


def _balances(eng, path, n) -> str:
    got = eng.query_json(str(path), """
        SELECT count(*), sum(bal.balance.currentValue)
        FROM {source}, UNNEST(subscriptions) s(subscription),
             UNNEST(s.subscription.bcktInsts) b(bckt), UNNEST(b.bckt.balances) bal(balance)
    """).rows[0]
    assert got[0] == n, got
    return f"{got[0]} balances, sum={got[1]}"


def _stream(eng, path, n, batch) -> str:
    seen = 0
    max_batch = 0
    sql = f"SELECT e164 FROM read_json_auto('{str(path).replace(chr(39), chr(39)*2)}', format='newline_delimited')"
    for b in eng.stream(sql, batch_size=batch):
        seen += len(b.rows)
        max_batch = max(max_batch, len(b.rows))
    assert seen == n and max_batch <= batch, (seen, max_batch)
    return f"{seen} streamed, max batch {max_batch}"


def _predicate(eng, path) -> str:
    got = eng.query_json(str(path), "SELECT count(*) FROM {source} WHERE imsi LIKE '63601%'").rows[0][0]
    assert got > 0
    return f"{got} matched"


def _paginate(eng, path) -> str:
    from rakedb.engine.pagination import PageRequest, wrap_query_for_page
    eng.create_view("src", str(path))
    sql, params = wrap_query_for_page("SELECT e164 FROM src ORDER BY e164", PageRequest(page=3, page_size=10))
    rows = eng.query(sql, params=params, max_rows=10).rows
    assert len(rows) == 10 and rows[0][0] == "251700000020", rows[:1]
    return f"page 3 first row {rows[0][0]}"


def _pq_count(eng, parquet, n) -> str:
    got = eng.query(f"SELECT count(*) FROM read_parquet('{parquet}/**/*.parquet', hive_partitioning=true)").rows[0][0]
    assert got == n, f"{got} != {n}"
    return f"{got} rows"


def _parity(eng, large, parquet) -> str:
    eng.create_view("src", str(large))
    j = eng.query("SELECT count(*), sum(len(subscriptions)) FROM src").rows[0]
    p = eng.query(f"SELECT count(*), sum(len(subscriptions)) FROM read_parquet('{parquet}/**/*.parquet', hive_partitioning=true)").rows[0]
    assert j == p, (j, p)
    return f"JSON {j} == Parquet {p}"


def _reread_csv(path: Path, n) -> str:
    con = duckdb.connect()
    try:
        got = con.execute(f"SELECT count(*) FROM read_csv_auto('{str(path).replace(chr(39), chr(39)*2)}')").fetchone()[0]
    finally:
        con.close()
    assert got == n, f"{got} != {n}"
    return f"{got} rows"


def _reread_parquet(path: Path, n) -> str:
    con = duckdb.connect()
    try:
        got = con.execute(f"SELECT count(*) FROM read_parquet('{str(path).replace(chr(39), chr(39)*2)}')").fetchone()[0]
    finally:
        con.close()
    assert got == n, f"{got} != {n}"
    return f"{got} rows"


def _web_client(cfg):
    from fastapi.testclient import TestClient

    from rakedb.web.app import create_app
    cfg.web.auth_enabled = False
    cfg.web.allow_localhost_no_auth = True
    return TestClient(create_app(cfg), client=("127.0.0.1", 50000))


def _web_schema(cfg, large) -> str:
    c = _web_client(cfg)
    r = c.get("/schema.json", params={"source": str(large)})
    assert r.status_code == 200, r.status_code
    return f"{len(r.json()['columns'])} columns"


def _web_scan(cfg, dumps) -> str:
    c = _web_client(cfg)
    r = c.get("/scan", params={"source": str(dumps)})
    j = r.json()
    assert r.status_code == 200 and j["file_count"] >= 400, j.get("file_count")
    return f"{j['file_count']} files detected"


def _web_query(cfg, large) -> str:
    c = _web_client(cfg)
    r = c.post("/query", data={"sql": "SELECT e164 FROM src ORDER BY e164", "source": str(large), "page": "2", "page_size": "50"})
    assert r.status_code == 200 and "251700000050" in r.text, r.status_code
    return "page 2 rendered"


def _web_export(cfg, large) -> str:
    c = _web_client(cfg)
    r = c.post("/export", data={"sql": "SELECT e164 FROM src LIMIT 1000", "fmt": "csv", "source": str(large)})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    return f"{len(r.content)} bytes"


def _cli(argv: list[str]) -> str:
    exe = ROOT / ".venv" / "Scripts" / "rakedb.exe"
    cmd = [str(exe)] if exe.exists() else [sys.executable, "-m", "rakedb"]
    started = time.perf_counter()
    proc = subprocess.run(cmd + argv, check=False, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=900)
    assert proc.returncode == 0, (proc.stdout[-500:], proc.stderr[-500:])
    return f"exit 0 in {time.perf_counter()-started:.1f}s"


if __name__ == "__main__":
    main()

