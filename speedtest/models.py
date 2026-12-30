"""Compatibility re-exports for :mod:`speedtest_ng.models`."""

from __future__ import annotations

from speedtest_ng.models import (
    ActiveProtocol,
    FakeShutdownEvent,
    ProtocolName,
    ResultDict,
    ServerDict,
    SpeedtestResults,
    __version__,
    address_family_for_source,
    build_user_agent,
    distance,
    do_nothing,
    utc_timestamp_iso,
)

__all__ = [
    "ActiveProtocol",
    "FakeShutdownEvent",
    "ProtocolName",
    "ResultDict",
    "ServerDict",
    "SpeedtestResults",
    "__version__",
    "address_family_for_source",
    "build_user_agent",
    "distance",
    "do_nothing",
    "utc_timestamp_iso",
]
