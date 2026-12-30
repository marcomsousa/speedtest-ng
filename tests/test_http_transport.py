"""Unit tests for async HTTP transport, XML/JSON discovery, and error handling."""

from __future__ import annotations

import asyncio
import copy
import re
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock, patch

import aiohttp
import pytest
from aiohttp import web

from speedtest_ng.exceptions import (
    ConfigRetrievalError,
    InvalidServerIDType,
    InvalidSpeedtestMiniServer,
    NoMatchedServers,
    ServersRetrievalError,
    ShareResultsConnectFailure,
    ShareResultsSubmitFailure,
    SpeedtestConfigError,
    SpeedtestMiniConnectFailure,
    SpeedtestTransferError,
    SpeedtestUploadTimeout,
)
from speedtest_ng.models import SpeedtestResults
from speedtest_ng.transport import http as http_mod
from speedtest_ng.transport.http import (
    _FastTCPConnector,
    _http_loaded_ping_loop,
    _normalize_server,
    _upload_body_generator,
    create_session,
    fetch_config,
    fetch_servers,
    measure_http_latency,
    resolve_mini_server,
    resolve_server_url,
    run_http_transfer,
    share_results,
)
from tests.conftest import (
    SAMPLE_CONFIG_XML,
    SAMPLE_SERVERS_JSON,
    SAMPLE_SERVERS_XML,
)

if TYPE_CHECKING:
    from tests.conftest import MockSpeedtestHTTPServer


async def test_fetch_config_success_errors_and_size_cap(
    mock_http_server: MockSpeedtestHTTPServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Parse valid XML, enforce payload size cap, and raise typed errors."""
    mock_http_server.add("GET", "/speedtest-config.php", body=SAMPLE_CONFIG_XML)
    mock_http_server.add("GET", "/speedtest-config.php", status=503)
    mock_http_server.add("GET", "/speedtest-config.php", drop=True)
    mock_http_server.add("GET", "/speedtest-config.php", body="<settings><broken")
    mock_http_server.add(
        "GET",
        "/speedtest-config.php",
        body="<settings><client ip='1.1.1.1' /></settings>",
    )
    mock_http_server.add(
        "GET",
        "/speedtest-config.php",
        body=(
            "<settings><server-config threadcount='4' ignoreids='' />"
            "<download testlength='10' threadsperurl='4' />"
            "<upload testlength='10' ratio='5' maxchunkcount='6' threads='2' />"
            "<client lat='not-a-float' lon='2.0' /></settings>"
        ),
    )

    async with create_session() as session:
        cfg, lat_lon = await fetch_config(session, secure=True)
        assert lat_lon == (41.3874, 2.1686)
        assert cfg["ignore_servers"] == [999]
        # Verify real HTTP headers were sent over loopback
        req = mock_http_server.requests[0]
        assert req.scheme == "https"
        assert req.host == "www.speedtest.net"
        assert req.headers.get("Cache-Control") == "no-cache"
        assert req.headers.get("User-Agent", "").startswith("speedtest-ng/")

        with pytest.raises(ConfigRetrievalError, match="HTTP 503"):
            await fetch_config(session)

        with pytest.raises(ConfigRetrievalError):
            await fetch_config(session)

        with pytest.raises(SpeedtestConfigError, match="Malformed"):
            await fetch_config(session)

        with pytest.raises(SpeedtestConfigError, match="missing required"):
            await fetch_config(session)

        with pytest.raises(SpeedtestConfigError, match="Unknown location"):
            await fetch_config(session)

        # Exceeding metadata response size cap raises ConfigRetrievalError
        monkeypatch.setattr(http_mod, "_MAX_METADATA_BYTES", 64)
        mock_http_server.add("GET", "/speedtest-config.php", body="A" * 200)
        with pytest.raises(ConfigRetrievalError, match="exceeded limit"):
            await fetch_config(session)


async def test_fetch_servers_json_xml_fallback_and_non_mutation(
    mock_http_server: MockSpeedtestHTTPServer,
) -> None:
    """Verify JSON primary, XML fallback/supplement, and caller list immutability."""
    config = {"ignore_servers": [999], "threads": {"download": 8}}
    origin = (41.3874, 2.1686)
    include_arg: list[int | str] = ["300"]
    exclude_arg: list[int | str] = ["2"]

    # 1. JSON returns local servers (without id 300), so XML supplements it!
    mock_http_server.add(
        "GET", "/api/js/servers", json_body=copy.deepcopy(SAMPLE_SERVERS_JSON)
    )
    mock_http_server.add(
        "GET", "/speedtest-servers-static.php", body=SAMPLE_SERVERS_XML
    )

    # 2. JSON fails with 403 -> falls back to XML completely
    mock_http_server.add("GET", "/api/js/servers", status=403)
    mock_http_server.add(
        "GET", "/speedtest-servers-static.php", body=SAMPLE_SERVERS_XML
    )

    # 3. All HTTP endpoints fail when secure=False -> raises ServersRetrievalError
    mock_http_server.add(
        "GET", "/api/js/servers", scheme="http", host="www.speedtest.net", status=500
    )
    mock_http_server.add(
        "GET",
        "/speedtest-servers-static.php",
        scheme="http",
        host="www.speedtest.net",
        status=500,
    )
    mock_http_server.add(
        "GET",
        "/speedtest-servers.php",
        scheme="http",
        host="www.speedtest.net",
        body="<not-xml",
    )
    mock_http_server.add(
        "GET",
        "/speedtest-servers-static.php",
        scheme="http",
        host="c.speedtest.net",
        drop=True,
    )
    mock_http_server.add(
        "GET",
        "/speedtest-servers.php",
        scheme="http",
        host="c.speedtest.net",
        status=502,
    )

    async with create_session() as session:
        srv_map = await fetch_servers(
            session,
            config=config,
            lat_lon=origin,
            secure=True,
            servers=include_arg,
            exclude=exclude_arg,
        )
        # Caller lists MUST NOT be mutated into ints!
        assert include_arg == ["300"]
        assert exclude_arg == ["2"]
        flat = [item for grp in srv_map.values() for item in grp]
        assert [item["id"] for item in flat] == ["300"]

        fallback_map = await fetch_servers(
            session,
            config=config,
            lat_lon=origin,
            secure=True,
        )
        fallback_ids = {item["id"] for grp in fallback_map.values() for item in grp}
        assert fallback_ids == {"1", "300"}

        with pytest.raises(ServersRetrievalError, match="HTTP"):
            await fetch_servers(
                session,
                config=config,
                lat_lon=origin,
                secure=False,
            )


async def test_fetch_servers_validation_and_no_matched(
    mock_http_server: MockSpeedtestHTTPServer,
) -> None:
    """Validate invalid server IDs (including None) and empty filter results."""
    config = {"ignore_servers": [999], "threads": {"download": 4}}
    mock_http_server.add(
        "GET",
        "/api/js/servers",
        json_body=copy.deepcopy(SAMPLE_SERVERS_JSON),
        repeat=True,
    )
    mock_http_server.add(
        "GET",
        re.compile(r"^/speedtest-servers"),
        body=SAMPLE_SERVERS_XML,
        repeat=True,
    )

    async with create_session() as session:
        with pytest.raises(InvalidServerIDType, match="invalid server type"):
            await fetch_servers(
                session, config=config, lat_lon=(0.0, 0.0), servers=["abc"]
            )
        with pytest.raises(InvalidServerIDType, match="invalid server type"):
            await fetch_servers(
                session, config=config, lat_lon=(0.0, 0.0), servers=[True]
            )
        with pytest.raises(InvalidServerIDType, match="invalid server type"):
            await fetch_servers(
                session, config=config, lat_lon=(0.0, 0.0), servers=[None]
            )
        with pytest.raises(NoMatchedServers):
            await fetch_servers(
                session, config=config, lat_lon=(0.0, 0.0), servers=["88888"]
            )


def test_resolve_server_url_upgrade_rules() -> None:
    """Verify HTTPS upgrade for JSON, XML fallback (absent key), and opt-out (0)."""
    # JSON server with https_functional=1 upgrades when secure=True
    assert resolve_server_url(
        {"url": "http://example.com:8080/speedtest/upload.php", "https_functional": 1},
        secure=True,
    ).startswith("https://")
    # XML server without https_functional upgrades when secure=True
    assert resolve_server_url(
        {"url": "http://xml.example.com:8080/speedtest/upload.php"},
        secure=True,
    ).startswith("https://")
    # Explicit https_functional=0 stays on http:// even when secure=True
    assert resolve_server_url(
        {"url": "http://http-only.example.com/upload.php", "https_functional": 0},
        secure=True,
    ).startswith("http://")
    # Protocol-relative URL honors secure flag
    assert resolve_server_url({"url": "://h/upload.php"}, secure=False).startswith(
        "http://"
    )
    assert resolve_server_url({"url": "://h/upload.php"}, secure=True).startswith(
        "https://"
    )


async def test_measure_http_latency_cache_buster_and_dead_server(
    mock_http_server: MockSpeedtestHTTPServer,
) -> None:
    """Verify .0/.1/.2 cache-busters, true avg RTT, and None on dead servers."""
    seen_queries: list[str] = []

    def _ok_cb(request: web.Request, *_args: Any) -> web.StreamResponse:
        seen_queries.append(request.query_string)
        return web.Response(status=200, text="test=test\n")

    server = {
        "url": f"{mock_http_server.base_url}/speedtest/upload.php",
        "https_functional": 0,
    }

    mock_http_server.add("GET", "/speedtest/latency.txt", callback=_ok_cb)
    mock_http_server.add("GET", "/speedtest/latency.txt", status=500)
    mock_http_server.add("GET", "/speedtest/latency.txt", callback=_ok_cb)
    # Subsequent probes fail -> MUST return None (never 1,800,000 ms!)
    mock_http_server.add("GET", "/speedtest/latency.txt", status=404, repeat=True)

    async with create_session() as session:
        with pytest.raises(ValueError, match="positive"):
            await measure_http_latency(session, server, ping_count=0)

        res = await measure_http_latency(session, server, secure=True, ping_count=3)
        assert res is not None
        avg_ms, jitter_ms, loss = res
        assert 0.0 <= avg_ms < 5000.0
        assert jitter_ms >= 0.0
        assert loss == 33.33
        assert len(seen_queries) == 2
        assert seen_queries[0].endswith(".0")
        assert seen_queries[1].endswith(".2")

        dead = await measure_http_latency(session, server, secure=True, ping_count=3)
        assert dead is None

        # Oversized latency.txt (> 64 KiB) counts as failed probe, not ValueError
        mock_http_server.clear()
        mock_http_server.add(
            "GET",
            "/speedtest/latency.txt",
            body=b"X" * 70_000,
            repeat=True,
        )
        oversized = await measure_http_latency(
            session, server, secure=True, ping_count=2
        )
        assert oversized is None


async def test_run_http_transfer_download_upload_loaded_ping_and_failures(
    mock_http_server: MockSpeedtestHTTPServer,
) -> None:
    """Exercise real HTTP streaming, keep-alive, loaded ping, and non-200 upload."""
    server = {
        "url": f"{mock_http_server.base_url}/speedtest/upload.php",
        "https_functional": 0,
    }
    config: dict[str, Any] = {
        "sizes": {"download": [350], "upload": [32768]},
        "counts": {"download": 2, "upload": 2},
        "threads": {"download": 2, "upload": 2},
        "upload_max": 2,
    }
    uploaded_payloads: list[int] = []
    callback_events: list[tuple[int, int, bool, bool]] = []

    def _cb(idx: int, total: int, start: bool = False, end: bool = False) -> None:
        callback_events.append((idx, total, start, end))

    def _upload_cb(
        request: web.Request, body: bytes, *_args: Any
    ) -> web.StreamResponse:
        assert request.headers.get("Content-Length") == str(len(body))
        assert body.startswith(b"content1=")
        uploaded_payloads.append(len(body))
        return web.Response(status=200, text=f"size={len(body)}")

    mock_http_server.add(
        "GET", "/speedtest/latency.txt", body="test=test\n", repeat=True
    )
    mock_http_server.add(
        "GET",
        re.compile(r"^/speedtest/random\d+x\d+\.jpg$"),
        body=b"X" * 65536,
        repeat=True,
    )
    mock_http_server.add(
        "POST", "/speedtest/upload.php", callback=_upload_cb, repeat=True
    )

    async with create_session() as session:
        dl = await run_http_transfer(
            session,
            server,
            direction="download",
            config=config,
            duration=0.15,
            threads=2,
            callback=_cb,
            measure_loaded_ping=True,
        )
        assert dl.protocol == "http"
        assert dl.total_bytes > 0
        assert dl.bps > 0.0
        assert dl.loaded_ping_ms is not None
        end_final = [ev for ev in callback_events if ev[3] and ev[0] + 1 == ev[1]]
        assert len(end_final) == 1

        ul = await run_http_transfer(
            session,
            server,
            direction="upload",
            config=config,
            duration=0.15,
            threads=2,
            measure_loaded_ping=True,
        )
        assert ul.protocol == "http"
        assert ul.total_bytes > 0
        assert ul.loaded_ping_ms is not None
        assert len(uploaded_payloads) >= 2
        assert all(sz == 32768 for sz in uploaded_payloads)

    # HTTP 500 on download fails with SpeedtestTransferError
    mock_http_server.clear()
    mock_http_server.add(
        "GET", re.compile(r"^/speedtest/random\d+x\d+\.jpg$"), status=500, repeat=True
    )
    async with create_session() as session:
        with pytest.raises(SpeedtestTransferError, match="All HTTP download"):
            await run_http_transfer(
                session,
                server,
                direction="download",
                config=config,
                duration=0.1,
                threads=1,
                measure_loaded_ping=False,
            )

    # HTTP 403 on upload MUST roll back bytes and raise SpeedtestTransferError!
    mock_http_server.clear()
    mock_http_server.add("POST", "/speedtest/upload.php", status=403, repeat=True)
    async with create_session() as session:
        with pytest.raises(SpeedtestTransferError, match="HTTP 403"):
            await run_http_transfer(
                session,
                server,
                direction="upload",
                config=config,
                duration=0.1,
                threads=1,
                measure_loaded_ping=False,
            )

    # 0-byte empty download body (with HTTP 200) raises 0-bytes SpeedtestTransferError
    mock_http_server.clear()
    mock_http_server.add(
        "GET", re.compile(r"^/speedtest/random\d+x\d+\.jpg$"), body=b"", repeat=True
    )
    async with create_session() as session:
        with pytest.raises(SpeedtestTransferError, match="0 bytes"):
            await run_http_transfer(
                session,
                server,
                direction="download",
                config=config,
                duration=0.08,
                threads=1,
                measure_loaded_ping=False,
            )


async def test_resolve_mini_server_and_share_results(
    mock_http_server: MockSpeedtestHTTPServer,
) -> None:
    """Test Speedtest Mini (including scheme-less & query URLs) and share endpoint."""
    base = mock_http_server.base_url
    host_port = f"127.0.0.1:{mock_http_server.port}"

    mock_http_server.add(
        "GET",
        "/mini1",
        body='<script>var config = { upload_extension: "jsp" };</script>',
    )
    # Scheme-less IP:port (matches legacy --mini 172.18.66.1 usage)
    mock_http_server.add(
        "GET",
        "/",
        body='<script>var config = { upload_extension: "php" };</script>',
    )
    mock_http_server.add("GET", "/mini2/speedtest", body="<html>no ext</html>")
    mock_http_server.add("GET", "/mini2/speedtest/speedtest/upload.php", status=404)
    mock_http_server.add(
        "GET", "/mini2/speedtest/speedtest/upload.asp", status=200, body="size=500"
    )
    mock_http_server.add("GET", "/bad", status=500)
    mock_http_server.add("GET", "/invalid", body="<html>nothing</html>")
    mock_http_server.add(
        "GET", re.compile(r"^/invalid/speedtest/upload\."), status=404, repeat=True
    )

    async with create_session() as session:
        m1 = await resolve_mini_server(session, f"{base}/mini1")
        assert m1[0]["url"] == f"{base}/mini1/speedtest/upload.jsp"

        # Scheme-less host:port must default to http:// without stripping port/octets
        m_schemeless = await resolve_mini_server(session, host_port)
        assert m_schemeless[0]["url"] == f"http://{host_port}/speedtest/upload.php"

        # File path + query string strips filename and query cleanly
        m2 = await resolve_mini_server(
            session, f"{base}/mini2/speedtest/index.html?foo=1.2"
        )
        assert m2[0]["url"] == f"{base}/mini2/speedtest/speedtest/upload.asp"

        with pytest.raises(SpeedtestMiniConnectFailure, match="Failed to connect"):
            await resolve_mini_server(session, f"{base}/bad")

        with pytest.raises(InvalidSpeedtestMiniServer, match="Invalid Speedtest"):
            await resolve_mini_server(session, f"{base}/invalid")

        with pytest.raises(InvalidSpeedtestMiniServer, match="Invalid Speedtest"):
            await resolve_mini_server(session, "   ")

        with pytest.raises(InvalidSpeedtestMiniServer, match="Invalid Speedtest"):
            await resolve_mini_server(session, "http://")

    results = SpeedtestResults(
        download=100_000_000.0,
        upload=50_000_000.0,
        ping=12.5,
        server={"id": "1"},
        protocol="tcp",
    )
    mock_http_server.clear()
    mock_http_server.add("POST", "/api/api.php", body="resultid=123456789&date=2026")
    mock_http_server.add("POST", "/api/api.php", status=500)
    mock_http_server.add("POST", "/api/api.php", body="missing=id")
    mock_http_server.add("POST", "/api/api.php", drop=True)

    async with create_session() as session:
        url = await share_results(session, results, secure=True)
        assert url == "https://www.speedtest.net/result/123456789.png"

        with pytest.raises(ShareResultsSubmitFailure, match="Could not submit"):
            await share_results(session, results, secure=True)

        with pytest.raises(ShareResultsSubmitFailure, match="Could not submit"):
            await share_results(session, results, secure=True)

        with pytest.raises(ShareResultsConnectFailure):
            await share_results(session, results, secure=True)


async def test_http_transport_edge_branches(
    mock_http_server: MockSpeedtestHTTPServer,
) -> None:
    """Cover edge cases in normalization, config ratios, upload generator, and JSON."""
    assert _normalize_server({"id": "not-int"}, (0.0, 0.0)) is None
    parsed = _normalize_server(
        {
            "id": "10",
            "lat": "0.0",
            "lon": "0.0",
            "url": "http://edge.example.com:8080/u",
        },
        (0.0, 0.0),
    )
    assert parsed is not None
    assert parsed[1]["host"] == "edge.example.com:8080"

    # Tiny upload body <= len('content1='), full zero-copy chunk, and cancelled
    tiny_chunks = [
        c async for c in _upload_body_generator(4, 9e18, lambda _: None, lambda: False)
    ]
    assert tiny_chunks == [b"cont"]

    full_chunks = [
        c
        async for c in _upload_body_generator(
            http_mod.CHUNK_SIZE + 9, 9e18, lambda _: None, lambda: False
        )
    ]
    assert full_chunks[1] is http_mod._UPLOAD_BYTES

    with pytest.raises(SpeedtestUploadTimeout):
        _ = [
            c
            async for c in _upload_body_generator(
                1024, 9e18, lambda _: None, lambda: True
            )
        ]

    # Config with ratio > len(_UPLOAD_SIZES) and missing attribute (KeyError)
    mock_http_server.add(
        "GET",
        "/speedtest-config.php",
        body=(
            "<settings><server-config threadcount='4' ignoreids='' />"
            "<download testlength='10' threadsperurl='4' />"
            "<upload testlength='10' ratio='99' maxchunkcount='6' threads='2' />"
            "<client lat='1.0' lon='2.0' /></settings>"
        ),
    )
    mock_http_server.add(
        "GET",
        "/speedtest-config.php",
        body=(
            "<settings><server-config threadcount='4' />"
            "<download testlength='10' threadsperurl='4' />"
            "<upload testlength='10' ratio='1' maxchunkcount='6' threads='2' />"
            "<client lat='1.0' lon='2.0' /></settings>"
        ),
    )
    # Non-list JSON server response -> XML fallback
    mock_http_server.add("GET", "/api/js/servers", json_body={"error": "not a list"})
    mock_http_server.add(
        "GET", "/speedtest-servers-static.php", body=SAMPLE_SERVERS_XML
    )
    # Non-dict & invalid items inside JSON list
    mock_http_server.add(
        "GET",
        "/api/js/servers",
        json_body=["not-a-dict", {"id": "bad"}, SAMPLE_SERVERS_JSON[0]],
    )

    async with create_session() as session:
        cfg, _ = await fetch_config(session)
        assert len(cfg["sizes"]["upload"]) == 1

        with pytest.raises(SpeedtestConfigError, match="attributes"):
            await fetch_config(session)

        s1 = await fetch_servers(session, config=cfg, lat_lon=(0.0, 0.0))
        assert len(s1) > 0

        s2 = await fetch_servers(session, config=cfg, lat_lon=(0.0, 0.0))
        assert len(s2) == 1


async def test_fast_tcp_connector_release_aborts_ssl_and_cancels_drain_waiter() -> None:
    """Abort discarded SSL transports and cancel pending _drain_waiter futures."""
    connector = _FastTCPConnector()
    loop = asyncio.get_running_loop()
    try:
        with patch.object(aiohttp.TCPConnector, "_release") as super_release:
            # 1. should_close=True, is_ssl=True -> cancel waiter & abort transport
            ssl_waiter: asyncio.Future[None] = loop.create_future()
            ssl_transport = Mock()
            ssl_key = SimpleNamespace(is_ssl=True)
            ssl_proto = SimpleNamespace(
                should_close=False,
                _drain_waiter=ssl_waiter,
                transport=ssl_transport,
            )
            connector._release(ssl_key, ssl_proto, should_close=True)  # type: ignore[arg-type]
            assert ssl_waiter.cancelled()
            ssl_transport.abort.assert_called_once()
            super_release.assert_called_with(ssl_key, ssl_proto, should_close=True)

            # 2. should_close=False, protocol.should_close=False -> untouched
            keep_waiter: asyncio.Future[None] = loop.create_future()
            keep_transport = Mock()
            keep_key = SimpleNamespace(is_ssl=True)
            keep_proto = SimpleNamespace(
                should_close=False,
                _drain_waiter=keep_waiter,
                transport=keep_transport,
            )
            connector._release(keep_key, keep_proto, should_close=False)  # type: ignore[arg-type]
            assert not keep_waiter.cancelled()
            keep_transport.abort.assert_not_called()
            keep_waiter.cancel()

            # 3. is_ssl=False, should_close=True -> cancel waiter, do NOT abort
            plain_waiter: asyncio.Future[None] = loop.create_future()
            plain_transport = Mock()
            plain_key = SimpleNamespace(is_ssl=False)
            plain_proto = SimpleNamespace(
                should_close=False,
                _drain_waiter=plain_waiter,
                transport=plain_transport,
            )
            connector._release(plain_key, plain_proto, should_close=True)  # type: ignore[arg-type]
            assert plain_waiter.cancelled()
            plain_transport.abort.assert_not_called()
    finally:
        await connector.close()


async def test_http_upload_rollback_on_drop_timeout_and_dynamic_scaling(
    mock_http_server: MockSpeedtestHTTPServer,
) -> None:
    """Roll back upload bytes on dropped/timed-out requests and scale streams."""
    server = {
        "url": f"{mock_http_server.base_url}/speedtest/upload.php",
        "https_functional": 0,
    }
    config: dict[str, Any] = {
        "sizes": {"download": [350], "upload": [32768]},
        "threads": {"download": 2, "upload": 2},
    }

    # 1. Dropped upload connection rolls back req_sent -> SpeedtestTransferError
    mock_http_server.add("POST", "/speedtest/upload.php", drop=True, repeat=True)
    async with create_session() as session:
        with pytest.raises(SpeedtestTransferError, match="All HTTP upload"):
            await run_http_transfer(
                session,
                server,
                direction="upload",
                config=config,
                duration=0.2,
                threads=1,
                measure_loaded_ping=False,
            )

    # 2. Mid-test upload TimeoutError (before deadline) rolls back req_sent
    async def _slow_upload(*_args: Any) -> web.StreamResponse:
        await asyncio.sleep(0.3)
        return web.Response(status=200, text="size=32768")

    mock_http_server.clear()
    mock_http_server.add(
        "POST", "/speedtest/upload.php", callback=_slow_upload, repeat=True
    )
    async with create_session() as session:
        with pytest.raises(SpeedtestTransferError, match="All HTTP upload"):
            await run_http_transfer(
                session,
                server,
                direction="upload",
                config=config,
                duration=0.4,
                request_timeout=0.05,
                threads=1,
                measure_loaded_ping=False,
            )

    # 3. Dynamic HTTP stream scaling (threads=None) fires single final end event
    mock_http_server.clear()
    mock_http_server.add(
        "GET",
        re.compile(r"^/speedtest/random\d+x\d+\.jpg$"),
        body=b"Y" * 131_072,
        repeat=True,
    )
    events: list[tuple[int, int, bool, bool]] = []

    def _cb(idx: int, total: int, start: bool = False, end: bool = False) -> None:
        events.append((idx, total, start, end))

    async with create_session() as session:
        dl = await run_http_transfer(
            session,
            server,
            direction="download",
            config=config,
            duration=0.25,
            threads=None,
            callback=_cb,
            measure_loaded_ping=False,
        )
        assert dl.total_bytes > 0
        assert dl.bps > 0.0
        assert len([ev for ev in events if ev[3] and ev[0] + 1 == ev[1]]) == 1


async def test_http_loaded_ping_loop_error_non_200_and_cancel(
    mock_http_server: MockSpeedtestHTTPServer,
) -> None:
    """Cover error, non-200, and CancelledError exits in _http_loaded_ping_loop."""
    base_url = f"{mock_http_server.base_url}/speedtest"

    mock_http_server.add("GET", "/speedtest/latency.txt", drop=True)
    mock_http_server.add("GET", "/speedtest/latency.txt", status=503)
    mock_http_server.add(
        "GET", "/speedtest/latency.txt", body="test=test\n", repeat=True
    )

    async with create_session() as session:
        assert (
            await _http_loaded_ping_loop(
                session,
                base_url,
                request_timeout=1.0,
                deadline=time.monotonic() + 1.0,
                is_cancelled=lambda: False,
            )
            is None
        )
        assert (
            await _http_loaded_ping_loop(
                session,
                base_url,
                request_timeout=1.0,
                deadline=time.monotonic() + 1.0,
                is_cancelled=lambda: False,
            )
            is None
        )

        # Cancel mid-sleep after capturing at least one valid sample
        task = asyncio.create_task(
            _http_loaded_ping_loop(
                session,
                base_url,
                request_timeout=1.0,
                deadline=time.monotonic() + 5.0,
                is_cancelled=lambda: False,
            )
        )
        await asyncio.sleep(0.05)
        task.cancel()
        loaded_ms = await task
        assert loaded_ms is not None
        assert loaded_ms >= 0.0
