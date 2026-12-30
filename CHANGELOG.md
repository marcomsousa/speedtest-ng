# Changelog

All notable changes to `speedtest-ng` are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [3.3.0] - 2026-12-30

### Added

- Non-colliding canonical `speedtest_ng` Python package alongside the thin 100% drop-in `speedtest` compatibility shim, mirroring `rpi-bad-power-ng`. Custom integrations such as [`speedtest-ng-marketplace`](https://github.com/marcomsousa/speedtest-ng-marketplace) can import `speedtest_ng` without breaking if legacy `speedtest-cli` overwrites `site-packages/speedtest/`.
- Added `python -m speedtest_ng` entrypoint alongside `python -m speedtest`, plus `"Home Assistant Integration"` project URL metadata.

### Changed

- Updated Hatch dynamic versioning (`speedtest_ng/models.py`), wheel packaging (`packages = ["speedtest_ng", "speedtest"]`), console script entrypoints (`speedtest_ng.cli:main`), CI isolated wheel smoke tests, release tag verification, and tests (`test_ha_compat.py`) to verify dual-namespace identity and independence.

## [3.2.0] - 2026-12-25

### Added

- Dynamic multi-stream scaling (`desired_stream_count`) for HTTP fallback transfers (`run_http_transfer`), matching raw TCP scaling on Gigabit+ links when port `8080` is blocked.
- CLI `-v` / `--verbose` flag displaying active transport protocol (`tcp`/`http`), idle jitter, packet loss, and download/upload loaded latency (bufferbloat) without changing default/script output formats.
- `address_family_for_source()` helper matching socket address family (`AF_INET`/`AF_INET6`) to IPv4/IPv6 `--source` literals on dual-stack hosts across both TCP and HTTP transports.
- Security policy (`SECURITY.md`), SHA-pinned GitHub CodeQL workflow (`.github/workflows/codeql.yml`), and FOSSA license scan badge in `README.md`.

### Fixed

- **HTTP upload rollback on network/timeout errors:** `run_http_transfer()` now rolls back tentatively counted upload bytes (`req_sent`) when an upload request fails with `aiohttp.ClientError`, `OSError`, or a mid-test `TimeoutError` before the deadline.
- **Finite positive `timeout` validation:** `AsyncSpeedtest.__init__()` and CLI `--timeout` now reject non-finite (`NaN`/`inf`) and non-positive (`<= 0`) values upfront.
- Raised `_FastTCPConnector` `limit_per_host` from `16` to `20` so concurrent loaded-latency probes never queue behind 16 scaled HTTP transfer workers.

### Changed

- Expanded unit test coverage for HTTP upload rollback, dynamic HTTP scaling, `_http_loaded_ping_loop` error/cancel paths, dual-stack `--source` family detection, and CLI `--verbose` / timeout validation.
- Refreshed locked development dependencies in `uv.lock`.

## [3.1.1] - 2026-12-19

### Fixed

- Immediate SSL transport abort via `_FastTCPConnector` and an event-loop yield in `AsyncSpeedtest.aclose()`, fixing `ResourceWarning: unclosed <socket.socket>` / `unclosed transport <_SelectorSocketTransport>` when mid-stream HTTPS transfers end at deadline or cancellation in the synchronous `Speedtest` facade, and cancelling pending `_drain_waiter` futures on `aiohttp` backpressure teardown.
- `OoklaTCPConnection.close()` now aborts the underlying transport if `writer.wait_closed()` times out or is cancelled.
- Bounded `measure_http_latency()` response reads to `64 KiB` (`_read_limited`) to guard against oversized latency payloads.

### Changed

- Scoped opt-in live tests (`tests/test_real_api_calls.py`) to single-stream, sub-second transfers (`threads=1`, `0.4s`) covering both download and upload over TCP and HTTPS.
- Upgraded locked development and transitive dependencies (`mypy`, `ruff`, `coverage`, `multidict`, `idna`, etc.) in `uv.lock`.

## [3.1.0] - 2026-11-29

### Added

- Official Python `3.15` support (classifiers and CI matrix `3.11`–`3.15`).
- Concurrent loaded-latency (`loaded_ping_download` / `loaded_ping_upload`) probing during HTTP fallback transfers for feature parity with the TCP transport.
- Bounded metadata response size caps (`10 MiB` for config/server lists, `2 MiB` for Speedtest Mini probes, `1 MiB` for share API responses) to guard against unbounded memory growth.
- Dependabot configuration (`.github/dependabot.yml` for `uv` and `github-actions`) and `workflow_run`-gated `.github/workflows/dependabot-auto-merge.yml`.
- Release verification gate in `.github/workflows/publish.yml` (runs `ruff`, `mypy`, `pytest`, and release-tag/version validation before publishing to PyPI) and isolated wheel install smoke tests in `.github/workflows/ci.yml`.

### Changed

- Migrated package versioning to Hatch dynamic versioning backed by `speedtest/models.py::__version__` (single source of truth) and excluded dev/repo metadata (`uv.lock`, `AGENTS.md`, `.github`, `.coverage`) from source distributions (`sdist`).
- Refactored `run_http_transfer()` to use a looping worker pool sustaining load for the configured duration (improving Gigabit+ HTTP accuracy) and zero-copy 256 KiB upload chunks without per-chunk copies or `asyncio.sleep(0)` overhead.
- Capped TCP latency probe timeout to `min(timeout, 3.0)` under `protocol="auto"` so firewalled/blackholed port `8080` falls back to HTTP promptly.
- Replaced `aioresponses` (and its `aiohttp 3.14` monkeypatch) across the offline test suite with an in-process `aiohttp.web` loopback HTTP server (`MockSpeedtestHTTPServer`) exercising real streaming, keep-alive, and HTTP headers; raised dev dependency lower bounds and upgraded `uv.lock`.
- Hardened Ruff lint selection (`FURB`, `PERF`, `PYI`, `S`), adopted `typing.Self` for context managers, pinned GitHub Actions to commit SHAs, rewrote `CONTRIBUTING.md`, and removed obsolete `PLAN.md` and `speedtest-cli.1`.

### Fixed

- **HTTP upload status validation:** `run_http_transfer()` now verifies HTTP `200` on upload responses and rolls back tentative bytes on rejected (`4xx`/`5xx`) uploads instead of reporting fake positive speeds.
- **TCP premature EOF fallback:** `run_tcp_transfer()` now raises `SpeedtestTransferError` when a transfer completes with `0` bytes (even without an exception), allowing `protocol="auto"` to fall back transparently to HTTP.
- **TCP ping stream desync & dead-socket looping:** `OoklaTCPConnection.ping()` closes and aborts remaining probes on `TimeoutError`, `OSError`, or EOF so delayed `PONG` responses never corrupt subsequent RTT probes.
- **TCP chunk framing & teardown safety:** `upload_chunk()` checks deadline/cancellation before writing the `UPLOAD` header, `_tcp_worker` breaks on partial chunks to prevent desynchronized commands, `parse_tcp_target()` strips IPv6 brackets from tuple hosts, and `OoklaTCPConnection.close()` bounds `wait_closed()` with a timeout.
- **Dynamic scaling CLI progress output:** Progress callbacks emit the final end-of-transfer newline once when the last worker completes rather than mid-transfer after stream scaling.
- **Stale `closest` cache on re-discovery:** `AsyncSpeedtest.get_servers()` now clears `self.closest` alongside `self.servers`.
- **XML fallback HTTPS upgrade:** `resolve_server_url()` now upgrades XML-discovered `http://` server URLs to `https://` when `secure=True` (only explicit falsy `https_functional` opts out).
- **Speedtest Mini URL parsing:** `resolve_mini_server()` now accepts scheme-less host/IP inputs (e.g. `172.18.66.1`), strips query strings cleanly, and validates missing hostnames upfront.
- **Closed external `ClientSession` guard:** `AsyncSpeedtest._get_session()` now raises `RuntimeError` if an injected external session has been closed rather than silently creating an unowned internal session; `Speedtest.results` setter preserves `_share_callback`.
- **CLI validation & signal safety:** Put `--simple`/`--csv`/`--json` in a mutually exclusive group, validated `--timeout > 0`, broke immediately on `EPIPE` in `--list`, and made `SIGINT` handling signal-safe (exiting with POSIX code `130`).
- **Deterministic FD leak test:** Added `wait_idle()` synchronization on loopback mock servers to eliminate the cross-thread server socket teardown race that failed `test_no_file_descriptor_leaks` in CI.

## [3.0.1] - 2026-11-21

### Fixed

- Typed `SpeedtestResults.dict()` with `ResultDict(TypedDict)` and widened `get_servers(servers=..., exclude=...)` sequence item annotations to `Sequence[int | str | None] | None` so Home Assistant Core's existing `SpeedTestDataCoordinator` (`cast(dict[str, Any], self.api.results.dict())` and `servers=[self.config_entry.options.get(CONF_SERVER_ID)]`) passes `mypy --warn-redundant-casts` without requiring integration code edits in the dependency bump PR.

## [3.0.0] - 2026-11-21

### Added

- Modular, PEP 561-typed `speedtest` package (`speedtest/py.typed`) exposing both `AsyncSpeedtest` (with optional injected `aiohttp.ClientSession`) and the drop-in synchronous `Speedtest` facade.
- Clean-room `OoklaServer` raw TCP (`:8080`) transport (`speedtest/transport/tcp.py`) supporting `HI`/`HELLO`, `PING`/`PONG`, `DOWNLOAD`, `UPLOAD` (header-inclusive framing), and `QUIT` with automatic fallback to keep-alive `aiohttp` (`speedtest/transport/http.py`).
- Dynamic multi-stream scaling, warm-up + trimmed-mean throughput estimation, concurrent loaded-latency (bufferbloat) probing, and additive `SpeedtestResults` fields (`jitter`, `loaded_ping_download`, `loaded_ping_upload`, `packet_loss`, `protocol`).
- Primary JSON server discovery via `/api/js/servers` with automatic XML fallback and `--protocol {auto,tcp,http}` / `--no-secure` CLI flags.
- Deterministic offline `pytest` suite (`>= 95%` branch coverage, `filterwarnings = ["error"]`), `tests/test_ha_compat.py`, opt-in `@pytest.mark.real_api_call` live tests, and GitHub Actions CI, OIDC publish, and weekly live API workflows.

### Fixed

- **Unreachable servers returning `1,800,000 ms` ping** (Home Assistant `#174958`): failed latency probes are discarded instead of appending `3600`, RTT averages divide by actual probe count instead of `6`, per-probe `.i` cache-busters are preserved, `timeout` and proxy settings are honored, and `SpeedtestBestServerFailure` is raised when no candidate responds.
- **Memory growth and socket/fd leaks** (Home Assistant `#191133`): replaced per-request `HTTPUploaderData.pre_allocate()` buffers with a single shared read-only `memoryview` slice, removed import-time `_Py3Utf8Output` / `FileIO(..., closefd=True)` stdout/stderr wrapping (`ResourceWarning` on Python 3.14), and closed all sockets/sessions in `finally` blocks.
- **Stale/distant 10-server XML discovery & disappearing pinned servers** (Home Assistant `#179173`, `#115775`, `#135862`): `/api/js/servers` discovers local servers accurately while XML endpoints serve as fallback/supplement; all-failed discovery now raises `ServersRetrievalError` rather than returning `{}`.
- **Multi-gigabit throughput under-reporting** (Home Assistant `#178446`): replaced blocking `urllib` + `10240`-byte reads + `sleep(0.001)` busy-wait loops with native `asyncio` raw TCP and 256 KiB chunked streaming.
- **Stale `results.timestamp` & `_share` across reused instances:** `SpeedtestResults.touch_timestamp()` refreshes the ISO-8601 UTC timestamp (`datetime.now(UTC)`) and resets cached `_share` on each measurement cycle.
- **Crash & mutation bugs:** removed dead `DOM.parseString` fallback (`NameError`), non-200 config `None` return (`KeyError: 'client'`), in-place mutation of caller `servers`/`exclude` lists, non-idempotent `get_closest_servers()`, CLI `--exclude` without `--server` `NoMatchedServers` `TypeError`, and bare `Mozilla/5.0` `HTTP 403` rejections.

### Changed

- **Minimum Python version:** requires Python `>= 3.11` (all Python 2.4–3.10 compatibility shims removed).
- **HTTPS by default:** `secure=True` is now the default for both library calls and CLI invocations (`--no-secure` opts into plain HTTP).
- **Packaging & tooling:** migrated from `setup.py` / `setup.cfg` / `tox.ini` / `.travis.yml` to `uv` + `hatchling` (`pyproject.toml` + `uv.lock`), `ruff`, `mypy --strict`, and standard `logging.getLogger("speedtest")`.
