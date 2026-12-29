"""CLI end-to-end via Typer testing."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from rakedb.cli.app import app

runner = CliRunner()
FIXTURES = Path(__file__).parent / "fixtures"
SAMPLE = FIXTURES / "sample_records.jsonl"


def test_version() -> None:
    r = runner.invoke(app, ["version"])
    assert r.exit_code == 0 and "rakedb" in r.stdout.lower()


def test_query_cli() -> None:
    r = runner.invoke(app, ["query", f"SELECT count(*) AS n FROM read_json_auto('{SAMPLE}', format='newline_delimited')", "-f", "json"])
    assert r.exit_code == 0, r.stdout
    assert "3" in r.stdout


def test_query_unnest_cli() -> None:
    sql = f"SELECT json_extract_string(s.subscription, '$.bdlRef') FROM read_json_auto('{SAMPLE}',format='newline_delimited',ignore_errors=true) t, UNNEST(t.subscriptions) s(subscription) LIMIT 5"
    r = runner.invoke(app, ["query", sql, "-f", "csv"])
    assert r.exit_code == 0 and "DATA_10GB" in r.stdout


def test_query_readonly_rejects() -> None:
    r = runner.invoke(app, ["query", "CREATE TABLE t(i int)"])
    assert r.exit_code != 0


def test_explore_cli() -> None:
    r = runner.invoke(app, ["explore", str(SAMPLE), "--no-nested"])
    assert r.exit_code == 0, r.stdout
    assert "e164" in r.stdout and "subscriptions" in r.stdout


def test_convert_cli(tmp_path: Path) -> None:
    out = tmp_path / "pq"
    r = runner.invoke(app, ["convert", str(SAMPLE), "-o", str(out)])
    assert r.exit_code == 0, r.stdout
    assert list(out.rglob("*.parquet"))


def test_export_cli(tmp_path: Path) -> None:
    out = tmp_path / "out.csv"
    r = runner.invoke(app, ["export", f"SELECT e164 FROM read_json_auto('{SAMPLE}',format='newline_delimited')", str(out)])
    assert r.exit_code == 0, r.stdout
    assert out.exists() and "e164" in out.read_text(encoding="utf-8")


def test_macros_cli_removed() -> None:
    r = runner.invoke(app, ["macros"])
    assert r.exit_code != 0


def test_clean_cli_removes_cache(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    cache = home / "cache"
    cache.mkdir(parents=True)
    (cache / "pulled.jsonl").write_bytes(b"x" * 32)
    monkeypatch.setenv("RAKEDB_HOME", str(home))
    r = runner.invoke(app, ["clean", "--cache", "--yes"])
    assert r.exit_code == 0, r.stdout
    assert "Removed" in r.stdout
    assert not list(cache.iterdir())


def test_clean_cli_dry_run_keeps_files(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    cache = home / "cache"
    cache.mkdir(parents=True)
    (cache / "pulled.jsonl").write_bytes(b"x" * 32)
    monkeypatch.setenv("RAKEDB_HOME", str(home))
    r = runner.invoke(app, ["clean", "--cache", "--dry-run"])
    assert r.exit_code == 0, r.stdout
    assert "Dry run" in r.stdout
    assert (cache / "pulled.jsonl").exists()


def test_audit_written(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("RAKEDB_HOME", str(tmp_path / "home"))
    r = runner.invoke(app, ["query", "SELECT 1", "-f", "json"])
    assert r.exit_code == 0
    audit_dir = tmp_path / "home" / "audit"
    assert (audit_dir / "audit.jsonl").exists()
