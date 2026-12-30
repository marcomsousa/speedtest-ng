"""Compatibility re-exports for :mod:`speedtest_ng.transport`."""

from __future__ import annotations

from speedtest_ng.transport import (
    OoklaTCPConnection,
    create_session,
    fetch_config,
    fetch_servers,
    measure_http_latency,
    measure_tcp_latency,
    parse_tcp_target,
    resolve_mini_server,
    resolve_server_url,
    run_http_transfer,
    run_tcp_transfer,
    share_results,
)

__all__ = [
    "OoklaTCPConnection",
    "create_session",
    "fetch_config",
    "fetch_servers",
    "measure_http_latency",
    "measure_tcp_latency",
    "parse_tcp_target",
    "resolve_mini_server",
    "resolve_server_url",
    "run_http_transfer",
    "run_tcp_transfer",
    "share_results",
]
