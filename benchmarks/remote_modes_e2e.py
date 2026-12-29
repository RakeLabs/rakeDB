"""End-to-end benchmark for remote execution modes (real SFTP).

Run against the configured connection, for example::

    python benchmarks/remote_modes_e2e.py --uri "sftp://user@host/path?pattern=*"

It measures the four modes the web UI exposes:

* ``stage``    - bounded raw window -> compact Parquet -> one query
* ``direct``   - full pull to local cache -> one query
* ``stream``   - bounded windows -> one query per window (full coverage)
* ``per-file`` - one query per file (subset by default; inherently slower)

Row counts are compared across modes so a performance win cannot hide a
correctness regression. Nothing is deleted outside the temporary workspace.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from rakedb.config import load_config
from rakedb.engine import DuckDBEngine
from rakedb.engine.engine import JsonRelationOptions
from rakedb.engine.jsonio import JsonMode
from rakedb.sources.cache import CacheManager
from rakedb.sources.remote import (
    RemoteFileStream,
    list_remote_files,
    resolve_remote_source,
)
from rakedb.sources.staging import stage_remote_source


def _engine(cfg, temp: Path) -> DuckDBEngine:
    return DuckDBEngine(
        cfg.engine, cfg.json, temp_directory=str(temp / "duckdb"), read_only=True
    )


def _view(eng: DuckDBEngine, source) -> None:
    eng.create_view(
        "src", source, options=JsonRelationOptions(mode=JsonMode.PERMISSIVE)
    )


def _count(eng: DuckDBEngine) -> tuple[int, float]:
    t0 = time.perf_counter()
    rows = eng.query("SELECT count(*) FROM src").rows
    return int(rows[0][0]), time.perf_counter() - t0


def bench_stage(uri: str, cfg, temp: Path, result: dict) -> None:
    cache = CacheManager(temp / "cache_stage", cfg.cache)
    staging = temp / "staging"
    print("stage: downloading + converting ...", flush=True)
    t0 = time.perf_counter()
    staged = stage_remote_source(
        uri,
        cache=cache,
        staging_dir=str(staging),
        sftp_config=cfg.sftp,
        credentials=None,
        engine_config=cfg.engine,
    )
    prep = time.perf_counter() - t0
    parquet_files = staged.local_paths
    with _engine(cfg, temp) as eng:
        _view(eng, str(staged.local_directory))
        count, query = _count(eng)
    result["stage"] = {
        "prep_s": prep,
        "query_s": query,
        "rows": count,
        "files": len(staged.files),
        "parquet_files": len(parquet_files),
        "parquet_bytes": sum(p.stat().st_size for p in parquet_files),
        "raw_bytes": staged.raw_bytes,
    }
    print(f"stage: {prep:.2f}s prep, {query:.3f}s count, rows={count}", flush=True)


def bench_direct(uri: str, cfg, temp: Path, result: dict) -> None:
    cache = CacheManager(temp / "cache_direct", cfg.cache)
    print("direct: downloading full selection ...", flush=True)
    t0 = time.perf_counter()
    selection = resolve_remote_source(
        uri, cache=cache, sftp_config=cfg.sftp, credentials=None
    )
    pull = time.perf_counter() - t0
    with _engine(cfg, temp) as eng:
        t0 = time.perf_counter()
        _view(eng, [str(p) for p in selection.local_paths])
        bind = time.perf_counter() - t0
        count, query = _count(eng)
    result["direct"] = {
        "pull_s": pull,
        "bind_s": bind,
        "query_s": query,
        "rows": count,
        "files": len(selection.local_paths),
        "bytes": sum(p.stat().st_size for p in selection.local_paths),
    }
    print(
        f"direct: {pull:.2f}s pull, {bind:.2f}s bind, {query:.3f}s count, rows={count}",
        flush=True,
    )


def bench_stream(uri: str, cfg, temp: Path, result: dict) -> None:
    cache = CacheManager(temp / "cache_stream", cfg.cache)
    stream = RemoteFileStream(uri, cache=cache, sftp_config=cfg.sftp, credentials=None)
    stream.open()
    total = 0
    windows = 0
    done = 0
    t0 = time.perf_counter()
    with _engine(cfg, temp) as eng:
        try:
            for batch in stream.batches():
                total += int(
                    eng.query_files(batch, "SELECT count(*) FROM src").rows[0][0]
                )
                windows += 1
                done += len(batch)
                stream.release(batch, delete_all=True)
                print(
                    f"  stream window {windows}: {done}/{stream.total} files, "
                    f"rows={total}",
                    flush=True,
                )
        finally:
            stream.close()
    elapsed = time.perf_counter() - t0
    result["stream"] = {
        "prep_and_query_s": elapsed,
        "rows": total,
        "files": done,
        "windows": windows,
    }
    print(f"stream: {elapsed:.2f}s, {windows} windows, rows={total}", flush=True)


def bench_per_file(
    uri: str, cfg, temp: Path, result: dict, limit_files: int
) -> None:
    cache = CacheManager(temp / "cache_per_file", cfg.cache)
    _, infos = list_remote_files(uri, sftp_config=cfg.sftp)
    chosen = infos[:limit_files]
    stream = RemoteFileStream(
        uri, cache=cache, sftp_config=cfg.sftp, credentials=None, files=chosen, keep=True
    )
    stream.open()
    paths: list[str] = []
    t0 = time.perf_counter()
    try:
        for batch in stream.batches():
            paths.extend(str(p) for p in batch)
    finally:
        stream.close()
    download = time.perf_counter() - t0
    with _engine(cfg, temp) as eng:
        t0 = time.perf_counter()
        total = 0
        step = max(1, len(paths) // 10)
        for i, path in enumerate(paths, start=1):
            total += int(
                eng.query_per_file(
                    None, "SELECT count(*) FROM src", include_file=False, files=[path],
                    total_files=1,
                ).rows[0][0]
            )
            if i % step == 0:
                print(f"  per-file {i}/{len(paths)} rows={total}", flush=True)
        query = time.perf_counter() - t0
    result["per_file"] = {
        "files": len(paths),
        "download_s": download,
        "query_s": query,
        "rows": total,
        "seconds_per_file": query / max(1, len(paths)),
    }
    print(
        f"per-file: {len(paths)} files, {download:.2f}s download, "
        f"{query:.2f}s query ({query / max(1, len(paths)):.3f}s/file), rows={total}",
        flush=True,
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--uri", required=True)
    ap.add_argument("--per-file-files", type=int, default=50)
    ap.add_argument("--skip", default="", help="Comma-separated modes to skip.")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    skip = {m.strip() for m in args.skip.split(",") if m.strip()}
    cfg = load_config()
    temp = Path(tempfile.mkdtemp(prefix="rakedb_modes_"))
    result: dict = {"uri": args.uri, "workspace": str(temp)}

    t0 = time.perf_counter()
    _, infos = list_remote_files(args.uri, sftp_config=cfg.sftp)
    listing = time.perf_counter() - t0
    result["listing"] = {
        "seconds": listing,
        "files": len(infos),
        "bytes": sum(i.size for i in infos),
    }
    print(
        f"listing: {len(infos)} files, {sum(i.size for i in infos):,} bytes, "
        f"{listing:.2f}s",
        flush=True,
    )

    benchmarks = [
        ("stage", lambda: bench_stage(args.uri, cfg, temp, result)),
        ("direct", lambda: bench_direct(args.uri, cfg, temp, result)),
        ("stream", lambda: bench_stream(args.uri, cfg, temp, result)),
        (
            "per-file",
            lambda: bench_per_file(
                args.uri, cfg, temp, result, args.per_file_files
            ),
        ),
    ]
    for name, fn in benchmarks:
        if name in skip:
            continue
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - a failed mode must not hide others
            result[name] = {"error": f"{type(exc).__name__}: {exc}"}
            print(f"{name}: ERROR {type(exc).__name__}: {exc}", flush=True)

    counts = {
        name: data.get("rows")
        for name, data in result.items()
        if isinstance(data, dict) and data.get("rows")
    }
    if counts:
        distinct = set(counts.values())
        result["counts_match"] = len(distinct) == 1
        print(f"row counts: {counts} -> {'MATCH' if len(distinct) == 1 else 'MISMATCH'}")
    else:
        result["counts_match"] = None

    out = ROOT / "benchmarks" / "remote_modes_e2e_results.json"
    out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"wrote {out}")
    if not args.keep:
        shutil.rmtree(temp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
