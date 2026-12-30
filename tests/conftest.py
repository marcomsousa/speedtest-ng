"""Shared fixtures and loopback mock TCP/HTTP servers for offline tests."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pytest
from aiohttp import web

from speedtest_ng.transport import http as http_transport

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Coroutine, Iterator

SAMPLE_CONFIG_XML = """<?xml version="1.0" encoding="UTF-8"?>
<settings>
<client ip="203.0.113.10" lat="41.3874" lon="2.1686" isp="FiberTest ISP" country="ES" />
<server-config threadcount="4" ignoreids="999" notonmap="" />
<times dl1="5000000" dl2="35000000" dl3="800000000"
       ul1="1000000" ul2="32000000" ul3="35000000" />
<download testlength="1" initialtest="250K" mintestsize="250K" threadsperurl="2" />
<upload testlength="1" ratio="5" initialtest="0" mintestsize="32K" threads="2"
        maxchunksize="512K" maxchunkcount="6" threadsperurl="4" />
</settings>
"""

SAMPLE_SERVERS_JSON: list[dict[str, Any]] = [
    {
        "url": "http://127.0.0.1:8080/speedtest/upload.php",
        "lat": "41.3900",
        "lon": "2.1700",
        "distance": 1,
        "name": "Barcelona",
        "country": "Spain",
        "cc": "ES",
        "sponsor": "Sponsor One",
        "id": "1",
        "preferred": 0,
        "isp_id": "100",
        "https_functional": 1,
        "host": "127.0.0.1:8080",
    },
    {
        "url": "http://127.0.0.1:8081/speedtest/upload.php",
        "lat": "41.5000",
        "lon": "2.2000",
        "distance": 15,
        "name": "Girona",
        "country": "Spain",
        "cc": "ES",
        "sponsor": "Sponsor Two",
        "id": "2",
        "preferred": 0,
        "isp_id": "200",
        "https_functional": 0,
        "host": "127.0.0.1:8081",
    },
    {
        "url": "http://ignored.example.com:8080/speedtest/upload.php",
        "lat": "41.4000",
        "lon": "2.1800",
        "distance": 2,
        "name": "Ignored",
        "country": "Spain",
        "cc": "ES",
        "sponsor": "Ignored Sponsor",
        "id": "999",
        "https_functional": 1,
        "host": "ignored.example.com:8080",
    },
]

SAMPLE_SERVERS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<settings>
<servers>
<server url="http://xml-fallback.example.com:8080/speedtest/upload.php"
        lat="40.4168" lon="-3.7038" name="Madrid" country="Spain" cc="ES"
        sponsor="XML Fallback Sponsor" id="300"
        host="xml-fallback.example.com:8080" />
<server url="http://127.0.0.1:8080/speedtest/upload.php"
        lat="41.3900" lon="2.1700" name="Barcelona" country="Spain" cc="ES"
        sponsor="Sponsor One" id="1" host="127.0.0.1:8080" />
</servers>
</settings>
"""

_HOST_PREFIX_RE = re.compile(
    r"^/__host__/(?P<scheme>https?)/(?P<host>[^/]+)(?P<path>/.*)$"
)


class _LoopThread:
    """Dedicated background event loop thread for loopback mock servers."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._thread.start()

    def run(self, coro: Coroutine[Any, Any, Any]) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout=10.0)

    def close(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(timeout=10.0)
        self.loop.close()


@dataclass
class RecordedHTTPRequest:
    """Metadata captured for each request handled by ``MockSpeedtestHTTPServer``."""

    method: str
    scheme: str
    host: str
    path: str
    query_string: str
    headers: dict[str, str]
    body_length: int


@dataclass
class _RouteRule:
    method: str
    path_pattern: str | re.Pattern[str]
    status: int = 200
    body: bytes | str = b""
    content_type: str = "text/plain"
    headers: dict[str, str] = field(default_factory=dict)
    repeat: bool = False
    drop: bool = False
    scheme: str | None = None
    host: str | None = None
    callback: (
        Callable[
            [web.Request, bytes, str, str, str],
            web.StreamResponse | Awaitable[web.StreamResponse],
        ]
        | None
    ) = None

    def matches(self, method: str, scheme: str, host: str, path: str) -> bool:
        if self.method != "*" and self.method != method:
            return False
        if self.scheme is not None and self.scheme != scheme:
            return False
        if self.host is not None and self.host != host:
            return False
        if isinstance(self.path_pattern, re.Pattern):
            return self.path_pattern.search(path) is not None
        return path == self.path_pattern


@dataclass
class MockSpeedtestHTTPServer:
    """In-process ``aiohttp.web`` loopback server replacing ``aioresponses``."""

    rules: list[_RouteRule] = field(default_factory=list)
    requests: list[RecordedHTTPRequest] = field(default_factory=list)
    _runner: web.AppRunner | None = field(default=None, init=False, repr=False)
    _site: web.TCPSite | None = field(default=None, init=False, repr=False)
    _loop_thread: _LoopThread | None = field(default=None, init=False, repr=False)
    port: int = field(default=0, init=False)

    @property
    def base_url(self) -> str:
        """Return ``http://127.0.0.1:<port>`` for this loopback server."""
        return f"http://127.0.0.1:{self.port}"

    def speedtest_url(
        self,
        path: str,
        *,
        secure: bool,
        host: str = http_transport.SPEEDTEST_HOST,
    ) -> str:
        """Build a loopback URL preserving logical scheme and host for routing."""
        scheme = "https" if secure else "http"
        return f"{self.base_url}/__host__/{scheme}/{host}{path}"

    def add(
        self,
        method: str,
        path: str | re.Pattern[str],
        *,
        status: int = 200,
        body: bytes | str = b"",
        json_body: Any | None = None,
        headers: dict[str, str] | None = None,
        repeat: bool = False,
        drop: bool = False,
        scheme: str | None = None,
        host: str | None = None,
        callback: (
            Callable[
                [web.Request, bytes, str, str, str],
                web.StreamResponse | Awaitable[web.StreamResponse],
            ]
            | None
        ) = None,
    ) -> None:
        """Register an ordered HTTP route rule (one-shot unless ``repeat=True``)."""
        payload = body
        content_type = "text/plain"
        if json_body is not None:
            payload = json.dumps(json_body).encode("utf-8")
            content_type = "application/json"
        self.rules.append(
            _RouteRule(
                method=method.upper(),
                path_pattern=path,
                status=status,
                body=payload,
                content_type=content_type,
                headers=dict(headers or {}),
                repeat=repeat,
                drop=drop,
                scheme=scheme,
                host=host,
                callback=callback,
            )
        )

    def clear(self) -> None:
        """Clear all registered route rules and recorded requests."""
        self.rules.clear()
        self.requests.clear()

    async def start(self) -> None:
        """Bind the ``aiohttp.web`` server on an ephemeral loopback port."""
        app = web.Application(client_max_size=64 * 1024 * 1024)
        app.router.add_route("*", "/{tail:.*}", self._handle)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, host="127.0.0.1", port=0)
        await site.start()
        self._runner = runner
        self._site = site
        server = site._server
        assert isinstance(server, asyncio.Server)
        assert server.sockets
        self.port = int(server.sockets[0].getsockname()[1])

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        raw_path = request.path
        match = _HOST_PREFIX_RE.match(raw_path)
        if match:
            logical_scheme = match.group("scheme")
            logical_host = match.group("host")
            logical_path = match.group("path")
        else:
            logical_scheme = request.scheme
            logical_host = request.host
            logical_path = raw_path

        matched_rule: _RouteRule | None = None
        for idx, rule in enumerate(self.rules):
            if rule.matches(request.method, logical_scheme, logical_host, logical_path):
                matched_rule = rule
                if not rule.repeat:
                    self.rules.pop(idx)
                break

        if matched_rule is None:
            return web.Response(
                status=404,
                text=f"No mock route for {request.method} {logical_scheme}://{logical_host}{logical_path}",
            )

        if matched_rule.drop:
            # Send headers promising a body then close transport so aiohttp
            # raises ClientPayloadError deterministically without keep-alive retry.
            resp = web.StreamResponse(
                status=200,
                headers={"Content-Length": "1024", "Connection": "close"},
            )
            await resp.prepare(request)
            if request.transport is not None:
                request.transport.close()
            return resp

        body_bytes = await request.read()
        self.requests.append(
            RecordedHTTPRequest(
                method=request.method,
                scheme=logical_scheme,
                host=logical_host,
                path=logical_path,
                query_string=request.query_string,
                headers=dict(request.headers),
                body_length=len(body_bytes),
            )
        )

        if matched_rule.callback is not None:
            result = matched_rule.callback(
                request,
                body_bytes,
                logical_scheme,
                logical_host,
                logical_path,
            )
            if isinstance(result, web.StreamResponse):
                return result
            return await result

        raw_body = (
            matched_rule.body.encode("utf-8")
            if isinstance(matched_rule.body, str)
            else matched_rule.body
        )
        return web.Response(
            status=matched_rule.status,
            body=raw_body,
            content_type=matched_rule.content_type,
            headers=matched_rule.headers,
        )

    async def _wait_idle(self) -> None:
        """Wait until all keep-alive / active HTTP connections have closed."""
        while True:
            await asyncio.sleep(0)
            runner = self._runner
            if runner is None or runner.server is None or not runner.server.connections:
                return
            await asyncio.sleep(0.005)

    def wait_idle(self, timeout: float = 5.0) -> None:
        """Block until the background HTTP server has no open client connections."""
        if self._loop_thread is not None:
            self._loop_thread.run(asyncio.wait_for(self._wait_idle(), timeout=timeout))

    async def stop(self) -> None:
        """Stop the HTTP server and drain all remaining request handler tasks."""
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None
        current = asyncio.current_task()
        pending = [t for t in asyncio.all_tasks() if t is not current and not t.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


@dataclass
class MockOoklaServer:
    """In-process loopback OoklaServer simulator for deterministic TCP tests."""

    handshake_banner: bytes = b"HELLO 2.11 (2.11.7) test\n"
    ping_drop_indices: set[int] = field(default_factory=set)
    ping_bad_indices: set[int] = field(default_factory=set)
    ping_eof_indices: set[int] = field(default_factory=set)
    ping_delayed_indices: dict[int, float] = field(default_factory=dict)
    ping_delay: float = 0.0
    download_eof_immediately: bool = False
    download_chunk_limit: int | None = None
    close_on_upload: bool = False
    upload_ack: bool = True
    commands: list[str] = field(default_factory=list)
    recorded_uploads: list[int] = field(default_factory=list)
    _server: asyncio.Server | None = field(default=None, init=False)
    _tasks: set[asyncio.Task[None]] = field(default_factory=set, init=False)
    _writers: set[asyncio.StreamWriter] = field(default_factory=set, init=False)
    _loop_thread: _LoopThread | None = field(default=None, init=False, repr=False)
    port: int = field(default=0, init=False)

    async def start(self) -> None:
        """Bind loopback server on an ephemeral port."""
        self._server = await asyncio.start_server(
            self._handle_client,
            host="127.0.0.1",
            port=0,
        )
        sock = self._server.sockets[0]
        self.port = int(sock.getsockname()[1])

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        self._writers.add(writer)
        ping_index = 0
        payload_chunk = b"D" * 65536
        try:
            while True:
                raw_line = await reader.readline()
                if not raw_line:
                    break
                text = raw_line.decode("ascii", errors="replace").strip()
                self.commands.append(text)
                if text == "HI":
                    if self.handshake_banner:
                        writer.write(self.handshake_banner)
                        await writer.drain()
                    else:
                        break
                elif text.startswith("PING "):
                    idx = ping_index
                    ping_index += 1
                    delay = self.ping_delayed_indices.get(idx, self.ping_delay)
                    if delay > 0.0:
                        await asyncio.sleep(delay)
                    if idx in self.ping_eof_indices:
                        break
                    if idx in self.ping_drop_indices:
                        continue
                    if idx in self.ping_bad_indices:
                        writer.write(b"ERR\n")
                        await writer.drain()
                        continue
                    stamp = text.split(" ", 1)[1]
                    writer.write(f"PONG {stamp}\n".encode("ascii"))
                    await writer.drain()
                elif text.startswith("DOWNLOAD "):
                    if self.download_eof_immediately:
                        break
                    requested = int(text.split(" ", 1)[1])
                    if self.download_chunk_limit is not None:
                        requested = min(requested, self.download_chunk_limit)
                    remaining = requested
                    while remaining > 0:
                        n = min(len(payload_chunk), remaining)
                        writer.write(payload_chunk[:n])
                        await writer.drain()
                        remaining -= n
                elif text.startswith("UPLOAD "):
                    if self.close_on_upload:
                        break
                    parts = text.split()
                    total_bytes = int(parts[1])
                    remaining = total_bytes - len(raw_line)
                    while remaining > 0:
                        chunk = await reader.read(min(65536, remaining))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                    if remaining == 0 and self.upload_ack:
                        self.recorded_uploads.append(total_bytes)
                        writer.write(f"OK {total_bytes} 1700000000\n".encode("ascii"))
                        await writer.drain()
                elif text == "QUIT":
                    break
        except (OSError, ConnectionError, asyncio.CancelledError):
            pass
        finally:
            self._writers.discard(writer)
            if task is not None:
                self._tasks.discard(task)
            with contextlib.suppress(OSError, RuntimeError):
                writer.close()
                await writer.wait_closed()

    async def _wait_idle(self) -> None:
        """Wait on the server loop until all accepted client handlers exit."""
        while True:
            # Yield a turn so newly accepted or closing transports settle.
            await asyncio.sleep(0)
            if not self._tasks and not self._writers:
                return
            tasks = tuple(self._tasks)
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            else:
                await asyncio.sleep(0.005)

    def wait_idle(self, timeout: float = 5.0) -> None:
        """Block until the background mock server has closed all client sockets."""
        if self._loop_thread is not None:
            self._loop_thread.run(asyncio.wait_for(self._wait_idle(), timeout=timeout))

    async def stop(self) -> None:
        """Close all active client writers, tasks, and listening server."""
        if self._server is not None:
            self._server.close()
        for writer in list(self._writers):
            with contextlib.suppress(OSError, RuntimeError):
                writer.close()
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._server is not None:
            await self._server.wait_closed()
            self._server = None


@pytest.fixture
def sample_config_xml() -> str:
    """Return representative speedtest-config.php XML payload."""
    return SAMPLE_CONFIG_XML


@pytest.fixture
def sample_servers_json() -> list[dict[str, Any]]:
    """Return representative /api/js/servers JSON payload."""
    return [dict(item) for item in SAMPLE_SERVERS_JSON]


@pytest.fixture
def sample_servers_xml() -> str:
    """Return representative speedtest-servers-static.php XML payload."""
    return SAMPLE_SERVERS_XML


@pytest.fixture
def mock_ookla_server() -> Iterator[MockOoklaServer]:
    """Start and tear down an in-process loopback OoklaServer on its own thread."""
    loop_thread = _LoopThread()
    server = MockOoklaServer()
    server._loop_thread = loop_thread
    loop_thread.run(server.start())
    try:
        yield server
    finally:
        loop_thread.run(server.stop())
        loop_thread.close()


@pytest.fixture
def mock_http_server(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[MockSpeedtestHTTPServer]:
    """Start a real loopback ``aiohttp.web`` server and route speedtest URLs to it."""
    loop_thread = _LoopThread()
    server = MockSpeedtestHTTPServer()
    server._loop_thread = loop_thread
    loop_thread.run(server.start())
    monkeypatch.setattr(http_transport, "speedtest_url", server.speedtest_url)
    try:
        yield server
    finally:
        loop_thread.run(server.stop())
        loop_thread.close()
