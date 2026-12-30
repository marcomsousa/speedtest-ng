"""Compatibility re-exports for :mod:`speedtest_ng.metrics`."""

from __future__ import annotations

from speedtest_ng.metrics import (
    TransferProgress,
    TransferResult,
    compute_jitter,
    compute_latency_stats,
    desired_stream_count,
    estimate_bandwidth_bps,
)

__all__ = [
    "TransferProgress",
    "TransferResult",
    "compute_jitter",
    "compute_latency_stats",
    "desired_stream_count",
    "estimate_bandwidth_bps",
]
