"""Unit tests for AsyncSpeedtest and statistical bandwidth metrics."""

from __future__ import annotations

import copy
import re
from typing import TYPE_CHECKING

import aiohttp
import pytest

from speedtest_ng.async_client import AsyncSpeedtest
from speedtest_ng.exceptions import SpeedtestBestServerFailure, SpeedtestTransferError
from speedtest_ng.metrics import (
    TransferProgress,
    compute_jitter,
    compute_latency_stats,
    desired_stream_count,
    estimate_bandwidth_bps,
)
from tests.conftest import SAMPLE_CONFIG_XML

if TYPE_CHECKING:
    from tests.conftest import MockOoklaServer, MockSpeedtestHTTPServer


def test_metrics_helpers() -> None:
    """Cover jitter, latency stats, trimmed-mean estimator, and stream scaling."""
    assert compute_jitter([]) is None
    assert compute_jitter([10.0]) == 0.0
    assert compute_jitter([10.0, 14.0, 12.0]) == 3.0

    with pytest.raises(ValueError, match="at least one sample"):
        compute_latency_stats([])
    avg, jit = compute_latency_stats([10.0, 20.0])
    assert avg == 15.0
    assert jit == 10.0

    assert estimate_bandwidth_bps([], 0, 1.0) == 0.0
    assert estimate_bandwidth_bps([], 1000, 0.0) == 0.0
    assert estimate_bandwidth_bps([(0.0, 0), (1.0, 1000)], 1000, 1.0) == 8000.0

    # 10 intervals: initial warm-up + low/high outliers trimmed
    samples = [
        (0.0, 0),
        (0.1, 10_000),  # slow start
        (0.2, 20_000),  # slow start
        (0.3, 120_000),  # 8 Mbps
        (0.4, 220_000),  # 8 Mbps
        (0.5, 320_000),  # 8 Mbps
        (0.6, 420_000),  # 8 Mbps
        (0.7, 520_000),  # 8 Mbps
        (0.8, 620_000),  # 8 Mbps
        (0.9, 630_000),  # low dip
        (1.0, 1_130_000),  # spike
    ]
    bps = estimate_bandwidth_bps(samples, 1_130_000, 1.0)
    assert bps == pytest.approx(8_000_000.0)

    assert desired_stream_count(20_000_000.0, 4) == 4
    assert desired_stream_count(150_000_000.0, 4) == 8
    assert desired_stream_count(700_000_000.0, 8) == 16

    prog = TransferProgress()
    prog.record(0)
    assert prog.bytes_transferred == 0
    prog.record(100)
    prog.rollback(40)
    assert prog.bytes_transferred == 60
    prog.rollback(1000)
    assert prog.bytes_transferred == 0
    prog.rollback(0)
    assert prog.bytes_transferred == 0

    assert (
        estimate_bandwidth_bps(
            [(0.0, 0), (0.0, 100), (0.1, 200), (0.2, 300), (0.3, 400), (0.4, 500)],
            500,
            0.4,
            warmup_fraction=1.0,
        )
        == 10000.0
    )
    assert (
        estimate_bandwidth_bps(
            [(0.0, 0), (0.1, 100), (0.2, 200), (0.3, 300), (0.4, 400)],
            400,
            0.4,
            trim_low=0.9,
            trim_high=0.9,
        )
        == 8000.0
    )


async def test_async_client_invalid_protocol_and_closed_external_session() -> None:
    """Reject unknown protocols, invalid timeouts, and closed external sessions."""
    with pytest.raises(ValueError, match="Unsupported protocol"):
        AsyncSpeedtest(protocol="udp")  # type: ignore[arg-type]

    for bad_timeout in (0.0, -5.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="finite positive"):
            AsyncSpeedtest(timeout=bad_timeout)

    session = aiohttp.ClientSession()
    await session.close()
    client = AsyncSpeedtest(session=session)
    with pytest.raises(
        RuntimeError, match=r"Injected aiohttp\.ClientSession is closed"
    ):
        await client.get_config()


async def test_async_client_auto_falls_back_to_http_when_tcp_blocked(
    mock_http_server: MockSpeedtestHTTPServer,
) -> None:
    """When TCP port is unreachable, protocol='auto' falls back to HTTP."""
    servers_payload = [
        {
            "url": f"{mock_http_server.base_url}/speedtest/upload.php",
            "lat": "41.39",
            "lon": "2.17",
            "name": "Fallback",
            "country": "Spain",
            "cc": "ES",
            "sponsor": "HTTP Only",
            "id": "55",
            "https_functional": 0,
            "host": "127.0.0.1:1",  # Refused TCP port
        }
    ]
    mock_http_server.add("GET", "/speedtest-config.php", body=SAMPLE_CONFIG_XML)
    mock_http_server.add(
        "GET", "/api/js/servers", json_body=copy.deepcopy(servers_payload)
    )
    mock_http_server.add(
        "GET", "/speedtest/latency.txt", body=b"test=test", repeat=True
    )
    mock_http_server.add(
        "GET",
        re.compile(r"^/speedtest/random\d+x\d+\.jpg$"),
        body=b"Z" * 16384,
        repeat=True,
    )
    mock_http_server.add(
        "POST", "/speedtest/upload.php", status=200, body="size=1", repeat=True
    )

    async with AsyncSpeedtest(
        protocol="auto",
        config={
            "length": {"download": 0.1, "upload": 0.1},
            "sizes": {"download": [350], "upload": [32]},
            "counts": {"download": 1, "upload": 1},
            "upload_max": 1,
        },
    ) as client:
        best = await client.get_best_server()
        assert best["id"] == "55"
        assert client.results.protocol == "http"

        dl = await client.download()
        assert dl > 0.0
        assert client.results.protocol == "http"
        assert client.results.loaded_ping_download is not None


async def test_async_client_explicit_tcp_errors_and_stale_closest_cleared(
    mock_ookla_server: MockOoklaServer,
    mock_http_server: MockSpeedtestHTTPServer,
) -> None:
    """Explicit protocol='tcp' does not fall back; get_servers clears stale closest."""
    servers_payload = [
        {
            "url": f"http://127.0.0.1:{mock_ookla_server.port}/speedtest/upload.php",
            "lat": "42.5",
            "lon": "2.5",
            "name": "Far",
            "country": "ES",
            "cc": "ES",
            "sponsor": "Far",
            "id": "20",
            "https_functional": 0,
            "host": f"127.0.0.1:{mock_ookla_server.port}",
        },
        {
            "url": f"http://127.0.0.1:{mock_ookla_server.port}/speedtest/upload.php",
            "lat": "41.3874",
            "lon": "2.1686",
            "name": "Near",
            "country": "ES",
            "cc": "ES",
            "sponsor": "Near",
            "id": "10",
            "https_functional": 0,
            "host": f"127.0.0.1:{mock_ookla_server.port}",
        },
    ]
    mock_http_server.add("GET", "/speedtest-config.php", body=SAMPLE_CONFIG_XML)
    mock_http_server.add(
        "GET",
        "/api/js/servers",
        json_body=copy.deepcopy(servers_payload),
        repeat=True,
    )

    async with AsyncSpeedtest(protocol="tcp") as client:
        c1 = await client.get_closest_servers(limit=2)
        c2 = await client.get_closest_servers(limit=2)
        assert len(c1) == 2
        assert len(c2) == 2
        assert c2[0]["id"] == "10"

        best = await client.get_best_server()
        assert client.best["id"] == best["id"]

        # Re-filtering via get_servers() MUST clear stale self.closest automatically
        await client.get_servers(servers=["20"])
        assert client.closest == []
        best2 = await client.get_best_server()
        assert best2["id"] == "20"

        # Empty/failing server probes -> SpeedtestBestServerFailure
        mock_ookla_server.handshake_banner = b"ERR\n"
        with pytest.raises(SpeedtestBestServerFailure, match="Unable to connect"):
            await client.get_best_server()

        # Explicit TCP failure during download raises SpeedtestTransferError
        with pytest.raises(SpeedtestTransferError, match="All TCP download"):
            await client.download()


async def test_async_client_get_best_server_empty_candidates(
    mock_http_server: MockSpeedtestHTTPServer,
) -> None:
    """Raise SpeedtestBestServerFailure if server list resolves empty."""
    mock_http_server.add("GET", "/speedtest-config.php", body=SAMPLE_CONFIG_XML)
    mock_http_server.add("GET", "/api/js/servers", json_body=[])
    mock_http_server.add(
        "GET",
        re.compile(r"^/speedtest-servers"),
        body="<settings><servers></servers></settings>",
        repeat=True,
    )

    async with AsyncSpeedtest(protocol="http") as client:
        await client.get_config()
        with pytest.raises(SpeedtestBestServerFailure, match="Unable to connect"):
            await client.get_best_server([{"host": "127.0.0.1:1", "url": ""}])

        client.servers = {1.0: []}
        with pytest.raises(SpeedtestBestServerFailure, match="Unable to connect"):
            await client.get_best_server()


async def test_async_client_transfer_eof_auto_fallback_mini_and_share(
    mock_ookla_server: MockOoklaServer,
    mock_http_server: MockSpeedtestHTTPServer,
) -> None:
    """Cover mid-transfer TCP EOF -> HTTP fallback, mini server, and share."""
    servers_payload = [
        {
            "url": f"{mock_http_server.base_url}/speedtest/upload.php",
            "lat": "41.39",
            "lon": "2.17",
            "name": "Server1",
            "country": "ES",
            "cc": "ES",
            "sponsor": "S1",
            "id": "1",
            "https_functional": 0,
            "host": f"127.0.0.1:{mock_ookla_server.port}",
        }
    ]
    mock_http_server.add(
        "GET", "/speedtest-config.php", body=SAMPLE_CONFIG_XML, repeat=True
    )
    mock_http_server.add(
        "GET",
        "/api/js/servers",
        json_body=copy.deepcopy(servers_payload),
        repeat=True,
    )
    mock_http_server.add(
        "GET", "/speedtest/latency.txt", body="test=test\n", repeat=True
    )
    mock_http_server.add(
        "GET",
        re.compile(r"^/speedtest/random\d+x\d+\.jpg$"),
        body=b"A" * 16384,
        repeat=True,
    )
    mock_http_server.add(
        "GET",
        "/mini",
        body='<script>var cfg = { upload_extension: "php" };</script>',
    )
    mock_http_server.add("POST", "/api/api.php", body="resultid=98765")

    async with AsyncSpeedtest(
        config={
            "length": {"download": 0.1, "upload": 0.1},
            "sizes": {"download": [350], "upload": [32768]},
            "counts": {"download": 1, "upload": 1},
            "upload_max": 1,
        }
    ) as client:
        mini = await client.set_mini_server(f"{mock_http_server.base_url}/mini")
        assert mini[0]["sponsor"] == "Speedtest Mini"
        client.servers.clear()
        client.closest.clear()
        client._best.clear()

        await client.get_best_server()
        assert client.results.protocol == "tcp"

        # Premature TCP EOF after valid HELLO must transparently fall back to HTTP!
        mock_ookla_server.download_eof_immediately = True
        dl = await client.download()
        assert dl > 0.0
        assert client.results.protocol == "http"

        share_url = await client.share()
        assert share_url == "https://www.speedtest.net/result/98765.png"
        assert await client.share() == share_url
