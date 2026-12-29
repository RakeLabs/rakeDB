"""End-to-end SFTP integration test against a real server (e.g. Docker atmoz/sftp).

Usage:
    docker run -d --name rakedb-sftp-test -p 2222:22 \
        -v /path/to/data:/home/testuser/dumps atmoz/sftp testuser:testpass:1001
    python benchmarks/sftp_e2e.py --host 127.0.0.1 --port 2222 --user testuser --password testpass

Tests: host-key verification (known_hosts), recursive listing, date/pattern filters,
resumable verified pull, cache skip-unchanged, engine query via sftp://, web
/sftp/browse and /sftp/pull, and failed authentication handling.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import tempfile
from pathlib import Path

import paramiko

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from rakedb.config import CacheConfig, SftpConfig, load_config
from rakedb.engine import DuckDBEngine
from rakedb.exceptions import SftpAuthenticationError, SftpError
from rakedb.sources.cache import CacheManager
from rakedb.sources.credentials import SftpCredentials
from rakedb.sources.remote import resolve_remote_source
from rakedb.sources.sftp import SftpSource

PASS, FAIL = "PASS", "FAIL"
results: list[tuple[str, str, str]] = []


def check(name: str, fn) -> None:
    try:
        detail = fn()
        results.append((PASS, name, str(detail)))
        print(f"[{PASS}] {name}: {detail}")
    except Exception as exc:  # noqa: BLE001
        results.append((FAIL, name, f"{type(exc).__name__}: {exc}"))
        print(f"[{FAIL}] {name}: {type(exc).__name__}: {exc}")


def known_hosts_for(host: str, port: int, path: Path) -> None:
    """Fetch the server host key and write a known_hosts entry (strict verification)."""
    transport = paramiko.Transport((host, port))
    transport.start_client(timeout=15)
    key = transport.get_remote_server_key()
    transport.close()
    entry = f"[{host}]:{port} {key.get_name()} {key.get_base64()}\n"
    path.write_text(entry, encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=2222)
    ap.add_argument("--user", default="testuser")
    ap.add_argument("--password", default="testpass")
    ap.add_argument("--remote-root", default="/dumps")
    ap.add_argument("--key", default="", help="Optional SSH private key path for key-auth tests.")
    args = ap.parse_args()

    work = Path(tempfile.mkdtemp(prefix="rakedb_sftp_e2e_"))
    known_hosts = work / "known_hosts"
    known_hosts_for(args.host, args.port, known_hosts)
    creds = SftpCredentials(username=args.user, password=args.password)
    cfg = SftpConfig(known_hosts_path=str(known_hosts), strict_host_key_checking=True,
                     verify_checksum=True, timeout_seconds=20)

    def source() -> SftpSource:
        return SftpSource(host=args.host, port=args.port, credentials=creds,
                          known_hosts_path=str(known_hosts), strict_host_key_checking=True,
                          timeout_seconds=20, verify_checksum=True)

    # 0. real SSH shell access (production-style server)
    def ssh_client(password: str | None = None, key: str | None = None) -> paramiko.SSHClient:
        client = paramiko.SSHClient()
        client.load_host_keys(str(known_hosts))
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        kwargs = {"hostname": args.host, "port": args.port, "username": args.user, "timeout": 15}
        if key:
            kwargs["key_filename"] = key
        else:
            kwargs["password"] = password
        client.connect(**kwargs)
        return client

    def shell_password():
        client = ssh_client(password=args.password)
        try:
            _, stdout, _ = client.exec_command("whoami && echo shell-ok")
            out = stdout.read().decode().strip()
        finally:
            client.close()
        assert "shell-ok" in out, out
        return out.replace("\n", " / ")

    check("SSH shell command (password auth)", shell_password)

    if args.key:
        def shell_key():
            client = ssh_client(key=args.key)
            try:
                _, stdout, _ = client.exec_command("whoami && echo key-shell-ok")
                out = stdout.read().decode().strip()
            finally:
                client.close()
            assert "key-shell-ok" in out, out
            return out.replace("\n", " / ")

        check("SSH shell command (public key auth)", shell_key)

        def key_sftp():
            key_creds = SftpCredentials(username=args.user, private_key_path=args.key)
            with SftpSource(host=args.host, port=args.port, credentials=key_creds,
                            known_hosts_path=str(known_hosts), strict_host_key_checking=True,
                            timeout_seconds=20) as src:
                files = src.list_files(args.remote_root, recursive=True, pattern="*.jsonl")
            assert files
            return f"key auth listed {len(files)} files"

        check("SFTP subsystem (public key auth)", key_sftp)

    # 1. connect + list
    def list_all():
        with source() as src:
            files = src.list_files(args.remote_root, recursive=True)
        names = sorted(f.name for f in files)
        assert "records.jsonl" in names and "20files.json" in names, names
        return f"{len(files)} files: {names}"

    check("SSH connect (password) + host key verification", list_all)

    def list_date():
        with source() as src:
            files = src.list_files(args.remote_root, recursive=True, date="2026-12-05")
        assert files and all("2026-12-05" in f.path for f in files), [f.path for f in files]
        return f"{len(files)} files for 2026-12-05"

    check("recursive listing + date filter", list_date)

    def list_pattern():
        with source() as src:
            files = src.list_files(args.remote_root, recursive=True, pattern="*.jsonl")
        assert files and all(f.name.endswith(".jsonl") for f in files)
        return f"{len(files)} *.jsonl files"

    check("filename pattern filter", list_pattern)

    # 2. pull + cache
    cache = CacheManager(work / "cache", CacheConfig(max_size_bytes=10**9, max_age_days=30))
    uri = f"sftp://{args.user}@{args.host}:{args.port}{args.remote_root}?date=2026-12-05&pattern=*.jsonl"

    def pull():
        sel = resolve_remote_source(uri, cache=cache, sftp_config=cfg, credentials=creds)
        assert sel.local_paths and all(p.exists() for p in sel.local_paths)
        return f"pulled={sel.pulled} skipped={sel.skipped} local={len(sel.local_paths)}"

    check("pull to local cache", pull)

    def pull_again():
        sel = resolve_remote_source(uri, cache=cache, sftp_config=cfg, credentials=creds)
        assert sel.pulled == 0, sel.pulled
        return f"pulled={sel.pulled} skipped={sel.skipped} (unchanged detection)"

    check("avoid re-downloading unchanged files", pull_again)

    def integrity():
        sel = resolve_remote_source(uri, cache=cache, sftp_config=cfg, credentials=creds)
        with source() as src:
            for info in sel.files:
                remote_hash = hashlib.sha256(src.read_bytes(info.path)).hexdigest()
                local = next(p for p in sel.local_paths if p.name == Path(info.path).name)
                local_hash = hashlib.sha256(local.read_bytes()).hexdigest()
                assert remote_hash == local_hash, info.path
        return "remote == local sha256"

    check("download integrity (sha256)", integrity)

    # 3. engine query through the resolver
    def engine_query():
        def resolver(u: str):
            sel = resolve_remote_source(u, cache=cache, sftp_config=cfg, credentials=creds)
            return [str(p) for p in sel.local_paths]

        with DuckDBEngine(remote_resolver=resolver) as eng:
            n = eng.query_json(uri, "SELECT count(*) FROM {source}").rows[0][0]
            subs = eng.query_json(uri, "SELECT count(*) FROM {source}, UNNEST(subscriptions) s(subscription)").rows[0][0]
        assert n == 6, n  # day1 records (3) + day2 records (3)
        return f"records={n} subscriptions={subs}"

    check("engine query via sftp:// URI", engine_query)

    # 4. web endpoints
    def web():
        from fastapi.testclient import TestClient

        from rakedb.web.app import create_app

        web_cfg = load_config()
        web_cfg.home = str(work / "home")
        web_cfg.home_dir.mkdir(parents=True, exist_ok=True)
        web_cfg.audit.directory = str(work / "audit")
        web_cfg.cache.directory = str(work / "webcache")
        web_cfg.sftp.known_hosts_path = str(known_hosts)
        web_cfg.sftp.strict_host_key_checking = True
        web_cfg.web.auth_enabled = False
        web_cfg.web.allow_localhost_no_auth = True
        client = TestClient(create_app(web_cfg), client=("127.0.0.1", 50000))
        form = {"host": args.host, "port": str(args.port), "username": args.user,
                "password": args.password, "remote_path": args.remote_root,
                "date": "2026-12-05", "pattern": "*.jsonl", "recursive": "true"}
        r = client.post("/sftp/browse", data=form)
        assert r.status_code == 200 and "records.jsonl" in r.text, r.text[:200]
        assert args.password not in r.text
        r = client.post("/sftp/pull", data=form)
        assert r.status_code == 200 and "Pulled to local cache" in r.text, r.text[:200]
        return "browse + pull rendered, password not echoed"

    check("web /sftp browse + pull", web)

    # 5. failure modes
    def bad_password():
        bad = SftpCredentials(username=args.user, password="definitely-wrong")
        try:
            with SftpSource(host=args.host, port=args.port, credentials=bad,
                            known_hosts_path=str(known_hosts), strict_host_key_checking=True,
                            max_retries=0) as src:
                src.list_files(args.remote_root)
        except SftpAuthenticationError as exc:
            return f"clean auth error: {str(exc)[:80]}"
        raise AssertionError("expected SftpAuthenticationError")

    check("wrong password -> clean auth error", bad_password)

    def bad_host_key():
        wrong = work / "wrong_known_hosts"
        wrong.write_text(f"[{args.host}]:{args.port} ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n", encoding="utf-8")
        try:
            with SftpSource(host=args.host, port=args.port, credentials=creds,
                            known_hosts_path=str(wrong), strict_host_key_checking=True,
                            max_retries=0) as src:
                src.list_files(args.remote_root)
        except SftpError as exc:
            return f"rejected host key: {str(exc)[:80]}"
        raise AssertionError("expected host key rejection")

    check("wrong host key -> rejected", bad_host_key)

    passed = sum(1 for s, _, _ in results if s == PASS)
    print(f"\n{passed}/{len(results)} checks passed")
    shutil.rmtree(work, ignore_errors=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
