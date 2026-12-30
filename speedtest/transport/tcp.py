"""Compatibility re-exports for :mod:`speedtest_ng.transport.tcp`."""

from __future__ import annotations

from speedtest_ng.transport.tcp import (
    OoklaTCPConnection,
    measure_tcp_latency,
    parse_tcp_target,
    run_tcp_transfer,
)

__all__ = [
    "OoklaTCPConnection",
    "measure_tcp_latency",
    "parse_tcp_target",
    "run_tcp_transfer",
]
