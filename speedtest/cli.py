"""Compatibility re-exports for :mod:`speedtest_ng.cli`."""

from __future__ import annotations

from speedtest_ng.cli import (
    _handle_sigint,
    _print_dots,
    _printer,
    main,
    parse_args,
    shell,
)

__all__ = [
    "_handle_sigint",
    "_print_dots",
    "_printer",
    "main",
    "parse_args",
    "shell",
]
