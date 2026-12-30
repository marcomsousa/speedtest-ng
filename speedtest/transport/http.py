"""Compatibility re-exports for :mod:`speedtest_ng.transport.http`."""

from __future__ import annotations

from speedtest_ng.transport.http import (
    CHUNK_SIZE,
    SPEEDTEST_HOST,
    create_session,
    fetch_config,
    fetch_servers,
    measure_http_latency,
    resolve_mini_server,
    resolve_server_url,
    run_http_transfer,
    share_results,
    speedtest_url,
)

__all__ = [
    "CHUNK_SIZE",
    "SPEEDTEST_HOST",
    "create_session",
    "fetch_config",
    "fetch_servers",
    "measure_http_latency",
    "resolve_mini_server",
    "resolve_server_url",
    "run_http_transfer",
    "share_results",
    "speedtest_url",
]
