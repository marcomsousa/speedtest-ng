# speedtest-ng

[![CI](https://github.com/marcomsousa/speedtest-ng/actions/workflows/ci.yml/badge.svg)](https://github.com/marcomsousa/speedtest-ng/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/speedtest-ng.svg)](https://pypi.org/project/speedtest-ng/)
[![Python versions](https://img.shields.io/pypi/pyversions/speedtest-ng.svg)](https://pypi.org/project/speedtest-ng/)
[![Downloads](https://static.pepy.tech/badge/speedtest-ng)](https://pepy.tech/projects/speedtest-ng)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-green.svg)](https://github.com/marcomsousa/speedtest-ng/blob/master/LICENSE)
[![FOSSA Status](https://app.fossa.com/api/projects/git%2Bgithub.com%2Fmarcomsousa%2Fspeedtest-ng.svg?type=shield)](https://app.fossa.com/projects/git%2Bgithub.com%2Fmarcomsousa%2Fspeedtest-ng?ref=badge_shield)

Modern, actively maintained **Python 3.11+** `asyncio` and raw-TCP (`OoklaServer`) successor to `sivel/speedtest-cli`, providing a CLI (`speedtest` / `speedtest-cli`), a non-colliding canonical library package (`import speedtest_ng`), and a drop-in compatibility shim (`import speedtest`) engineered for Gigabit+ fiber accuracy and Home Assistant's `speedtestdotnet` integration (plus the companion [`speedtest-ng-marketplace`](https://github.com/marcomsousa/speedtest-ng-marketplace) custom integration).

> **Attribution:** `speedtest-ng` is an independent continuation of Matt Martz's archived [`sivel/speedtest-cli`](https://github.com/sivel/speedtest-cli) project (`Copyright 2012 Matt Martz`), preserving the **Apache License 2.0** and full Git history.

## Highlights (`3.x`)

- **Native `AsyncSpeedtest` + Injectable `aiohttp.ClientSession`:** Run directly on an existing `asyncio` event loop without thread-pool blocking, while keeping the synchronous `Speedtest` facade 100% drop-in compatible across Python `3.11`–`3.15`.
- **Clean-Room `OoklaServer` Raw TCP (`:8080`) Transport + Automatic HTTP Fallback:** Speaks `HI`/`HELLO`, `PING`/`PONG`, `DOWNLOAD`, `UPLOAD`, `QUIT` with zero-copy 256 KiB buffers and transparent fallback to keep-alive `aiohttp` when port `8080` is blocked or returns premature EOF.
- **Dynamic Multi-Stream Scaling & Statistical Windowing:** Scales streams dynamically on Gigabit+ links, sustains full-duration worker pools over both TCP and HTTP, discards TCP slow-start warm-up and outliers via trimmed mean, and reports additive `jitter`, `packet_loss`, `loaded_ping_download`, `loaded_ping_upload`, and `protocol` fields.
- **Modern JSON Server Discovery:** Queries Speedtest.net's `/api/js/servers` endpoint first (fixing stale/distant 10-server XML fallbacks) with automatic XML fallback, bounded metadata payload reads, and HTTPS (`secure=True`) by default.
- **Reliability & Leak Fixes:** Eliminates phantom `1,800,000 ms` latency values on unreachable servers, prevents TCP ping stream desync and fake-positive rejected HTTP uploads, removes multi-MB per-request upload buffer allocations and stdout/stderr fd wrapping leaks, and refreshes timestamps between reused runs.

## Installation

```bash
uv add speedtest-ng
```

or with `pip`:

```bash
pip install speedtest-ng
```

## CLI Usage

```bash
speedtest --simple
speedtest --json
speedtest --protocol tcp
speedtest --protocol http --no-secure
speedtest --list
speedtest --server 19911 --bytes
```

Key CLI options:

- `--protocol {auto,tcp,http}` — Transfer transport (`auto` prefers raw TCP `:8080` with automatic HTTP fallback).
- `--simple`, `--json`, `--csv`, `--csv-delimiter`, `--csv-header` — Output formats.
- `--bytes` — Report human-readable output in MB/s instead of Mbit/s.
- `--no-download`, `--no-upload`, `--single` — Run partial or single-stream tests.
- `--server ID`, `--exclude ID`, `--list`, `--mini URL` — Server discovery and selection.
- `--secure` (default) / `--no-secure`, `--source IP`, `--timeout SEC`, `--share`, `-v` / `--verbose`, `--version`.

## Python API

### Async API (Recommended)

Use the non-colliding `speedtest_ng` namespace for new applications and Home Assistant Marketplace / HACS integrations (safe alongside legacy `speedtest-cli` on `site-packages/speedtest/`):

```python
import asyncio
import aiohttp
from speedtest_ng import AsyncSpeedtest


async def main() -> None:
    async with aiohttp.ClientSession() as session:
        client = AsyncSpeedtest(session=session)
        await client.get_servers()
        best = await client.get_best_server()
        download_bps = await client.download()
        upload_bps = await client.upload()
        print(
            best["sponsor"], client.results.ping, download_bps / 1e6, upload_bps / 1e6
        )


asyncio.run(main())
```

### Synchronous Drop-In API (`speedtest-cli` Compatible)

```python
import speedtest

api = speedtest.Speedtest(secure=True)
api.get_servers()
best = api.get_best_server()
api.download()
api.upload()
results = api.results.dict()
print(results["ping"], results["download"] / 1e6, results["upload"] / 1e6)
```

## Development

```bash
uv sync --all-groups
uv run ruff check --no-fix .
uv run ruff format --check .
uv run mypy speedtest_ng speedtest tests
uv run pytest
```

Opt-in live Speedtest.net tests:

```bash
uv run pytest -m real_api_call --no-cov
```


## License

[![FOSSA Status](https://app.fossa.com/api/projects/git%2Bgithub.com%2Fmarcomsousa%2Fspeedtest-ng.svg?type=large)](https://app.fossa.com/projects/git%2Bgithub.com%2Fmarcomsousa%2Fspeedtest-ng?ref=badge_large)
