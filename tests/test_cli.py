"""Unit tests for the CLI (speedtest_ng.cli)."""

from __future__ import annotations

import copy
import errno
import json
import re
import runpy
import threading
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

import speedtest_ng as speedtest
from speedtest_ng.cli import (
    _format_server_ids,
    _handle_sigint,
    _print_dots,
    main,
    shell,
)
from speedtest_ng.exceptions import (
    InvalidServerIDType,
    ServersRetrievalError,
    SpeedtestCLIError,
)
from tests.conftest import SAMPLE_CONFIG_XML

if TYPE_CHECKING:
    from tests.conftest import MockOoklaServer, MockSpeedtestHTTPServer


def _cli_servers(port: int) -> list[dict[str, Any]]:
    return [
        {
            "url": f"http://127.0.0.1:{port}/speedtest/upload.php",
            "lat": "41.39",
            "lon": "2.17",
            "name": "Barcelona",
            "country": "Spain",
            "cc": "ES",
            "sponsor": "CLI Sponsor",
            "id": "1",
            "https_functional": 0,
            "host": f"127.0.0.1:{port}",
        },
        {
            "url": f"http://127.0.0.1:{port}/speedtest/upload.php",
            "lat": "41.50",
            "lon": "2.20",
            "name": "Girona",
            "country": "Spain",
            "cc": "ES",
            "sponsor": "CLI Sponsor 2",
            "id": "2",
            "https_functional": 0,
            "host": f"127.0.0.1:{port}",
        },
    ]


def test_cli_version_csv_header_and_validation_errors(capsys: Any) -> None:
    """Verify --version, --csv-header, timeout, and mutually exclusive flags."""
    main(["--version"])
    out = capsys.readouterr().out
    assert f"speedtest-ng {speedtest.__version__}" in out

    main(["--csv-header"])
    assert capsys.readouterr().out.startswith("Server ID,Sponsor")

    with pytest.raises(SpeedtestCLIError, match="Cannot supply both"):
        shell(["--no-download", "--no-upload"])

    with pytest.raises(SpeedtestCLIError, match="--timeout must be greater than 0"):
        shell(["--timeout", "0"])

    with pytest.raises(SpeedtestCLIError, match="--timeout must be greater than 0"):
        shell(["--timeout", "nan"])

    with pytest.raises(SpeedtestCLIError, match="--timeout must be greater than 0"):
        shell(["--timeout", "inf"])

    with pytest.raises(SpeedtestCLIError, match="single character"):
        shell(["--csv-delimiter", "::"])

    with pytest.raises(SystemExit, match="ERROR: Cannot supply both"):
        main(["--no-download", "--no-upload"])

    # Mutually exclusive output formats fail with argparse exit code 2
    with pytest.raises(SystemExit) as exc_info:
        main(["--simple", "--json"])
    assert exc_info.value.code == 2


def test_cli_list_json_csv_simple_bytes_and_share(
    mock_ookla_server: MockOoklaServer,
    mock_http_server: MockSpeedtestHTTPServer,
    capsys: Any,
) -> None:
    """Verify --list, --json, --csv, --simple --bytes, --no-download, and --share."""
    servers = _cli_servers(mock_ookla_server.port)[:1]
    mock_http_server.add(
        "GET", "/speedtest-config.php", body=SAMPLE_CONFIG_XML, repeat=True
    )
    mock_http_server.add(
        "GET", "/api/js/servers", json_body=copy.deepcopy(servers), repeat=True
    )
    mock_http_server.add("POST", "/api/api.php", body="resultid=424242", repeat=True)

    # --list
    main(["--list"])
    list_out = capsys.readouterr().out
    assert "1) CLI Sponsor (Barcelona, Spain)" in list_out

    # Patch config testlength to keep CLI tests sub-second
    with patch(
        "speedtest_ng.async_client.fetch_config",
        side_effect=_fast_config,
    ):
        # --json --single --protocol tcp
        main(["--json", "--single", "--protocol", "tcp"])
        json_out = capsys.readouterr().out
        parsed = json.loads(json_out)
        assert parsed["protocol"] == "tcp"
        assert parsed["download"] > 0.0
        assert parsed["upload"] > 0.0

        # --csv --no-upload --share
        main(["--csv", "--no-upload", "--share"])
        csv_out = capsys.readouterr().out
        assert "CLI Sponsor,Barcelona" in csv_out
        assert "424242.png" in csv_out

        # --simple --bytes --no-download --debug --no-secure
        main(["--simple", "--bytes", "--no-download", "--debug", "--no-secure"])
        simple_out = capsys.readouterr().out
        assert "Mbyte/s" in simple_out

        # Default interactive mode with --verbose, progress dots, --server, and --share
        main(["--server", "1", "--verbose", "--share"])
        default_out = capsys.readouterr().out
        assert "Protocol: tcp" in default_out
        assert "Jitter:" in default_out
        assert "Packet loss:" in default_out
        assert "Loaded latency (download):" in default_out
        assert "Loaded latency (upload):" in default_out
        assert "Share results:" in default_out


async def _fast_config(
    *_args: Any,
    **_kwargs: Any,
) -> tuple[dict[str, Any], tuple[float, float]]:
    return (
        {
            "client": {"ip": "203.0.113.10", "isp": "FiberTest ISP"},
            "ignore_servers": [],
            "sizes": {"upload": [32768], "download": [350]},
            "counts": {"upload": 1, "download": 1},
            "threads": {"upload": 1, "download": 2},
            "length": {"upload": 0.1, "download": 0.1},
            "upload_max": 1,
        },
        (41.3874, 2.1686),
    )


def test_cli_exclude_all_no_matched_servers_and_error_paths(
    mock_ookla_server: MockOoklaServer,
    mock_http_server: MockSpeedtestHTTPServer,
) -> None:
    """Verify --exclude without --server does not crash with TypeError."""
    servers = _cli_servers(mock_ookla_server.port)[:1]
    mock_http_server.add("GET", "/speedtest-config.php", body=SAMPLE_CONFIG_XML)
    mock_http_server.add("GET", "/api/js/servers", json_body=copy.deepcopy(servers))
    with pytest.raises(SpeedtestCLIError, match="all servers excluded"):
        shell(["--exclude", "1"])

    mock_http_server.clear()
    mock_http_server.add("GET", "/speedtest-config.php", drop=True)
    with pytest.raises(SpeedtestCLIError):
        shell(["--simple"])

    mock_http_server.clear()
    mock_http_server.add("GET", "/speedtest-config.php", body=SAMPLE_CONFIG_XML)
    mock_http_server.add("GET", "/api/js/servers", status=500)
    mock_http_server.add(
        "GET", re.compile(r"^/speedtest-servers"), status=500, repeat=True
    )
    with pytest.raises(SpeedtestCLIError, match="HTTP 500"):
        shell(["--list"])


def test_cli_edge_cases_signals_mini_and_main_module(
    mock_ookla_server: MockOoklaServer,
    mock_http_server: MockSpeedtestHTTPServer,
    capsys: Any,
) -> None:
    """Cover signal-safe SIGINT, KeyboardInterrupt (130), --mini, and EPIPE break."""
    assert _format_server_ids([10, 20]) == "10, 20"

    evt = threading.Event()
    dots = _print_dots(evt)
    dots(0, 1, start=True, end=True)
    assert capsys.readouterr().out == ".\n"
    evt.set()
    dots(0, 1, end=True)
    assert capsys.readouterr().out == ""

    sig_evt = threading.Event()
    handler = _handle_sigint(sig_evt)
    with pytest.raises(KeyboardInterrupt):
        handler(2, None)
    assert sig_evt.is_set()

    with (
        patch("speedtest_ng.cli.shell", side_effect=KeyboardInterrupt),
        pytest.raises(SystemExit) as exc_info,
    ):
        main([])
    assert exc_info.value.code == 130
    assert "Cancelling" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc_unknown:
        main(["--unknown-flag"])
    assert exc_unknown.value.code == 2

    with patch("speedtest_ng.cli.main") as mocked_main:
        runpy.run_module("speedtest_ng", run_name="__main__")
        assert mocked_main.called
    with patch("speedtest_ng.cli.main") as mocked_shim_main:
        runpy.run_module("speedtest", run_name="__main__")
        assert mocked_shim_main.called

    servers = _cli_servers(mock_ookla_server.port)
    mock_http_server.add(
        "GET", "/speedtest-config.php", body=SAMPLE_CONFIG_XML, repeat=True
    )
    mock_http_server.add(
        "GET", "/api/js/servers", json_body=copy.deepcopy(servers), repeat=True
    )

    # --list exits immediately on EPIPE without printing remaining servers
    epipe_calls = 0

    def _epipe_printer(*_args: Any, **_kwargs: Any) -> None:
        nonlocal epipe_calls
        epipe_calls += 1
        if epipe_calls == 2:
            raise OSError(errno.EPIPE, "broken pipe")

    with patch("speedtest_ng.cli._printer", side_effect=_epipe_printer):
        main(["--list"])
    assert epipe_calls == 2

    # --list re-raising non-EPIPE OSError
    with (
        patch(
            "speedtest_ng.cli._printer",
            side_effect=[None, OSError(errno.EIO, "io err")],
        ),
        pytest.raises(OSError, match="io err"),
    ):
        shell(["--list"])

    # InvalidServerIDType in shell()
    with (
        patch(
            "speedtest_ng.client.Speedtest.get_servers",
            side_effect=InvalidServerIDType("bad"),
        ),
        pytest.raises(SpeedtestCLIError, match="invalid server type"),
    ):
        shell(["--server", "1"])

    # ServersRetrievalError during normal run (non --list)
    with (
        patch(
            "speedtest_ng.client.Speedtest.get_servers",
            side_effect=ServersRetrievalError("list down"),
        ),
        pytest.raises(SpeedtestCLIError, match="list down"),
    ):
        shell(["--simple"])

    # --mini branch
    with (
        patch("speedtest_ng.async_client.fetch_config", side_effect=_fast_config),
        patch(
            "speedtest_ng.client.Speedtest.set_mini_server",
            return_value=copy.deepcopy(servers[:1]),
        ),
    ):
        main(
            [
                "--mini",
                f"{mock_http_server.base_url}/mini",
                "--simple",
                "--no-upload",
            ]
        )
        assert "Ping:" in capsys.readouterr().out
