"""Unit tests for the clean-room OoklaServer raw TCP transport."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, Mock

import pytest

from speedtest_ng.exceptions import SpeedtestTransferError
from speedtest_ng.transport.tcp import (
    OoklaTCPConnection,
    measure_tcp_latency,
    parse_tcp_target,
    run_tcp_transfer,
)

if TYPE_CHECKING:
    from tests.conftest import MockOoklaServer


@pytest.mark.parametrize(
    ("server", "expected"),
    [
        ({"host": "speedtest.example.com:8080"}, ("speedtest.example.com", 8080)),
        ({"host": "speedtest.example.com"}, ("speedtest.example.com", 8080)),
        ({"host": ("[::1]", 5060)}, ("::1", 5060)),
        ({"host": ("::1", 5060)}, ("::1", 5060)),
        ({"host": "[::1]:9090"}, ("::1", 9090)),
        (
            {"url": "https://host.example.com:8443/speedtest/upload.php"},
            ("host.example.com", 8443),
        ),
        (
            {"url": "://host.example.com/speedtest/upload.php"},
            ("host.example.com", 8080),
        ),
    ],
)
def test_parse_tcp_target_variants(
    server: dict[str, object],
    expected: tuple[str, int],
) -> None:
    """Parse host/port from tuple, IPv4/hostname, IPv6, and fallback URL."""
    assert parse_tcp_target(server) == expected


def test_parse_tcp_target_missing() -> None:
    """Raise ValueError when neither host nor url provides a hostname."""
    with pytest.raises(ValueError, match="valid TCP host"):
        parse_tcp_target({"name": "no-host"})


async def test_tcp_connection_requires_open() -> None:
    """Calling commands before connecting raises SpeedtestTransferError."""
    conn = OoklaTCPConnection("127.0.0.1", 8080)
    with pytest.raises(SpeedtestTransferError, match="not open"):
        await conn.handshake()
    await conn.close()


async def test_tcp_handshake_ping_download_upload_and_quit(
    mock_ookla_server: MockOoklaServer,
) -> None:
    """Exercise full wire framing including header-inclusive UPLOAD counts."""
    async with OoklaTCPConnection("127.0.0.1", mock_ookla_server.port) as conn:
        banner = await conn.handshake()
        assert banner.startswith("HELLO ")

        with pytest.raises(ValueError, match="positive"):
            await conn.ping(count=0)

        avg_ms, jitter_ms, loss = await conn.ping(count=3)
        assert avg_ms >= 0.0
        assert jitter_ms >= 0.0
        assert loss == 0.0

        received: list[int] = []
        dl_bytes = await conn.download_chunk(
            32768,
            deadline=time.monotonic() + 5.0,
            on_bytes=received.append,
            is_cancelled=lambda: False,
        )
        assert dl_bytes == 32768
        assert sum(received) == 32768

        with pytest.raises(ValueError, match="exceed UPLOAD header"):
            await conn.upload_chunk(
                5,
                deadline=time.monotonic() + 5.0,
                on_bytes=lambda _: None,
                is_cancelled=lambda: False,
            )

        # Expired deadline before upload_chunk must send 0 bytes (no stray header)
        past_bytes = await conn.upload_chunk(
            16384,
            deadline=time.monotonic() - 1.0,
            on_bytes=lambda _: None,
            is_cancelled=lambda: False,
        )
        assert past_bytes == 0

        sent: list[int] = []
        ul_bytes = await conn.upload_chunk(
            16384,
            deadline=time.monotonic() + 5.0,
            on_bytes=sent.append,
            is_cancelled=lambda: False,
        )
        assert ul_bytes == 16384
        assert sum(sent) == 16384
        assert mock_ookla_server.recorded_uploads == [16384]

        # Confirm next PING on the SAME socket succeeds (proves exact wire framing)
        avg2, _, _ = await conn.ping(count=1)
        assert avg2 >= 0.0

    mock_ookla_server.wait_idle()
    assert "QUIT" in mock_ookla_server.commands


async def test_tcp_bad_handshake_ping_desync_and_eof(
    mock_ookla_server: MockOoklaServer,
) -> None:
    """Handle invalid handshakes, bad replies, EOF, and delayed-PONG desync."""
    mock_ookla_server.handshake_banner = b"NOT_HELLO\n"
    res = await measure_tcp_latency(
        {"host": f"127.0.0.1:{mock_ookla_server.port}"},
        probe_timeout=1.0,
    )
    assert res is None

    # Bad non-PONG line stays synchronized and completes remaining probes
    mock_ookla_server.handshake_banner = b"HELLO 2.11 test\n"
    mock_ookla_server.ping_bad_indices = {1}
    res_bad = await measure_tcp_latency(
        {"host": f"127.0.0.1:{mock_ookla_server.port}"},
        probe_timeout=0.5,
        ping_count=4,
    )
    assert res_bad is not None
    assert res_bad[2] == 25.0

    # Timeout/delayed PONG closes the desynchronized stream instead of reading
    # the stale PONG on probe 2 (1 of 4 succeeded -> 75% loss)
    mock_ookla_server.ping_bad_indices = set()
    mock_ookla_server.ping_delayed_indices = {1: 0.3}
    res_desync = await measure_tcp_latency(
        {"host": f"127.0.0.1:{mock_ookla_server.port}"},
        probe_timeout=0.08,
        ping_count=4,
    )
    assert res_desync is not None
    assert res_desync[2] == 75.0

    # Immediate EOF on probe 1 stops looping on dead socket (1 of 4 -> 75% loss)
    mock_ookla_server.ping_delayed_indices = {}
    mock_ookla_server.ping_eof_indices = {1}
    res_eof = await measure_tcp_latency(
        {"host": f"127.0.0.1:{mock_ookla_server.port}"},
        probe_timeout=0.5,
        ping_count=4,
    )
    assert res_eof is not None
    assert res_eof[2] == 75.0

    # All probes dropped -> None
    mock_ookla_server.ping_eof_indices = set()
    mock_ookla_server.ping_drop_indices = {0, 1}
    res_all_fail = await measure_tcp_latency(
        {"host": f"127.0.0.1:{mock_ookla_server.port}"},
        probe_timeout=0.1,
        ping_count=2,
    )
    assert res_all_fail is None

    assert await measure_tcp_latency({"name": "bad"}, probe_timeout=0.2) is None


async def test_tcp_transfer_download_upload_scaling_and_callbacks(
    mock_ookla_server: MockOoklaServer,
) -> None:
    """Run dynamic-scaling & fixed TCP transfers and verify single final callback."""
    events: list[tuple[int, int, bool, bool]] = []

    def _cb(idx: int, total: int, start: bool = False, end: bool = False) -> None:
        events.append((idx, total, start, end))

    server = {"host": f"127.0.0.1:{mock_ookla_server.port}"}
    # threads=None exercises dynamic stream scaling on loopback!
    dl = await run_tcp_transfer(
        server,
        direction="download",
        duration=0.25,
        io_timeout=2.0,
        threads=None,
        callback=_cb,
        measure_loaded_ping=True,
    )
    assert dl.protocol == "tcp"
    assert dl.total_bytes > 0
    assert dl.bps > 0.0
    assert dl.loaded_ping_ms is not None
    assert any(start for _, _, start, _ in events)
    final_ends = [ev for ev in events if ev[3] and ev[0] + 1 == ev[1]]
    assert len(final_ends) == 1

    ul = await run_tcp_transfer(
        server,
        direction="upload",
        duration=0.2,
        io_timeout=2.0,
        threads=2,
        measure_loaded_ping=False,
    )
    assert ul.protocol == "tcp"
    assert ul.total_bytes > 0
    assert ul.bps > 0.0
    assert ul.loaded_ping_ms is None


async def test_tcp_transfer_total_failure_premature_eof_and_cancellation(
    mock_ookla_server: MockOoklaServer,
) -> None:
    """Raise SpeedtestTransferError on worker errors OR silent 0-byte EOF."""
    server = {"host": f"127.0.0.1:{mock_ookla_server.port}"}

    # Silent premature EOF after valid HELLO must raise SpeedtestTransferError
    mock_ookla_server.download_eof_immediately = True
    with pytest.raises(SpeedtestTransferError, match="0 bytes"):
        await run_tcp_transfer(
            server,
            direction="download",
            duration=0.15,
            io_timeout=1.0,
            threads=1,
            measure_loaded_ping=False,
        )
    mock_ookla_server.download_eof_immediately = False

    # Bad handshake across all workers raises SpeedtestTransferError
    mock_ookla_server.handshake_banner = b"INVALID\n"
    with pytest.raises(SpeedtestTransferError, match="All TCP download workers failed"):
        await run_tcp_transfer(
            server,
            direction="download",
            duration=0.15,
            io_timeout=1.0,
            threads=1,
            measure_loaded_ping=False,
        )

    # Cancelled run with 0 bytes should NOT raise SpeedtestTransferError
    res_cancelled = await run_tcp_transfer(
        server,
        direction="download",
        duration=0.1,
        io_timeout=1.0,
        threads=1,
        is_cancelled=lambda: True,
        measure_loaded_ping=False,
    )
    assert res_cancelled.total_bytes == 0
    assert res_cancelled.bps == 0.0

    # Ensure no lingering coroutine warnings on server cleanup
    await asyncio.sleep(0)


async def test_tcp_connection_close_aborts_on_timeout_and_cancel() -> None:
    """Abort writer transport when wait_closed() times out or is cancelled."""
    # TimeoutError path
    timeout_writer = Mock()
    timeout_writer.is_closing.return_value = False
    timeout_writer.wait_closed = AsyncMock(side_effect=TimeoutError)
    timeout_writer.transport = Mock()
    conn_timeout = OoklaTCPConnection("127.0.0.1", 8080, timeout=0.1)
    conn_timeout._writer = timeout_writer
    await conn_timeout.close()
    timeout_writer.transport.abort.assert_called_once()

    # CancelledError path (abort and re-raise)
    cancel_writer = Mock()
    cancel_writer.is_closing.return_value = True
    cancel_writer.wait_closed = AsyncMock(side_effect=asyncio.CancelledError)
    cancel_writer.transport = Mock()
    conn_cancel = OoklaTCPConnection("127.0.0.1", 8080, timeout=0.1)
    conn_cancel._writer = cancel_writer
    with pytest.raises(asyncio.CancelledError):
        await conn_cancel.close()
    cancel_writer.transport.abort.assert_called_once()
