"""Async HTTP/HTTPS fallback transport and Speedtest.net server discovery."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import posixpath
import re
import time
import xml.etree.ElementTree as ET
from hashlib import md5
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import parse_qs, urlsplit, urlunsplit

import aiohttp

from ..exceptions import (
    ConfigRetrievalError,
    InvalidServerIDType,
    InvalidSpeedtestMiniServer,
    NoMatchedServers,
    ServersRetrievalError,
    ShareResultsConnectFailure,
    ShareResultsSubmitFailure,
    SpeedtestConfigError,
    SpeedtestMiniConnectFailure,
    SpeedtestServersError,
    SpeedtestTransferError,
    SpeedtestUploadTimeout,
)
from ..metrics import (
    TransferProgress,
    TransferResult,
    compute_latency_stats,
    desired_stream_count,
    estimate_bandwidth_bps,
)
from ..models import address_family_for_source, build_user_agent, distance

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Mapping, Sequence

    from aiohttp.client_proto import ResponseHandler
    from aiohttp.client_reqrep import ConnectionKey

    from ..models import SpeedtestResults

_LOGGER = logging.getLogger("speedtest.transport.http")

CHUNK_SIZE = 262_144  # 256 KiB
_UPLOAD_BYTES = b"0" * CHUNK_SIZE
_MAX_METADATA_BYTES = 10 * 1024 * 1024  # 10 MiB cap for config/server lists
_MAX_MINI_BYTES = 2 * 1024 * 1024  # 2 MiB cap for Speedtest Mini probes
_MAX_SHARE_BYTES = 1 * 1024 * 1024  # 1 MiB cap for share API response
_UPLOAD_SIZES = (32_768, 65_536, 131_072, 262_144, 524_288, 1_048_576, 7_340_032)
_DOWNLOAD_SIZES = (350, 500, 750, 1000, 1500, 2000, 2500, 3000, 3500, 4000)


async def _read_limited(resp: aiohttp.ClientResponse, max_bytes: int) -> bytes:
    """Read an HTTP body up to ``max_bytes``, raising ValueError on overflow."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in resp.content.iter_chunked(65_536):
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(f"Response body exceeded limit of {max_bytes} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


class _FastTCPConnector(aiohttp.TCPConnector):
    """TCPConnector that aborts discarded SSL transports immediately.

    Breaking out of streaming HTTPS downloads/uploads releases connections
    with ``should_close=True``. Standard ``TCPConnector._release()`` relies
    on asynchronous TLS shutdown, which leaves ``_SelectorSocketTransport``
    open when ``asyncio.run()`` exits in the synchronous ``Speedtest``
    facade (emitting ``ResourceWarning`` / leaking sockets).
    """

    def _release(
        self,
        key: ConnectionKey,
        protocol: ResponseHandler,
        *,
        should_close: bool = False,
    ) -> None:
        if not self._closed and (
            self._force_close or should_close or protocol.should_close
        ):
            drain_waiter = getattr(protocol, "_drain_waiter", None)
            if isinstance(drain_waiter, asyncio.Future) and not drain_waiter.done():
                drain_waiter.cancel()
            if key.is_ssl and protocol.transport is not None:
                protocol.transport.abort()
        super()._release(key, protocol, should_close=should_close)


def create_session(
    *,
    timeout: float = 10.0,
    source_address: str | None = None,
    user_agent: str | None = None,
) -> aiohttp.ClientSession:
    """Create an ``aiohttp.ClientSession`` with pooling and optional source IP."""
    local_addr = (source_address, 0) if source_address else None
    connector = _FastTCPConnector(
        limit=32,
        limit_per_host=20,
        family=address_family_for_source(source_address),
        local_addr=local_addr,
    )
    ua = user_agent or build_user_agent()
    return aiohttp.ClientSession(
        connector=connector,
        timeout=aiohttp.ClientTimeout(total=timeout),
        headers={"User-Agent": ua},
        trust_env=True,
    )


SPEEDTEST_HOST = "www.speedtest.net"
LEGACY_SPEEDTEST_HOST = "c.speedtest.net"


def _scheme(secure: bool) -> str:
    return "https" if secure else "http"


def speedtest_url(path: str, *, secure: bool, host: str = SPEEDTEST_HOST) -> str:
    """Build an absolute speedtest.net endpoint URL.

    Centralizing endpoint construction keeps every request honoring ``secure``
    and gives the offline test-suite a single seam to redirect to loopback.
    """
    return f"{_scheme(secure)}://{host}{path}"


def _server_base_url(url: str) -> str:
    parsed = urlsplit(url)
    parent = posixpath.dirname(parsed.path).rstrip("/")
    return urlunsplit((parsed.scheme, parsed.netloc, parent, "", ""))


def resolve_server_url(server: Mapping[str, Any], *, secure: bool) -> str:
    """Normalize a server URL and upgrade HTTP -> HTTPS when supported.

    Servers returned by XML fallback do not include an ``https_functional``
    attribute; upgrade those when ``secure=True`` and only stay on plain HTTP
    when ``https_functional`` is explicitly falsy (e.g. ``0`` or ``False``).
    """
    raw_url = str(server.get("url", "")).strip()
    if raw_url.startswith("://"):
        return f"{_scheme(secure)}{raw_url}"
    https_functional = server.get("https_functional")
    can_upgrade = https_functional is None or bool(https_functional)
    if secure and raw_url.startswith("http://") and can_upgrade:
        return f"https://{raw_url.removeprefix('http://')}"
    return raw_url


def _parse_server_id_list(values: Sequence[int | str | None] | None) -> set[int]:
    """Validate and parse server IDs into a set of ints.

    ``None`` is permitted in the static type signature for Home Assistant Core
    ``mypy`` compatibility (e.g. ``servers=[options.get(CONF_SERVER_ID)]``),
    and raises ``InvalidServerIDType`` if passed at runtime.
    """
    if not values:
        return set()
    parsed: set[int] = set()
    for val in values:
        if isinstance(val, bool) or not isinstance(val, (int, str)):
            raise InvalidServerIDType(f"{val} is an invalid server type, must be int")
        try:
            parsed.add(int(val))
        except ValueError as err:
            raise InvalidServerIDType(
                f"{val} is an invalid server type, must be int"
            ) from err
    return parsed


def _normalize_server(
    raw: Mapping[str, Any],
    origin: tuple[float, float],
) -> tuple[int, dict[str, Any]] | None:
    try:
        server_id = int(raw["id"])
        lat = float(raw["lat"])
        lon = float(raw["lon"])
    except (KeyError, TypeError, ValueError):
        return None

    url = str(raw.get("url", ""))
    host = str(raw.get("host", ""))
    if not host and url:
        host = urlsplit(url).netloc

    normalized: dict[str, Any] = dict(raw)
    normalized.update(
        {
            "id": str(server_id),
            "url": url,
            "lat": str(raw["lat"]),
            "lon": str(raw["lon"]),
            "name": str(raw.get("name", "")),
            "country": str(raw.get("country", "")),
            "cc": str(raw.get("cc", "")),
            "sponsor": str(raw.get("sponsor", "")),
            "host": host,
            "d": distance(origin, (lat, lon)),
        }
    )
    return server_id, normalized


async def fetch_config(
    session: aiohttp.ClientSession,
    *,
    secure: bool = True,
    request_timeout: float = 10.0,
) -> tuple[dict[str, Any], tuple[float, float]]:
    """Fetch and parse ``speedtest-config.php`` XML."""
    stamp = int(time.time() * 1000)
    url = speedtest_url(f"/speedtest-config.php?x={stamp}", secure=secure)

    try:
        async with (
            asyncio.timeout(request_timeout),
            session.get(url, headers={"Cache-Control": "no-cache"}) as resp,
        ):
            if resp.status != 200:
                raise ConfigRetrievalError(
                    f"HTTP {resp.status} retrieving speedtest configuration"
                )
            payload = await _read_limited(resp, _MAX_METADATA_BYTES)
    except ConfigRetrievalError:
        raise
    except (aiohttp.ClientError, TimeoutError, OSError, ValueError) as err:
        raise ConfigRetrievalError(err) from err

    try:
        # Python 3.11+ ships expat with external entity resolution disabled
        # and billion-laughs limits enabled, and payload size is bounded above.
        root = ET.fromstring(payload)  # noqa: S314
    except ET.ParseError as err:
        raise SpeedtestConfigError(
            f"Malformed speedtest.net configuration: {err}"
        ) from err

    server_cfg_el = root.find("server-config")
    download_el = root.find("download")
    upload_el = root.find("upload")
    client_el = root.find("client")
    if (
        server_cfg_el is None
        or download_el is None
        or upload_el is None
        or client_el is None
    ):
        raise SpeedtestConfigError(
            "Malformed speedtest.net configuration: missing required XML elements"
        )

    server_config = server_cfg_el.attrib
    download = download_el.attrib
    upload = upload_el.attrib
    client = dict(client_el.attrib)

    try:
        ignore_servers = [int(i) for i in server_config["ignoreids"].split(",") if i]
        ratio = int(upload["ratio"])
        upload_max = int(upload["maxchunkcount"])
        up_slice = list(_UPLOAD_SIZES[max(0, ratio - 1) :])
        if not up_slice:
            up_slice = [_UPLOAD_SIZES[-1]]
        upload_count = math.ceil(upload_max / len(up_slice))
        threads_ul = int(upload["threads"])
        threads_dl = int(server_config["threadcount"]) * 2
        counts = {
            "upload": upload_count,
            "download": int(download["threadsperurl"]),
        }
        threads = {
            "upload": threads_ul,
            "download": threads_dl,
        }
        length = {
            "upload": int(upload["testlength"]),
            "download": int(download["testlength"]),
        }
    except (KeyError, ValueError, ZeroDivisionError) as err:
        raise SpeedtestConfigError(
            f"Malformed speedtest.net configuration attributes: {err}"
        ) from err

    try:
        lat_lon = (float(client["lat"]), float(client["lon"]))
    except (KeyError, ValueError) as err:
        raise SpeedtestConfigError(
            f"Unknown location: lat={client.get('lat')!r} lon={client.get('lon')!r}"
        ) from err

    config: dict[str, Any] = {
        "client": client,
        "ignore_servers": ignore_servers,
        "sizes": {
            "upload": up_slice,
            "download": list(_DOWNLOAD_SIZES),
        },
        "counts": counts,
        "threads": threads,
        "length": length,
        "upload_max": upload_count * len(up_slice),
    }
    return config, lat_lon


async def _fetch_json_servers(
    session: aiohttp.ClientSession,
    *,
    secure: bool,
    request_timeout: float,
    origin: tuple[float, float],
) -> list[tuple[int, dict[str, Any]]]:
    query = (
        "engine=js&https_functional=true&limit=100" if secure else "engine=js&limit=100"
    )
    url = speedtest_url(f"/api/js/servers?{query}", secure=secure)
    async with (
        asyncio.timeout(request_timeout),
        session.get(url, headers={"Cache-Control": "no-cache"}) as resp,
    ):
        if resp.status != 200:
            raise ServersRetrievalError(
                f"HTTP {resp.status} retrieving JSON server list"
            )
        payload = await _read_limited(resp, _MAX_METADATA_BYTES)

    data = json.loads(payload)
    if not isinstance(data, list):
        raise SpeedtestServersError("Speedtest.net JSON server list must be a list")

    parsed: list[tuple[int, dict[str, Any]]] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        item = _normalize_server(entry, origin)
        if item is not None:
            parsed.append(item)
    return parsed


async def _fetch_xml_servers(
    session: aiohttp.ClientSession,
    *,
    url: str,
    request_timeout: float,
    origin: tuple[float, float],
) -> list[tuple[int, dict[str, Any]]]:
    async with (
        asyncio.timeout(request_timeout),
        session.get(url, headers={"Cache-Control": "no-cache"}) as resp,
    ):
        if resp.status != 200:
            raise ServersRetrievalError(
                f"HTTP {resp.status} retrieving XML server list from {url}"
            )
        payload = await _read_limited(resp, _MAX_METADATA_BYTES)

    try:
        # Payload size is bounded above and Python 3.11+ expat blocks XXE/bombs.
        root = ET.fromstring(payload)  # noqa: S314
    except ET.ParseError as err:
        raise SpeedtestServersError(
            f"Malformed speedtest.net server list: {err}"
        ) from err

    parsed: list[tuple[int, dict[str, Any]]] = []
    for elem in root.iter("server"):
        item = _normalize_server(elem.attrib, origin)
        if item is not None:
            parsed.append(item)
    return parsed


async def fetch_servers(
    session: aiohttp.ClientSession,
    *,
    config: Mapping[str, Any],
    lat_lon: tuple[float, float],
    secure: bool = True,
    request_timeout: float = 10.0,
    servers: Sequence[int | str | None] | None = None,
    exclude: Sequence[int | str | None] | None = None,
) -> dict[float, list[dict[str, Any]]]:
    """Retrieve and filter Speedtest.net servers (JSON primary + XML fallback)."""
    include_ids = _parse_server_id_list(servers)
    exclude_ids = _parse_server_id_list(exclude)
    ignore_ids = set(config.get("ignore_servers", ()))

    by_id: dict[int, dict[str, Any]] = {}
    errors: list[str] = []
    successful_fetches = 0

    try:
        json_items = await _fetch_json_servers(
            session,
            secure=secure,
            request_timeout=request_timeout,
            origin=lat_lon,
        )
        if json_items:
            successful_fetches += 1
            for server_id, entry in json_items:
                by_id.setdefault(server_id, entry)
    except (
        aiohttp.ClientError,
        TimeoutError,
        OSError,
        ValueError,
        ServersRetrievalError,
        SpeedtestServersError,
    ) as err:
        errors.append(str(err))
        _LOGGER.debug("Primary JSON server discovery failed: %s", err)

    missing_requested = bool(include_ids - by_id.keys())
    if not by_id or missing_requested:
        threads_dl = int(config.get("threads", {}).get("download", 8))
        stamp = int(time.time() * 1000)
        query = f"?threads={threads_dl}&x={stamp}"
        xml_urls = [
            speedtest_url(f"/speedtest-servers-static.php{query}", secure=secure),
            speedtest_url(f"/speedtest-servers.php{query}", secure=secure),
        ]
        if not secure:
            xml_urls.extend(
                [
                    speedtest_url(
                        f"/speedtest-servers-static.php{query}",
                        secure=False,
                        host=LEGACY_SPEEDTEST_HOST,
                    ),
                    speedtest_url(
                        f"/speedtest-servers.php{query}",
                        secure=False,
                        host=LEGACY_SPEEDTEST_HOST,
                    ),
                ]
            )

        for idx, xml_url in enumerate(xml_urls):
            try:
                xml_items = await _fetch_xml_servers(
                    session,
                    url=f"{xml_url}.{idx}",
                    request_timeout=request_timeout,
                    origin=lat_lon,
                )
            except (
                aiohttp.ClientError,
                TimeoutError,
                OSError,
                ValueError,
                ServersRetrievalError,
                SpeedtestServersError,
            ) as err:
                errors.append(str(err))
                _LOGGER.debug("XML server endpoint %s failed: %s", xml_url, err)
                continue

            if xml_items:
                successful_fetches += 1
                for server_id, entry in xml_items:
                    by_id.setdefault(server_id, entry)
                if not (include_ids - by_id.keys()):
                    break

    if successful_fetches == 0:
        raise ServersRetrievalError(
            "; ".join(errors) if errors else "Unable to retrieve server list"
        )

    grouped: dict[float, list[dict[str, Any]]] = {}
    for server_id, entry in by_id.items():
        if include_ids and server_id not in include_ids:
            continue
        if server_id in ignore_ids or server_id in exclude_ids:
            continue
        dist = float(entry["d"])
        grouped.setdefault(dist, []).append(entry)

    if (include_ids or exclude_ids) and not grouped:
        raise NoMatchedServers()

    return grouped


async def measure_http_latency(
    session: aiohttp.ClientSession,
    server: Mapping[str, Any],
    *,
    secure: bool = True,
    request_timeout: float = 10.0,
    ping_count: int = 3,
) -> tuple[float, float, float] | None:
    """Measure HTTP ``latency.txt`` RTT, returning ``None`` when all probes fail."""
    if ping_count <= 0:
        raise ValueError("ping_count must be positive")
    base_url = _server_base_url(resolve_server_url(server, secure=secure))
    stamp = int(time.time() * 1000)

    rtts_ms: list[float] = []
    failed = 0
    for idx in range(ping_count):
        latency_url = f"{base_url}/latency.txt?x={stamp}.{idx}"
        start = time.perf_counter()
        try:
            async with (
                asyncio.timeout(request_timeout),
                session.get(latency_url, headers={"Cache-Control": "no-cache"}) as resp,
            ):
                body = await _read_limited(resp, 65_536)
        except (aiohttp.ClientError, TimeoutError, OSError, ValueError):
            failed += 1
            continue

        elapsed_ms = (time.perf_counter() - start) * 1000.0
        if resp.status == 200 and body[:9] == b"test=test":
            rtts_ms.append(elapsed_ms)
        else:
            failed += 1

    if not rtts_ms:
        return None

    avg_ms, jitter_ms = compute_latency_stats(rtts_ms)
    packet_loss = round((failed / ping_count) * 100.0, 2)
    return avg_ms, jitter_ms, packet_loss


async def _upload_body_generator(
    size: int,
    deadline: float,
    on_bytes: Callable[[int], None],
    is_cancelled: Callable[[], bool],
) -> AsyncIterator[bytes]:
    prefix = b"content1="
    if size <= len(prefix):
        chunk = prefix[:size]
        yield chunk
        on_bytes(len(chunk))
        return

    yield prefix
    on_bytes(len(prefix))
    remaining = size - len(prefix)

    while remaining > 0:
        if is_cancelled() or time.monotonic() >= deadline:
            raise SpeedtestUploadTimeout()
        n = min(CHUNK_SIZE, remaining)
        yield _UPLOAD_BYTES if n == CHUNK_SIZE else _UPLOAD_BYTES[:n]
        remaining -= n
        on_bytes(n)


async def _http_loaded_ping_loop(
    session: aiohttp.ClientSession,
    base_url: str,
    *,
    request_timeout: float,
    deadline: float,
    is_cancelled: Callable[[], bool],
) -> float | None:
    """Measure HTTP latency under load during an active transfer."""
    rtts_ms: list[float] = []
    probe_limit = min(request_timeout, 2.0)
    stamp = int(time.time() * 1000)
    idx = 0
    try:
        while not is_cancelled() and time.monotonic() < deadline:
            latency_url = f"{base_url}/latency.txt?x={stamp}.{idx}"
            idx += 1
            start = time.perf_counter()
            try:
                async with (
                    asyncio.timeout(probe_limit),
                    session.get(
                        latency_url, headers={"Cache-Control": "no-cache"}
                    ) as resp,
                ):
                    body = await _read_limited(resp, 65_536)
            except (aiohttp.ClientError, TimeoutError, OSError, ValueError):
                break
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            if resp.status == 200 and body[:9] == b"test=test":
                rtts_ms.append(elapsed_ms)
            else:
                break
            sleep_for = min(0.25, max(0.0, deadline - time.monotonic()))
            if sleep_for > 0.0:
                await asyncio.sleep(sleep_for)
    except asyncio.CancelledError:
        pass

    if not rtts_ms:
        return None
    return round(sum(rtts_ms) / len(rtts_ms), 3)


async def run_http_transfer(
    session: aiohttp.ClientSession,
    server: Mapping[str, Any],
    *,
    direction: Literal["download", "upload"],
    config: Mapping[str, Any],
    secure: bool = True,
    duration: float = 10.0,
    request_timeout: float = 10.0,
    threads: int | None = None,
    is_cancelled: Callable[[], bool] = lambda: False,
    callback: Callable[..., Any] | None = None,
    measure_loaded_ping: bool = True,
) -> TransferResult:
    """Execute a concurrent keep-alive HTTP download or upload transfer."""
    target_url = resolve_server_url(server, secure=secure)
    base_url = _server_base_url(target_url)

    if direction == "download":
        raw_dl = list(config.get("sizes", {}).get("download", _DOWNLOAD_SIZES))
        sizes = list(reversed(raw_dl)) if raw_dl else list(reversed(_DOWNLOAD_SIZES))
    else:
        raw_ul = list(config.get("sizes", {}).get("upload", _UPLOAD_SIZES))
        sizes = list(reversed(raw_ul)) if raw_ul else list(reversed(_UPLOAD_SIZES))

    default_threads = int(config.get("threads", {}).get(direction, 4))
    initial_workers = max(1, threads if threads is not None else default_threads)

    progress = TransferProgress()
    errors: list[Exception] = []
    start = time.monotonic()
    deadline = start + max(0.05, duration)
    scale_until = start + (duration * 0.4)
    progress.snapshot(start)
    stamp = int(time.time() * 1000)
    request_seq = 0
    worker_tasks: list[asyncio.Task[None]] = []
    next_worker_id = 0
    completed_workers = 0
    scaling_active = threads is None

    def next_seq() -> int:
        nonlocal request_seq
        seq = request_seq
        request_seq += 1
        return seq

    def on_worker_start(wid: int) -> None:
        if callback is not None:
            callback(wid, max(initial_workers, len(worker_tasks)), start=True)

    def on_worker_end() -> None:
        nonlocal completed_workers
        done_idx = completed_workers
        completed_workers += 1
        if callback is None:
            return
        total_now = len(worker_tasks)
        still_scaling = scaling_active and time.monotonic() < scale_until
        if not still_scaling and completed_workers == total_now:
            callback(done_idx, total_now, end=True)
        else:
            callback(done_idx, max(total_now, done_idx + 2), end=True)

    async def download_worker(worker_id: int) -> None:
        on_worker_start(worker_id)
        try:
            while not is_cancelled() and time.monotonic() < deadline:
                seq = next_seq()
                sz = sizes[seq % len(sizes)]
                url = f"{base_url}/random{sz}x{sz}.jpg?x={stamp}.{seq}"
                rem = max(0.1, deadline - time.monotonic())
                async with (
                    asyncio.timeout(min(request_timeout, rem)),
                    session.get(url, headers={"Cache-Control": "no-cache"}) as resp,
                ):
                    if resp.status != 200:
                        errors.append(
                            SpeedtestTransferError(f"HTTP {resp.status} on {url}")
                        )
                        break
                    async for chunk in resp.content.iter_chunked(CHUNK_SIZE):
                        progress.record(len(chunk))
                        if is_cancelled() or time.monotonic() >= deadline:
                            break
        except asyncio.CancelledError:
            raise
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            errors.append(err)
        finally:
            on_worker_end()

    async def upload_worker(worker_id: int) -> None:
        on_worker_start(worker_id)
        sep = "&" if "?" in target_url else "?"
        req_sent = 0
        req_timed_out_by_deadline = False
        try:
            while not is_cancelled() and time.monotonic() < deadline:
                seq = next_seq()
                size = sizes[seq % len(sizes)]
                url = f"{target_url}{sep}x={stamp}.{seq}"
                rem = max(0.1, deadline - time.monotonic())
                req_timed_out_by_deadline = rem <= request_timeout
                req_sent = 0

                def record_req(count: int) -> None:
                    nonlocal req_sent
                    req_sent += count
                    progress.record(count)

                async with (
                    asyncio.timeout(min(request_timeout, rem)),
                    session.post(
                        url,
                        data=_upload_body_generator(
                            size, deadline, record_req, is_cancelled
                        ),
                        headers={
                            "Content-Length": str(size),
                            "Cache-Control": "no-cache",
                        },
                    ) as resp,
                ):
                    await resp.read()
                    if resp.status != 200:
                        progress.rollback(req_sent)
                        req_sent = 0
                        errors.append(
                            SpeedtestTransferError(f"HTTP {resp.status} on {url}")
                        )
                        break
                    req_sent = 0
        except asyncio.CancelledError:
            raise
        except SpeedtestUploadTimeout:
            pass
        except TimeoutError as err:
            if not req_timed_out_by_deadline and time.monotonic() < deadline:
                progress.rollback(req_sent)
            errors.append(err)
        except (aiohttp.ClientError, OSError) as err:
            progress.rollback(req_sent)
            errors.append(err)
        finally:
            on_worker_end()

    worker_fn = download_worker if direction == "download" else upload_worker

    def spawn_worker() -> None:
        nonlocal next_worker_id
        wid = next_worker_id
        next_worker_id += 1
        worker_tasks.append(asyncio.create_task(worker_fn(wid)))

    for _ in range(initial_workers):
        spawn_worker()

    async def sampler_loop() -> None:
        nonlocal scaling_active
        interval = min(0.25, max(0.05, duration / 10.0))
        while not is_cancelled() and time.monotonic() < deadline:
            await asyncio.sleep(interval)
            now = time.monotonic()
            prev_t, prev_b = progress.samples[-1]
            progress.snapshot(now)
            dt = now - prev_t
            if scaling_active and now >= scale_until:
                scaling_active = False
            if scaling_active and dt > 0.0:
                recent_bps = ((progress.bytes_transferred - prev_b) * 8.0) / dt
                target = desired_stream_count(recent_bps, len(worker_tasks))
                while len(worker_tasks) < target:
                    spawn_worker()

    sampler_task = asyncio.create_task(sampler_loop())
    loaded_ping_task: asyncio.Task[float | None] | None = None
    if measure_loaded_ping:
        loaded_ping_task = asyncio.create_task(
            _http_loaded_ping_loop(
                session,
                base_url,
                request_timeout=request_timeout,
                deadline=deadline,
                is_cancelled=is_cancelled,
            )
        )

    loaded_ping_ms: float | None = None
    try:
        idx = 0
        while idx < len(worker_tasks):
            await worker_tasks[idx]
            idx += 1
    finally:
        scaling_active = False
        sampler_task.cancel()
        if loaded_ping_task is not None and not loaded_ping_task.done():
            loaded_ping_task.cancel()
        pending = [t for t in worker_tasks if not t.done()]
        for task in pending:
            task.cancel()
        await asyncio.gather(sampler_task, *pending, return_exceptions=True)
        if loaded_ping_task is not None:
            results = await asyncio.gather(loaded_ping_task, return_exceptions=True)
            if isinstance(results[0], float):
                loaded_ping_ms = results[0]

    stop = time.monotonic()
    progress.snapshot(stop)
    elapsed = max(stop - start, 1e-6)

    if progress.bytes_transferred == 0 and not is_cancelled():
        if errors:
            raise SpeedtestTransferError(
                f"All HTTP {direction} workers failed: {errors[0]}"
            ) from errors[0]
        raise SpeedtestTransferError(
            f"HTTP {direction} transfer completed with 0 bytes transferred"
        )

    bps = estimate_bandwidth_bps(progress.samples, progress.bytes_transferred, elapsed)
    return TransferResult(
        bps=bps,
        total_bytes=progress.bytes_transferred,
        loaded_ping_ms=loaded_ping_ms,
        protocol="http",
    )


async def resolve_mini_server(
    session: aiohttp.ClientSession,
    server_url: str,
    *,
    request_timeout: float = 10.0,
) -> list[dict[str, Any]]:
    """Probe and normalize a self-hosted Speedtest Mini server."""
    raw = server_url.strip()
    if not raw:
        raise InvalidSpeedtestMiniServer(f"Invalid Speedtest Mini Server: {server_url}")
    if "://" not in raw:
        raw = f"http://{raw}"
    urlparts = urlsplit(raw)
    if not urlparts.netloc:
        raise InvalidSpeedtestMiniServer(f"Invalid Speedtest Mini Server: {server_url}")

    _, ext = posixpath.splitext(urlparts.path)
    parent_path = posixpath.dirname(urlparts.path) if ext else urlparts.path
    base_url = urlunsplit(
        (urlparts.scheme, urlparts.netloc, parent_path.rstrip("/"), "", "")
    ).rstrip("/")

    try:
        async with (
            asyncio.timeout(request_timeout),
            session.get(base_url, headers={"Cache-Control": "no-cache"}) as resp,
        ):
            if resp.status != 200:
                raise SpeedtestMiniConnectFailure(f"Failed to connect to {server_url}")
            text = (await _read_limited(resp, _MAX_MINI_BYTES)).decode(
                resp.charset or "utf-8", errors="replace"
            )
    except SpeedtestMiniConnectFailure:
        raise
    except (aiohttp.ClientError, TimeoutError, OSError, ValueError) as err:
        raise SpeedtestMiniConnectFailure(f"Failed to connect to {server_url}") from err

    extensions = re.findall(r'upload_?[Ee]xtension:\s*"([^"]+)"', text)
    if not extensions:
        for candidate in ("php", "asp", "aspx", "jsp"):
            probe_url = f"{base_url}/speedtest/upload.{candidate}"
            try:
                async with (
                    asyncio.timeout(request_timeout),
                    session.get(probe_url) as resp,
                ):
                    body = (
                        (await _read_limited(resp, _MAX_MINI_BYTES))
                        .decode(resp.charset or "utf-8", errors="replace")
                        .strip()
                    )
                if (
                    resp.status == 200
                    and len(body.splitlines()) == 1
                    and re.match(r"size=[0-9]", body)
                ):
                    extensions = [candidate]
                    break
            except (aiohttp.ClientError, TimeoutError, OSError, ValueError):
                continue

    if not extensions:
        raise InvalidSpeedtestMiniServer(f"Invalid Speedtest Mini Server: {server_url}")

    return [
        {
            "sponsor": "Speedtest Mini",
            "name": urlparts.netloc,
            "d": 0.0,
            "url": f"{base_url}/speedtest/upload.{extensions[0]}",
            "latency": 0.0,
            "id": "0",
            "country": "",
            "cc": "",
            "host": urlparts.netloc,
        }
    ]


async def share_results(
    session: aiohttp.ClientSession,
    results: SpeedtestResults,
    *,
    secure: bool = True,
    request_timeout: float = 10.0,
) -> str:
    """Submit results to speedtest.net API and return the share image URL."""
    download_kbps = round(results.download / 1000.0)
    ping_ms = round(results.ping)
    upload_kbps = round(results.upload / 1000.0)
    server_id = str(results.server.get("id", ""))
    digest = md5(
        f"{ping_ms}-{upload_kbps}-{download_kbps}-297aae72".encode(),
        usedforsecurity=False,
    ).hexdigest()

    api_data = [
        f"recommendedserverid={server_id}",
        f"ping={ping_ms}",
        "screenresolution=",
        "promo=",
        f"download={download_kbps}",
        "screendpi=",
        f"upload={upload_kbps}",
        f"testmethod={results.protocol or 'http'}",
        f"hash={digest}",
        "touchscreen=none",
        "startmode=pingselect",
        "accuracy=1",
        f"bytesreceived={results.bytes_received}",
        f"bytessent={results.bytes_sent}",
        f"serverid={server_id}",
    ]

    scheme = _scheme(secure)
    url = speedtest_url("/api/api.php", secure=secure)
    headers = {
        "Referer": "https://c.speedtest.net/flash/speedtest.swf",
        "Content-Type": "application/x-www-form-urlencoded",
        "Cache-Control": "no-cache",
    }

    try:
        async with (
            asyncio.timeout(request_timeout),
            session.post(
                url,
                data="&".join(api_data).encode("ascii"),
                headers=headers,
            ) as resp,
        ):
            status = resp.status
            body = (await _read_limited(resp, _MAX_SHARE_BYTES)).decode(
                resp.charset or "utf-8", errors="replace"
            )
    except (aiohttp.ClientError, TimeoutError, OSError, ValueError) as err:
        raise ShareResultsConnectFailure(err) from err

    if status != 200:
        raise ShareResultsSubmitFailure("Could not submit results to speedtest.net")

    qsargs = parse_qs(body)
    result_ids = qsargs.get("resultid")
    if not result_ids or len(result_ids) != 1:
        raise ShareResultsSubmitFailure("Could not submit results to speedtest.net")

    return f"{scheme}://www.speedtest.net/result/{result_ids[0]}.png"
