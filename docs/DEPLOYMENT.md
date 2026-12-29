# Deployment on another machine (Windows)

## What to move

Copy the **project source**, not the virtual environment:

```
rakedb-project/
  rakedb/            <- required (package, templates, static)
  pyproject.toml       <- required
  README.md  LICENSE   <- recommended
  config.example.yaml  <- optional template
  docs/  tests/  benchmarks/   <- optional (tests only)
```

**Do not copy** (they are machine-specific or generated):

- `.venv/` - recreate it on the new PC
- `__pycache__/`, `*.egg-info/`, `.pytest_cache/`, `.ruff_cache/`, `.mypy_cache/`
- `_pqtest/`, `_regression/`, `_scale/`, temp data
- `~/.rakedb/` (catalog, cache, audit) unless you want the history

Quick way to create a clean archive from the project folder:

```powershell
Compress-Archive -Path rakedb, pyproject.toml, README.md, LICENSE, config.example.yaml, docs `
                 -DestinationPath rakedb-deploy.zip -Force
```

## Prerequisites on the new PC

1. **Python 3.12 or newer** from <https://www.python.org/downloads/windows/>
   (check "Add python.exe to PATH" during install).
2. `pip` (bundled with Python).
3. Optional: Git, Docker (only for the manual `benchmarks/sftp_e2e.py` script;
   the automated test suite runs its real-protocol SFTP tests in-process).

Verify:

```powershell
py --version        # 3.12+
py -m pip --version
```

## Install and run

```powershell
# 1. unzip / copy the project, then
cd C:\path\to\rakedb-project

# 2. create and activate a virtual environment
py -m venv .venv
.\.venv\Scripts\Activate.ps1
# if blocked by execution policy:
#   Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass

# 3. install (use -e . only if you will edit the code)
python -m pip install --upgrade pip
pip install .

# 4. verify
rakedb doctor

# 5. CLI
rakedb query "SELECT 1" -f json

# 6. web UI (localhost)
rakedb web --host 127.0.0.1 --port 8099
```

Open <http://127.0.0.1:8099>.

For development (tests, ruff, mypy):

```powershell
pip install -e ".[dev]"
pytest
```

## Configuration

- Copy `config.example.yaml` to `rakedb.yaml` (or set `RAKEDB_CONFIG` to its path).
- **Never put passwords/tokens in the file.** Use environment variables:
  - SFTP: `RAKEDB_SFTP_PASSWORD`, or an SSH key file / agent
  - HTTP: `RAKEDB_HTTP_TOKEN` or `RAKEDB_HTTP_USERNAME` + `RAKEDB_HTTP_PASSWORD`
- The web password/bearer token: `RAKEDB_WEB_PASSWORD` / `RAKEDB_WEB_TOKEN`.

## Expose on a trusted LAN (optional)

```powershell
$env:RAKEDB_WEB_TOKEN = "a-long-random-token"
rakedb web --host 0.0.0.0 --port 8099 --auth
```

The app refuses to bind beyond localhost without authentication. Put TLS
(reverse proxy) in front for anything beyond a trusted LAN.

## Run at startup (optional)

Use Task Scheduler ("At log on", action = the command below) or a service
wrapper such as NSSM:

```powershell
C:\path\to\rakedb-project\.venv\Scripts\rakedb.exe web --host 127.0.0.1 --port 8099
```

The local catalog/cache/audit live under `%USERPROFILE%\.rakedb`.

## Offline install (no internet on the target machine)

On a machine with internet:

```powershell
pip wheel . -w wheels
```

Copy the project and the `wheels/` folder to the target machine, then:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install --no-index --find-links wheels rakedb
```

## Verify the deployment

```powershell
rakedb doctor
rakedb query "SELECT 1 AS ok" -f json
rakedb web --host 127.0.0.1 --port 8099   # open the UI, add a source, run a query
```
