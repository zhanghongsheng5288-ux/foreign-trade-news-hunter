"""Bound the transfer and decoded size independently, including compressed feeds."""
from __future__ import annotations

from gzip import GzipFile
from io import BytesIO
from zlib import error as ZlibError


def read_bounded(response, limit: int) -> bytes:
    data = response.read(limit + 1)
    size = getattr(response, "headers", {}).get("Content-Length", "")
    if isinstance(size, str) and size.isdecimal() and int(size) > len(data):
        raise OSError("响应提前结束")
    if len(data) > limit:
        raise ValueError("超过读取上限")
    if data.startswith(b"\x1f\x8b"):
        try:
            with GzipFile(fileobj=BytesIO(data)) as stream:
                data = stream.read(limit + 1)
        except (EOFError, ZlibError, OSError) as exc:
            raise OSError("压缩响应损坏或中断") from exc
        if len(data) > limit:
            raise ValueError("解压后超出读取上限")
    return data
