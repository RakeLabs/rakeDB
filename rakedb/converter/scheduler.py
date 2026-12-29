"""Optional daily conversion scheduler.

Runs :func:`convert_path` over newly-appeared dumps on a schedule (daily/hourly).
Kept dependency-free (stdlib threading). Can also be driven externally by systemd
timers / cron; see docs/CONVERTER.md.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from ..config import ConverterConfig, JsonConfig
from .converter import ConversionResult, convert_path

_JSON_EXTS = (".json", ".jsonl", ".ndjson", ".json.gz", ".jsonl.gz", ".ndjson.gz")


@dataclass
class SchedulerConfig:
    interval_seconds: float = 86400.0  # daily
    output_directory: str = ""
    input_directories: list[str] = None  # type: ignore[assignment]
    patterns: list[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        self.input_directories = self.input_directories or []
        self.patterns = self.patterns or ["*.jsonl", "*.json", "*.ndjson"]


class ConversionScheduler:
    """Background scheduler converting new dumps to partitioned Parquet."""

    def __init__(self, *, converter_config: ConverterConfig | None = None, json_config: JsonConfig | None = None,
                 input_directories: Sequence[str], output_directory: str, interval_seconds: float = 86400.0,
                 on_result: Callable[[ConversionResult], None] | None = None):
        self.converter_config = converter_config or ConverterConfig()
        self.json_config = json_config or JsonConfig()
        self.input_directories = list(input_directories)
        self.output_directory = output_directory
        self.interval_seconds = interval_seconds
        self.on_result = on_result
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._seen: dict[str, tuple[int, float]] = {}

    def _new_entries(self):
        """Yield ``(path, signature)`` for files not yet successfully converted."""
        for d in self.input_directories:
            root = Path(d).expanduser()
            if not root.exists():
                continue
            for p in root.rglob("*"):
                if not p.is_file() or not p.name.lower().endswith(_JSON_EXTS):
                    continue
                st = p.stat()
                sig = (st.st_size, st.st_mtime)
                if self._seen.get(str(p)) == sig:
                    continue
                yield p, sig

    def discover_new(self) -> list[Path]:
        return sorted(p for p, _sig in self._new_entries())

    def run_once(self) -> list[ConversionResult]:
        results: list[ConversionResult] = []
        for src, sig in self._new_entries():
            try:
                res = convert_path(src, self.output_directory, converter_config=self.converter_config,
                                   json_config=self.json_config)
                # Mark as seen only after success, so failures are retried on the next pass.
                self._seen[str(src)] = sig
                results.append(res)
                if self.on_result:
                    self.on_result(res)
            except Exception:  # noqa: BLE001, S112 - one bad file must not stop the loop
                continue
        return results

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.run_once()
            self._stop.wait(self.interval_seconds)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="rakedb-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()
