"""Shared Python C runtime (CRT) modules for cpyast, otcc_py, and pcc."""

from .stdio import (
    BUF_SIZE,
    FileObj,
    Stdio,
    format_c,
    format_parsed,
    parse_fmt,
)

__all__ = [
    "BUF_SIZE",
    "FileObj",
    "Stdio",
    "format_c",
    "format_parsed",
    "parse_fmt",
]
