# AGENTS.md — `speedtest-ng`

## 1. Project Identity & Mission

- **Repository:** `marcomsousa/speedtest-ng` (100% independent public mirror, `isFork: false`)
- **Upstream Origin:** `sivel/speedtest-cli` (Matt Martz) — **officially archived (read-only) on April 30, 2026**; last pushed July 20, 2024; `master` at `2.1.4b1`, last PyPI release `2.1.3`.
- **License & Attribution:** **Apache License 2.0** (`LICENSE`). Preserve original copyright attribution (`Copyright 2012 Matt Martz`) and full Git history.
- **Primary Target:** Modern, drop-in, actively maintained Python 3.11+ successor to `speedtest-cli` on PyPI (`speedtest-ng`, exposing canonical `import speedtest_ng` and drop-in compatibility shim `import speedtest`) — engineered to modernize Home Assistant Core's built-in `speedtestdotnet` integration (`requirements = ["speedtest-cli==2.1.3"]`), power the companion [`speedtest-ng-marketplace`](https://github.com/marcomsousa/speedtest-ng-marketplace) custom integration without namespace collisions, and dramatically improve throughput accuracy on Gigabit+ fiber connections.

---

## 2. Repository Architecture Map

```text
speedtest-ng/
├── AGENTS.md                        # Repository overview & HA invariants
├── CHANGELOG.md                     # Release history (3.0.0+)
├── CONTRIBUTING.md                  # Contribution guidelines
├── LICENSE                          # Apache License 2.0
├── README.md                        # Documentation & usage examples
├── SECURITY.md                      # Security disclosure policy
├── pyproject.toml                   # uv + hatchling + ruff + mypy + pytest config
├── uv.lock                          # Locked dependencies
├── speedtest_ng/                    # Canonical non-colliding package
│   ├── __init__.py                  # Public exports
│   ├── __main__.py                  # `python -m speedtest_ng` entrypoint
│   ├── py.typed                     # PEP 561 marker
│   ├── exceptions.py                # SpeedtestException hierarchy
│   ├── models.py                    # Single-source __version__, SpeedtestResults, ResultDict, ServerDict
│   ├── metrics.py                   # Trimmed-mean estimator, jitter, stream scaling
│   ├── async_client.py              # Native asyncio AsyncSpeedtest engine
│   ├── client.py                    # Drop-in synchronous Speedtest facade
│   ├── cli.py                       # Modern argparse CLI (speedtest / speedtest-cli)
│   └── transport/
│       ├── __init__.py
│       ├── tcp.py                   # Clean-room OoklaServer port 8080 TCP protocol
│       └── http.py                  # Async aiohttp HTTP/HTTPS fallback & discovery
├── speedtest/                       # Thin drop-in shim re-exporting speedtest_ng
│   ├── __init__.py
│   ├── __main__.py                  # `python -m speedtest` entrypoint
│   ├── py.typed                     # PEP 561 marker
│   └── ...                          # Module-level compatibility re-exports
├── tests/
│   ├── conftest.py                  # Fixtures & loopback MockOoklaServer + aiohttp.web HTTP server
│   ├── test_ha_compat.py            # Live HA Core speedtestdotnet contract tests
│   ├── test_tcp_transport.py        # OoklaServer TCP protocol & error tests
│   ├── test_http_transport.py       # HTTP fallback, JSON/XML discovery & error tests
│   ├── test_async_client.py         # AsyncSpeedtest & metrics tests
│   ├── test_client.py               # Sync Speedtest facade & results tests
│   ├── test_cli.py                  # CLI flags & exit handling tests
│   └── test_real_api_calls.py       # @pytest.mark.real_api_call live tests
└── .github/
    ├── dependabot.yml               # Weekly uv & GitHub Actions dependency PRs
    └── workflows/
        ├── ci.yml                   # Lint, format, mypy, pytest matrix, build
        ├── codeql.yml               # Python CodeQL static security analysis
        ├── dependabot-auto-merge.yml # Auto-merge Dependabot PRs after CI passes
        ├── live_api.yml             # Scheduled & manual live API verification
        └── publish.yml              # PyPI OIDC trusted publish
```

---

## 3. Domain Invariants (Must Not Break)

Verified against live `homeassistant/components/speedtestdotnet` (`__init__.py`, `coordinator.py`, `diagnostics.py`, `sensor.py`, `quality_scale.yaml`, and `tests/components/speedtestdotnet/test_init.py`):

1. **Top-Level Imports:** `import speedtest` must expose `Speedtest`, `SpeedtestException`, `ConfigRetrievalError`, `NoMatchedServers`, `SpeedtestBestServerFailure`, and all existing exception subclasses.
2. **HA Core Call Sequence:**
   - `api = speedtest.Speedtest(secure=True)` (runs in executor; raises `ConfigRetrievalError` on setup failure).
   - `api.get_servers()` -> returns `dict[float, list[dict[str, Any]]]` keyed by distance, where each server dict contains `"country"`, `"name"`, `"sponsor"`, `"cc"`, and `"id"`.
   - `api.closest.clear()` -> `api.closest` must remain a mutable `list`.
   - `api.get_servers(servers=[server_id])` -> filters by server ID (accepts `int` or numeric `str`; static signature widens element type to `int | str | None` for HA Core mypy compatibility while rejecting `None` with `InvalidServerIDType` at runtime); clears stale `api.closest` and raises `speedtest.NoMatchedServers` when none match.
   - `best_server = api.get_best_server()` -> returns server dict with `"id"`, `"name"`, `"country"`, `"cc"`, `"sponsor"`, and `"latency"`.
   - `api.download()` and `api.upload()` -> populate `api.results` and return speeds in **bits per second (bps)** as `float`.
   - `api.results.dict()` -> returns `ResultDict` (`TypedDict`) containing `"download"` (bps), `"upload"` (bps), `"ping"` (ms), `"server"` (dict with `"id"`, `"name"`, `"country"`, `"cc"`, `"sponsor"`, `"latency"`), `"timestamp"` (ISO-8601 UTC string), `"bytes_sent"`, `"bytes_received"`, `"share"`, and `"client"` (plus additive metrics).
3. **Exception Hierarchy:** All runtime errors inherit from `speedtest.SpeedtestException`.
4. **Units:** `download` and `upload` are always **bits per second**; `ping`, `jitter`, and loaded latency are **milliseconds**.
5. **CLI Compatibility:** Preserves `--simple`, `--json`, `--csv`, `--csv-delimiter`, `--csv-header`, `--bytes`, `--server`, `--exclude`, `--list`, `--mini`, `--no-download`, `--no-upload`, `--single`, `--secure`, `--no-secure`, `--source`, `--timeout`, `--version`, `--no-pre-allocate`, `--protocol {auto,tcp,http}`, and `-v`/`--verbose`.
6. **Platinum Quality Scale Target in HA Core:** `quality_scale.yaml` lists `async-dependency`, `inject-websession`, and `strict-typing` as remaining Platinum blockers — addressed by `AsyncSpeedtest(session=...)` and `py.typed`.

---

## 4. Development, Testing & Release Guidelines

- **Git Identity:** Always commit under `Marco Sousa <marcomsousa@gmail.com>` (`marcomsousa` GitHub account). Follow Conventional Commits (`chore:`, `feat:`, `fix:`, `refactor:`, `test:`, `ci:`, `docs:`).
- **Standard Verification Commands:**
  ```bash
  uv sync --locked --all-groups
  uv run ruff check --no-fix .
  uv run ruff format --check .
  uv run mypy speedtest_ng speedtest tests
  uv run pytest
  uv build
  ```
- **Live Network Tests (opt-in only):**
  ```bash
  uv run pytest -m real_api_call --no-cov
  ```
- **Publishing to PyPI:**
  - Use **PyPI OIDC Trusted Publishing** (`marcomsousa/speedtest-ng`, workflow `publish.yml`, environment `pypi`). Never commit PyPI tokens.
  - Trigger releases via GitHub Releases (`gh release create vX.Y.Z ...`). Never reuse a deleted PyPI version filename.
- **Upstream Home Assistant Core PR Strategy (2-PR Rule):**
  - **PR 1:** Minimal dependency swap only (`speedtest-cli==2.1.3` -> `speedtest-ng==X.Y.Z` in `manifest.json` and `requirements_all.txt`) leveraging drop-in compatibility.
  - **PR 2:** Follow-up PR after PR 1 merges to adopt `AsyncSpeedtest`, injectable `aiohttp.ClientSession`, `"loggers": ["speedtest"]`, jitter/bufferbloat sensors, and companion HA cleanup (`coordinator.servers` clearing, `DEFAULT_SERVER` constant in `config_flow.py`, upload assertion in `test_sensor.py`).
- **Legacy Upstream History Note:** Full upstream Git commit history and release tags (`v0.3.4`–`v2.1.3`) are preserved; obsolete upstream experimental branches were pruned from `origin`, leaving `master` protected by a repository ruleset.
