# Contributing to `speedtest-ng`

Thank you for contributing to `speedtest-ng`!

## Requirements

- **Python:** `3.11` through `3.15`
- **Package manager:** [`uv`](https://docs.astral.sh/uv/)
- **Runtime dependencies:** Keep runtime dependencies minimal (`aiohttp>=3.10.0` only unless strongly justified, to keep Home Assistant Core integration lightweight).
- **Protocol policy:** The raw TCP transport (`speedtest/transport/tcp.py`) is strictly clean-room. Never reverse-engineer Ookla's proprietary CLI binaries.

## Development Setup

```bash
uv sync --locked --all-groups
```

## Verification Before Opening a Pull Request

All pull requests should target `master` from a feature branch, use [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `chore:`, `docs:`, `refactor:`, `test:`, `ci:`), and pass every check cleanly:

```bash
uv run ruff check --no-fix .
uv run ruff format --check .
uv run mypy speedtest tests
uv run pytest
uv build
```

Offline tests run against deterministic in-process loopback TCP (`MockOoklaServer`) and HTTP (`MockSpeedtestHTTPServer` via `aiohttp.web`) servers with `filterwarnings = ["error"]` and a `>= 95%` branch coverage requirement.

To run opt-in live Speedtest.net smoke tests:

```bash
uv run pytest -m real_api_call --no-cov -v
```
