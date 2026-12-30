"""Compatibility re-exports for :mod:`speedtest_ng.exceptions`."""

from __future__ import annotations

from speedtest_ng.exceptions import (
    ConfigRetrievalError,
    InvalidServerIDType,
    InvalidSpeedtestMiniServer,
    NoMatchedServers,
    ServersRetrievalError,
    ShareResultsConnectFailure,
    ShareResultsSubmitFailure,
    SpeedtestBestServerFailure,
    SpeedtestCLIError,
    SpeedtestConfigError,
    SpeedtestException,
    SpeedtestHTTPError,
    SpeedtestMiniConnectFailure,
    SpeedtestMissingBestServer,
    SpeedtestServersError,
    SpeedtestTransferError,
    SpeedtestUploadTimeout,
)

__all__ = [
    "ConfigRetrievalError",
    "InvalidServerIDType",
    "InvalidSpeedtestMiniServer",
    "NoMatchedServers",
    "ServersRetrievalError",
    "ShareResultsConnectFailure",
    "ShareResultsSubmitFailure",
    "SpeedtestBestServerFailure",
    "SpeedtestCLIError",
    "SpeedtestConfigError",
    "SpeedtestException",
    "SpeedtestHTTPError",
    "SpeedtestMiniConnectFailure",
    "SpeedtestMissingBestServer",
    "SpeedtestServersError",
    "SpeedtestTransferError",
    "SpeedtestUploadTimeout",
]
